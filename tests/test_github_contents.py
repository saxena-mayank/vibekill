"""PR-link reviews fetch the changed files, so the deterministic checks can run on them."""
from __future__ import annotations

import glob
import json
import shutil
import tempfile

import httpx
import pytest
from typer.testing import CliRunner

from vibekill.cli import app

HEAD_SHA = "b" * 40
LINK = "https://git.corp.example/TEAM/my-repo/pull/61/files"


def diff_for(files: dict[str, str]) -> str:
    out = []
    for path, text in files.items():
        lines = text.splitlines()
        body = "\n".join(f"+{x}" for x in lines)
        out.append(f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
                   f"@@ -0,0 +1,{len(lines)} @@\n{body}\n")
    return "".join(out)


class FakeServer:
    """A GitHub Enterprise stand-in. `contents` maps path -> file text, or an int status code."""

    def __init__(self, monkeypatch, files: dict[str, str], contents: dict | None = None):
        self.files = files
        self.contents = files if contents is None else contents
        self.requests: list[httpx.Request] = []
        real = httpx.Client
        monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(self.handle), **k))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if "/contents/" in path:
            name = path.split("/contents/", 1)[1]
            value = self.contents.get(name, 404)
            if isinstance(value, int):
                return httpx.Response(value, json={"message": "nope"})
            return httpx.Response(200, text=value)
        if "diff" in request.headers.get("accept", ""):
            return httpx.Response(200, text=diff_for(self.files))
        return httpx.Response(200, json={
            "title": "Add GET /users endpoint", "body": "Adds the users endpoint.",
            "base": {"ref": "main", "sha": "a" * 40}, "head": {"ref": "feat", "sha": HEAD_SHA},
            "user": {"login": "dev"},
        })

    @property
    def content_requests(self):
        return [r for r in self.requests if "/contents/" in r.url.path]


def review(tmp_path, *extra, token="ghp_x"):
    out = tmp_path / "out"
    result = CliRunner().invoke(
        app, ["review", "--pr-url", LINK, "--provider", "none", "-q", "-f", "json", "-o", str(out), *extra],
        env={"GH_ENTERPRISE_TOKEN": token},  # LINK is a company server
    )
    assert result.exit_code in (0, 1), result.output
    return json.loads((out / "review.json").read_text())


SWALLOW = "def list_users():\n    try:\n        return load()\n    except Exception:\n        pass\n"
UNUSED = "import os\n\n\ndef today():\n    return 1\n"
FILES = {"app/users.py": SWALLOW, "utils/date.py": UNUSED}


# --------------------------------------------------------------------------- #
# Fetching
# --------------------------------------------------------------------------- #
def test_changed_files_are_fetched_at_the_head_commit_with_the_token(tmp_path, monkeypatch):
    server = FakeServer(monkeypatch, FILES)
    review(tmp_path)
    assert sorted(r.url.path for r in server.content_requests) == [
        "/api/v3/repos/TEAM/my-repo/contents/app/users.py",
        "/api/v3/repos/TEAM/my-repo/contents/utils/date.py",
    ]
    first = server.content_requests[0]
    assert first.url.params["ref"] == HEAD_SHA
    assert "raw" in first.headers["accept"] and first.headers["authorization"].endswith("ghp_x")
    assert {r.url.host for r in server.requests} == {"git.corp.example"}


def test_deleted_and_binary_files_are_not_fetched(tmp_path, monkeypatch):
    class Server(FakeServer):
        def handle(self, request):
            if "diff" in request.headers.get("accept", "") and "/contents/" not in request.url.path:
                self.requests.append(request)
                return httpx.Response(200, text=(
                    diff_for({"app/users.py": SWALLOW})
                    + "diff --git a/old.py b/old.py\ndeleted file mode 100644\n--- a/old.py\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-x = 1\n"
                    + "diff --git a/logo.png b/logo.png\nBinary files a/logo.png and b/logo.png differ\n"))
            return super().handle(request)

    server = Server(monkeypatch, {})
    server.contents = {"app/users.py": SWALLOW}
    review(tmp_path)
    assert [r.url.path.rsplit("/contents/", 1)[1] for r in server.content_requests] == ["app/users.py"]


def test_one_file_that_cannot_be_fetched_is_reported_and_the_review_continues(tmp_path, monkeypatch):
    FakeServer(monkeypatch, FILES, contents={"app/users.py": SWALLOW, "utils/date.py": 404})
    data = review(tmp_path)
    assert any("1 of 2" in w and "utils/date.py" in w for w in data["warnings"])
    assert {f["path"] for f in data["comprehension"]["files"]} == set(FILES)


def test_a_file_that_is_too_large_is_skipped_with_a_note(tmp_path, monkeypatch):
    FakeServer(monkeypatch, FILES, contents={"app/users.py": SWALLOW, "utils/date.py": "x = 1\n" * 400_000})
    data = review(tmp_path)
    assert any("too large" in w and "utils/date.py" in w for w in data["warnings"])


def test_ordinary_large_source_files_are_checked_in_full(tmp_path, monkeypatch):
    big = SWALLOW + "\n".join(f"VALUE_{i} = {i}" for i in range(15_000)) + "\n"  # about 250,000 characters
    FakeServer(monkeypatch, {"app/users.py": big})
    data = review(tmp_path)
    assert not any("too large" in w for w in data["warnings"])
    assert any(f["path"] == "app/users.py" and _is_swallow(f) for f in data["findings"])


