"""Reviewing a pull request from its link."""
from __future__ import annotations

import json

import httpx
import pytest
from typer.testing import CliRunner

from vibekill.cli import app
from vibekill.prurl import PRLinkError, parse_pr_url

DIFF = (
    "diff --git a/app/users.py b/app/users.py\nnew file mode 100644\n--- /dev/null\n+++ b/app/users.py\n"
    "@@ -0,0 +1,2 @@\n+def list_users():\n+    return []\n"
    "diff --git a/utils/date.py b/utils/date.py\nnew file mode 100644\n--- /dev/null\n+++ b/utils/date.py\n"
    "@@ -0,0 +1,2 @@\n+def today():\n+    return 1\n"
)


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "url",
    [
        "https://git.corp.example/TEAM/my-repo/pull/61",
        "https://git.corp.example/TEAM/my-repo/pull/61/files",
        "https://git.corp.example/TEAM/my-repo/pull/61/commits/abc123",
        "  https://git.corp.example/TEAM/my-repo/pull/61/files?diff=split#diff-abc  ",
        "https://git.corp.example/TEAM/my-repo/pull/61/",
    ],
)
def test_enterprise_links(url):
    link = parse_pr_url(url)
    assert (link.repo, link.number) == ("TEAM/my-repo", 61)
    assert link.api_url == "https://git.corp.example/api/v3"
    assert link.host == "git.corp.example"


def test_github_com_uses_the_public_api():
    link = parse_pr_url("https://github.com/octo/hello/pull/7/files")
    assert (link.api_url, link.repo, link.number) == ("https://api.github.com", "octo/hello", 7)
    assert parse_pr_url("https://www.github.com/octo/hello/pull/7").api_url == "https://api.github.com"


def test_a_port_is_kept_for_the_api_but_not_the_host():
    link = parse_pr_url("http://ghe.internal:8443/a/b/pull/3")
    assert link.api_url == "http://ghe.internal:8443/api/v3" and link.host == "ghe.internal"


@pytest.mark.parametrize(
    ("url", "fragment"),
    [
        ("", "paste"),
        ("not a url", "http"),
        ("ftp://git.corp.example/a/b/pull/1", "http"),
        ("https://user:secret@git.corp.example/a/b/pull/1", "password"),
        ("https://git.corp.example/a/b", "pull"),
        ("https://git.corp.example/a/b/pull/abc", "number"),
        ("https://git.corp.example/a/b/pull/0", "number"),
        ("https://gitlab.com/a/b/-/merge_requests/5", "GitLab"),
        ("https://git.corp.example/a/b/pulls/5", "pull"),
        ("https://git.corp.example/a/b/issues/5", "pull"),
    ],
)
def test_bad_links_get_a_plain_message(url, fragment):
    with pytest.raises(PRLinkError) as err:
        parse_pr_url(url)
    assert fragment.lower() in str(err.value).lower()
    assert "secret" not in str(err.value)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def fake_github(monkeypatch, status=200):
    seen: list[httpx.Request] = []
    real = httpx.Client

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status != 200:
            return httpx.Response(status, json={"message": "Not Found"})
        if "diff" in request.headers.get("accept", ""):
            return httpx.Response(200, text=DIFF)
        return httpx.Response(200, json={
            "title": "Add GET /users endpoint", "body": "Adds the users endpoint.",
            "base": {"ref": "main", "sha": "a" * 40}, "head": {"ref": "feat", "sha": "b" * 40},
            "user": {"login": "dev"}, "html_url": "https://git.corp.example/TEAM/my-repo/pull/61",
        })

    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    return seen


def run_cli(tmp_path, *args, env=None):
    return CliRunner().invoke(
        app, ["review", "--provider", "none", "-q", "-f", "json,pr-comment", "-o", str(tmp_path / "out"), *args],
        env=env,
    )


def test_pr_url_alone_is_enough(tmp_path, monkeypatch):
    seen = fake_github(monkeypatch)
    result = run_cli(tmp_path, "--pr-url", "https://git.corp.example/TEAM/my-repo/pull/61/files",
                     env={"GH_ENTERPRISE_TOKEN": "ghp_testtoken", "GITHUB_TOKEN": "github-com-only"})
    assert result.exit_code in (0, 1), result.output
    assert {r.url.host for r in seen} == {"git.corp.example"}
    pr_calls = [r for r in seen if "/contents/" not in r.url.path]
    assert pr_calls and all(r.url.path == "/api/v3/repos/TEAM/my-repo/pulls/61" for r in pr_calls)
    assert seen[0].headers["authorization"].endswith("ghp_testtoken")
    assert not any("github-com-only" in r.headers.get("authorization", "") for r in seen)
    data = json.loads((tmp_path / "out" / "review.json").read_text())
    by_path = {f["path"]: f["group"] for f in data["comprehension"]["files"]}
    # the title and description came from the PR itself, with no extra flags
    assert by_path == {"app/users.py": "CORE", "utils/date.py": "UNTRACED"}
    assert data["repo"]["pr_number"] == 61
    assert "ghp_testtoken" not in json.dumps(data)


def test_pr_url_allows_only_the_pr_host(tmp_path, monkeypatch):
    fake_github(monkeypatch)
    run_cli(tmp_path, "--pr-url", "https://git.corp.example/TEAM/my-repo/pull/61")
    data = json.loads((tmp_path / "out" / "review.json").read_text())
    assert data["policy"]["allowed_hosts"].count("git.corp.example") == 1
    assert "api.github.com" not in data["policy"]["allowed_hosts"]


def test_pr_url_cannot_be_mixed_with_the_older_flags(tmp_path):
    for extra in (["--pr", "5"], ["--github-repo", "a/b"]):
        result = run_cli(tmp_path, "--pr-url", "https://git.corp.example/a/b/pull/1", *extra)
        assert result.exit_code == 2 and "--pr-url" in result.output


def test_a_bad_link_exits_with_a_message_not_a_traceback(tmp_path):
    result = run_cli(tmp_path, "--pr-url", "https://git.corp.example/a/b")
    assert result.exit_code == 2
    assert "pull" in result.output and "Traceback" not in result.output


def test_a_missing_pr_or_token_explains_what_to_check(tmp_path, monkeypatch):
    fake_github(monkeypatch, status=404)
    result = run_cli(tmp_path, "--pr-url", "https://git.corp.example/a/b/pull/1")
    assert result.exit_code == 2
    assert "GH_ENTERPRISE_TOKEN" in result.output and "git.corp.example" in result.output
