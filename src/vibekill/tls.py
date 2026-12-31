"""Which certificate authorities vibekill trusts when it makes a web request.

httpx trusts a bundled list of public CAs by default. A company's internal Git server or
model gateway is usually signed by the company's own CA, which only the operating system
knows about, so the default fails with "self-signed certificate in certificate chain".

Using the system store matches what curl, git and pip do. SSL_CERT_FILE and SSL_CERT_DIR
still work, and add or replace the certificates for people who need to point at a file.
"""
from __future__ import annotations

import os
import ssl
from functools import lru_cache


def verify() -> ssl.SSLContext:
    """The trust setting to pass as `verify=` to every httpx client."""
    return _context(os.environ.get("SSL_CERT_FILE", ""), os.environ.get("SSL_CERT_DIR", ""))


@lru_cache(maxsize=8)
def _context(cert_file: str, cert_dir: str) -> ssl.SSLContext:
    # The arguments only key the cache, so changing the variables takes effect at once.
    context = ssl.create_default_context()
    if _has_system_store(context):
        return context
    # A minimal container with no CA certificates: fall back to the public list.
    import certifi

    return ssl.create_default_context(cafile=certifi.where())


def _has_system_store(context: ssl.SSLContext) -> bool:
    if context.cert_store_stats()["x509_ca"] > 0:
        return True
    paths = ssl.get_default_verify_paths()
    return bool(paths.capath and os.path.isdir(paths.capath) and os.listdir(paths.capath))