def test_ruff_ignores_config_planted_above_the_snapshot(tmp_path, monkeypatch):
    import os
    import sys
    import tempfile
    from pathlib import Path

    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    shared = tmp_path / "shared-tmp"
    shared.mkdir()
    (shared / "ruff.toml").write_text('[lint]\nselect = ["T20"]\n')  # would flag print()
    monkeypatch.setattr(tempfile, "tempdir", str(shared))
    FakeServer(monkeypatch, {"app/talk.py": "import os\n\n\nprint('hi')\n"})
    data = review(tmp_path)
    rules = {f["rule_id"] for f in data["findings"] if f["source"] == "tool"}
    assert "ruff.F401" in rules  # a correctness rule still runs
    assert not any(r.startswith(("ruff.T2", "ruff.I", "ruff.UP")) for r in rules), rules


def test_a_failed_diff_still_gives_the_old_message_not_a_crash(tmp_path, monkeypatch):
    FakeServer(monkeypatch, FILES, contents={})  # every contents request answers 404
    data = review(tmp_path)
    assert any("2 of 2" in w for w in data["warnings"])


def _is_swallow(finding: dict) -> bool:
    """The built-in check and bandit's B110 both catch this; dedup keeps one of them."""
    return finding["rule_id"] in ("vibekill.correctness.swallowed_exception", "bandit.B110")


# --------------------------------------------------------------------------- #
# Deterministic checks now run
# --------------------------------------------------------------------------- #
def test_built_in_python_checks_run_on_the_fetched_files(tmp_path, monkeypatch):
    FakeServer(monkeypatch, FILES)
    data = review(tmp_path)
    swallowed = [f for f in data["findings"] if f["path"] == "app/users.py" and _is_swallow(f)]
    assert swallowed, [f["title"] for f in data["findings"]]
    assert "heuristics" in data["tools_used"]


def test_ruff_runs_on_a_snapshot_of_the_changed_files(tmp_path, monkeypatch):
    import os
    import sys
    from pathlib import Path

    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    FakeServer(monkeypatch, FILES)
    data = review(tmp_path)
    ruff = next(a for a in data["analyzers"] if a["name"] == "ruff")
    assert ruff["ran"] and not ruff["skipped_reason"], ruff
    hit = [f for f in data["findings"] if f["source"] == "tool" and f["path"] == "utils/date.py"]
    assert hit and hit[0]["rule_id"].startswith("ruff")
    assert "no local checkout" not in json.dumps(data["analyzers"])


def test_the_snapshot_is_deleted_afterwards(tmp_path, monkeypatch):
    FakeServer(monkeypatch, FILES)
    before = set(glob.glob(f"{tempfile.gettempdir()}/vibekill-snapshot-*"))
    review(tmp_path)
    assert set(glob.glob(f"{tempfile.gettempdir()}/vibekill-snapshot-*")) == before


def test_the_snapshot_never_contains_tool_config_from_the_pr(tmp_path, monkeypatch):
    from vibekill.models import FileDiff
    from vibekill.sources import write_snapshot

    files = [FileDiff(path=p, new_content="x = 1\n") for p in
             ("app/a.py", "pyproject.toml", "sub/ruff.toml", ".bandit", "setup.cfg", "tox.ini", ".semgrep.yml")]
    root = write_snapshot(files)
    try:
        written = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        assert written == ["app/a.py"]
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize("bad", ["../{name}", "/tmp/{name}", "a/../../{name}"])
def test_the_snapshot_refuses_paths_outside_itself(bad, tmp_path):
    import uuid

    from vibekill.models import FileDiff
    from vibekill.sources import write_snapshot

    name = f"escape-{uuid.uuid4().hex}.py"
    root = write_snapshot([FileDiff(path=bad.format(name=name), new_content="x = 1\n"),
                           FileDiff(path="ok.py", new_content="y = 2\n")])
    escaped = [root.parent / name, root.parent.parent / name, root / ".." / name]
    try:
        assert sorted(p.name for p in root.rglob("*") if p.is_file()) == ["ok.py"]
        assert not any(p.exists() for p in escaped)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        for p in escaped:
            p.unlink(missing_ok=True)


def test_local_reviews_are_unchanged_and_make_no_snapshot(tmp_path):
    from repos import over_reach_repo
    from vibekill.pipeline import run_review
    from vibekill.settings import Settings

    before = set(glob.glob(f"{tempfile.gettempdir()}/vibekill-snapshot-*"))
    run = run_review(Settings.load(llm={"provider": "none"}, tools={"enabled": False}),
                     repo_path=over_reach_repo(tmp_path), base="HEAD~1", write=False)
    assert run.result.context.workdir is None
    assert set(glob.glob(f"{tempfile.gettempdir()}/vibekill-snapshot-*")) == before


def test_scope_blocks_and_import_links_work_in_pr_link_mode(tmp_path, monkeypatch):
    FakeServer(monkeypatch, FILES)
    data = review(tmp_path)
    notes = " ".join(data["comprehension"]["notes"])
    assert "file contents were not available" not in notes


def test_a_rate_limit_is_named_as_the_reason_files_could_not_be_downloaded(tmp_path, monkeypatch):
    class Limited(FakeServer):
        def handle(self, request):
            if "/contents/" in request.url.path:
                self.requests.append(request)
                return httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={"message": "API rate limit exceeded"})
            return super().handle(request)

    Limited(monkeypatch, FILES)
    data = review(tmp_path, token="")
    note = next(w for w in data["warnings"] if "Could not download" in w)
    assert "request limit" in note and "GITHUB_TOKEN" in note and "5,000" in note


def test_other_download_failures_do_not_blame_the_rate_limit(tmp_path, monkeypatch):
    FakeServer(monkeypatch, FILES, contents={"app/users.py": SWALLOW, "utils/date.py": 404})
    note = next(w for w in review(tmp_path)["warnings"] if "Could not download" in w)
    assert "request limit" not in note
