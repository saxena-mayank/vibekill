"""One-line explanations: templates first, an optional model note second."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from diffs import ctx, d_add, d_delete, d_modify, d_rename
from vibekill.llm import LLMClient, LLMError
from vibekill.models import FileGroup
from vibekill.pipeline import run_review
from vibekill.scope import explain
from vibekill.scope.explain import GROUP_TEXT, WHY, add_model_notes, explain_files
from vibekill.scope.grouping import group_files
from vibekill.scope.intent import build_intent
from vibekill.settings import LLMSettings, Settings


def explained(context, **intent):
    files, _ = group_files(context, build_intent(**intent))
    explain_files(files, context)
    return {f.path: f for f in files}


USERS = {"title": "Add GET /users endpoint"}


# --------------------------------------------------------------------------- #
# Templates
# --------------------------------------------------------------------------- #
def test_every_reason_code_in_grouping_has_a_why_template():
    source = (Path(explain.__file__).parent / "grouping.py").read_text()
    reasons = set(re.findall(r'"((?:core|supporting|incidental|untraced|unclassified)\.\w+)"', source))
    assert reasons, "no reason codes found; the pattern is out of date"
    assert reasons <= set(WHY)


def test_every_group_has_a_description():
    assert set(GROUP_TEXT) == {"CORE", "SUPPORTING", "INCIDENTAL", "UNTRACED", "UNCLASSIFIED"}


def test_why_includes_the_evidence():
    g = explained(ctx(d_add("app/api/users.py", ["x = 1"])), **USERS)["app/api/users.py"]
    assert "Probably needed" in g.why and "user" in g.why


def test_untraced_why_asks_for_an_explanation_without_blaming():
    g = explained(ctx(d_add("utils/date.py", ["x = 1"])), **USERS)["utils/date.py"]
    assert "No link" in g.why and "author" in g.why
    assert "bad" not in g.why.lower() and "wrong" not in g.why.lower()


def test_no_intent_why_says_how_to_supply_one():
    g = explained(ctx(d_add("utils/date.py", ["x = 1"])))["utils/date.py"]
    assert "--pr-title" in g.why


def test_new_file_what_names_the_definitions():
    g = explained(ctx(d_add("app/a.py", ["def make_user():", "    pass", "class UserOut: ..."])), **USERS)["app/a.py"]
    assert g.what == "New file, 3 lines. Adds `make_user` and `UserOut`."


def test_four_names_are_all_listed():
    lines = [text for i in range(4) for text in (f"def f{i}():", "    pass")]
    g = explained(ctx(d_add("app/a.py", lines)), **USERS)["app/a.py"]
    assert "`f0`, `f1`, `f2` and `f3`" in g.what


def test_long_name_lists_are_shortened():
    lines = [text for i in range(5) for text in (f"def f{i}():", "    pass")]
    g = explained(ctx(d_add("app/a.py", lines)), **USERS)["app/a.py"]
    assert "`f0`, `f1`, `f2` and 2 more" in g.what


def test_deleted_file_what():
    g = explained(ctx(d_delete("old/x.py", ["a = 1", "b = 2"])), **USERS)["old/x.py"]
    assert g.what == "Deleted, 2 lines removed."


def test_pure_rename_what():
    g = explained(ctx(d_rename("a/old.py", "a/new.py")), **USERS)["a/new.py"]
    assert g.what == "Renamed from a/old.py. The contents did not change."


def test_modified_file_what_counts_lines_and_uses_the_hunk_heading():
    diff = (
        "diff --git a/m/x.py b/m/x.py\n--- a/m/x.py\n+++ b/m/x.py\n"
        "@@ -10,2 +10,3 @@ def compute_total(items):\n-    a = 1\n+    a = 2\n+    b = 3\n"
    )
    g = explained(ctx(diff), **USERS)["m/x.py"]
    assert g.what == "Edits 3 lines (+2, -1). Changes code in `compute_total`."


def test_singular_line_wording():
    g = explained(ctx(d_modify("m/x.py", ["a = 1"], ["a = 2"])), **USERS)["m/x.py"]
    assert g.what.startswith("Edits 2 lines (+1, -1)")
    g = explained(ctx(d_add("m/y.py", ["a = 1"])), **USERS)["m/y.py"]
    assert g.what.startswith("New file, 1 line.")


def test_generated_file_what_has_no_diff_to_describe():
    g = explained(ctx(excluded=["uv.lock"]), **USERS)["uv.lock"]
    assert g.what == "A generated or lock file. Its contents were not reviewed."


def test_text_is_plain_ascii():
    context = ctx(d_add("a.py", ["def f(): ..."]), d_rename("b/o.py", "b/n.py"), excluded=["uv.lock"])
    for g in explained(context, **USERS).values():
        assert (g.what + g.why).isascii()


# --------------------------------------------------------------------------- #
# Model notes
# --------------------------------------------------------------------------- #
class FakeClient:
    """Just enough of LLMClient for add_model_notes."""

    def __init__(self, reply: str | Exception, available: bool = True):
        self.reply, self.available, self.calls = reply, available, []

    def chat(self, system: str, user: str, *, json_mode: bool = True) -> str:
        self.calls.append(user)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def reply(*items) -> str:
    return json.dumps({"files": [{"path": p, "sentence": s, "quote": q} for p, s, q in items]})


def setup(*diffs):
    context = ctx(*diffs)
    files, _ = group_files(context, build_intent(**USERS))
    explain_files(files, context)
    return context, files


def test_verified_quote_sets_the_model_note():
    context, files = setup(d_add("app/a.py", ["def list_users():", "    return fetch_all_users()"]))
    client = FakeClient(reply(("app/a.py", "Adds a function that returns every user.", "return fetch_all_users()")))
    added, dropped, error = add_model_notes(files, context, client)
    assert (added, dropped, error) == (1, 0, None)
    assert files[0].model_note == "Adds a function that returns every user."


def test_a_quote_that_is_not_in_the_diff_is_dropped_and_counted():
    context, files = setup(d_add("app/a.py", ["def list_users():", "    return []"]))
    client = FakeClient(reply(("app/a.py", "Sends an email to admins.", "send_email(admin)")))
    added, dropped, _ = add_model_notes(files, context, client)
    assert (added, dropped) == (0, 1)
    assert files[0].model_note == ""


def test_a_quote_from_an_unchanged_line_does_not_count():
    diff = d_modify("app/a.py", ["x = 1"], ["x = 2"], before=["def existing_function(value):"])
    context, files = setup(diff)
    client = FakeClient(reply(("app/a.py", "Changes the existing function.", "def existing_function(value):")))
    assert add_model_notes(files, context, client)[:2] == (0, 1)


def test_unknown_paths_and_overlong_sentences_are_dropped():
    context, files = setup(d_add("app/a.py", ["def list_users():", "    return []"]))
    client = FakeClient(reply(("nope.py", "x", "return []"), ("app/a.py", "word " * 80, "return []")))
    assert add_model_notes(files, context, client)[:2] == (0, 2)


def test_multiline_sentences_are_dropped():
    context, files = setup(d_add("app/a.py", ["def list_users():", "    return []"]))
    client = FakeClient(reply(("app/a.py", "line one\nline two", "return []")))
    assert add_model_notes(files, context, client)[:2] == (0, 1)


def test_the_model_cannot_change_group_or_reason():
    context, files = setup(d_add("utils/date.py", ["def today():", "    return 1"]))
    before = [(f.group, f.reason, f.why) for f in files]
    add_model_notes(files, context, FakeClient(reply(("utils/date.py", "Core feature work.", "return 1"))))
    assert [(f.group, f.reason, f.why) for f in files] == before


def test_bad_json_is_reported_not_raised():
    context, files = setup(d_add("app/a.py", ["def f():", "    pass"]))
    added, dropped, error = add_model_notes(files, context, FakeClient("not json at all"))
    assert added == 0 and error and "unreadable" in error


def test_model_failure_is_reported_not_raised():
    context, files = setup(d_add("app/a.py", ["def f():", "    pass"]))
    _, _, error = add_model_notes(files, context, FakeClient(LLMError("timeout")))
    assert error and "timeout" in error


def test_no_model_means_no_call():
    context, files = setup(d_add("app/a.py", ["def f():", "    pass"]))
    client = FakeClient("{}", available=False)
    assert add_model_notes(files, context, client) == (0, 0, None)
    assert client.calls == []


def test_only_changed_code_is_sent_for_non_generated_files():
    context, files = setup(d_add("app/a.py", ["def f():", "    pass"]), d_delete("old.py", ["gone = 1"]))
    client = FakeClient(reply())
    add_model_notes(files, context, client)
    assert "app/a.py" in client.calls[0] and "old.py" not in client.calls[0]


def test_many_files_are_sent_in_batches():
    diffs = [d_add(f"app/f{i}.py", [f"def f{i}():", "    pass"]) for i in range(12)]
    context, files = setup(*diffs)
    client = FakeClient(reply())
    add_model_notes(files, context, client)
    assert 1 < len(client.calls) <= 4


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #
def _repo(tmp_path: Path) -> Path:
    import subprocess

    repo = tmp_path / "r"
    repo.mkdir()

    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (repo / "a.py").write_text("x = 1\n")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    (repo / "users.py").write_text("def list_users():\n    return fetch_all_users()\n")
    git("add", ".")
    git("commit", "-q", "-m", "wip")
    return repo


def test_pipeline_json_has_text_without_a_model(tmp_path):
    settings = Settings.load(llm={"provider": "none"}, tools={"enabled": False})
    run = run_review(settings, repo_path=_repo(tmp_path), base="HEAD~1", write=False, pr_title="Add users endpoint")
    payload = run.result.to_dict()["comprehension"]
    f = payload["files"][0]
    assert f["what"] and f["why"] and f["model_note"] == ""
    assert payload["group_text"]["UNTRACED"]


def test_pipeline_adds_a_verified_model_note(tmp_path, monkeypatch):
    client = LLMClient(settings=LLMSettings(), provider="ollama")
    client.chat = lambda system, user, json_mode=True: (  # type: ignore[method-assign]
        reply(("users.py", "Adds a function that returns all users.", "return fetch_all_users()"))
        if "users.py" in user and "plain" in system.lower()
        else "{}"
    )
    monkeypatch.setattr("vibekill.pipeline.build_client", lambda _settings: client)
    settings = Settings.load(
        llm={"provider": "ollama"},
        tools={"enabled": False},
        agents={n: {"enabled": False} for n in ("security", "quality", "testing", "complexity")},
    )
    run = run_review(settings, repo_path=_repo(tmp_path), base="HEAD~1", write=False, pr_title="Add users endpoint")
    files = run.result.to_dict()["comprehension"]["files"]
    assert files[0]["model_note"] == "Adds a function that returns all users."


@pytest.mark.parametrize("group", ["CORE", "UNTRACED"])
def test_filegroup_defaults_keep_old_constructors_working(group):
    assert FileGroup(path="a.py", group=group, reason="x").what == ""
