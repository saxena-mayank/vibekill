"""Trusting a company's own certificate authority, the way the operating system does."""
from __future__ import annotations

import http.server
import re
import shutil
import ssl
import subprocess
import threading
from pathlib import Path

import httpx
import pytest

from vibekill import tls

SRC = Path(__file__).resolve().parent.parent / "src" / "vibekill"
pytestmark = pytest.mark.skipif(not shutil.which("openssl"), reason="openssl is needed to make test certificates")


@pytest.fixture
def company_server(tmp_path):
    """An HTTPS server whose certificate comes from a private CA, like an internal Git server."""
    def sh(*args):
        subprocess.run(["openssl", *args], cwd=tmp_path, check=True, capture_output=True)

    sh("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "2",
       "-subj", "/CN=Test Company Root CA", "-addext", "basicConstraints=critical,CA:TRUE",
       "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    sh("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "srv.key", "-out", "srv.csr", "-subj", "/CN=localhost")
    (tmp_path / "ext.cnf").write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:FALSE\n")
    sh("x509", "-req", "-in", "srv.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", "srv.pem",
       "-days", "2", "-extfile", "ext.cnf")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "srv.pem", tmp_path / "srv.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"https://localhost:{server.server_address[1]}/", tmp_path / "ca.pem"
    server.shutdown()


def get(url: str):
    with httpx.Client(verify=tls.verify(), timeout=10) as client:
        return client.get(url).text


def test_an_unknown_certificate_authority_is_refused_by_default(company_server, monkeypatch):
    url, _ = company_server
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
        get(url)


def test_the_operator_can_trust_their_ca_with_ssl_cert_file(company_server, monkeypatch):
    url, ca = company_server
    monkeypatch.setenv("SSL_CERT_FILE", str(ca))
    assert get(url) == "ok"


def test_changing_the_variable_takes_effect_without_a_restart(company_server, monkeypatch):
    url, ca = company_server
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    with pytest.raises(httpx.ConnectError):
        get(url)
    monkeypatch.setenv("SSL_CERT_FILE", str(ca))
    assert get(url) == "ok"


def test_the_system_trust_store_is_used_not_a_bundled_list(monkeypatch):
    loaded = []
    real = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda *a, **k: loaded.append((a, k)) or real(*a, **k))
    monkeypatch.setattr(tls, "_context", tls._context.__wrapped__)  # skip the cache
    tls._context("", "")
    assert loaded == [((), {})]  # defaults: the operating system's certificates


def test_a_machine_with_no_system_certificates_falls_back_to_the_public_list(monkeypatch):
    monkeypatch.setattr(tls, "_has_system_store", lambda ctx: False)
    ctx = tls._context.__wrapped__("", "")
    assert ctx.cert_store_stats()["x509_ca"] > 50


def test_public_sites_still_verify():
    # A public site still verifies with the system store. Any answer will do, even a rate-limit
    # refusal: this is about the certificate, not GitHub. Skipped where there is no network.
    try:
        assert httpx.get("https://api.github.com", verify=tls.verify(), timeout=10).status_code < 500
    except httpx.ConnectError as exc:
        if "CERTIFICATE" in str(exc):
            raise
        pytest.skip("no network")


def test_every_web_request_in_vibekill_uses_the_shared_trust_setting():
    missing = []
    for path in SRC.rglob("*.py"):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"httpx\.(Client|get|post)\(", line) and "verify=" not in line:
                missing.append(f"{path.relative_to(SRC)}:{number}")
    assert missing == []


def test_a_certificate_failure_says_how_to_fix_it(monkeypatch, tmp_path):
    from vibekill.settings import Settings
    from vibekill.sources import GitHubPRSource, SourceError

    real = httpx.Client

    def refuse(request):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate")

    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(refuse), **k))
    settings = Settings(mode="github", llm={"provider": "none"})
    with pytest.raises(SourceError) as err:
        GitHubPRSource(settings, repo="a/b", pr_number=1).fetch()
    text = str(err.value)
    assert "SSL_CERT_FILE" in text and "certificate authority" in text and "CERTIFICATE_VERIFY_FAILED" in text
