"""Questions for the PR author, and the optional missing-rationale check."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from diffs import ctx, d_add, d_modify, d_rename
from vibekill.models import Rationale
from vibekill.pipeline import run_review
from vibekill.scope.grouping import group_files
from vibekill.scope.intent import build_intent
from vibekill.scope.questions import build_questions, check_rationale
from vibekill.scope.signals import compute_signals
from vibekill.settings import Settings

USERS = {"title": "Add GET /users endpoint"}


def ask(context, *, rationale=None, **intent):
    files, _ = group_files(context, build_intent(**(intent or USERS)))
    signals = compute_signals(context, files, max_files=10, max_lines=400)
    return build_questions(files, signals, rationale)


def texts(questions) -> list[str]:
    return [q.text for q in questions]


# --------------------------------------------------------------------------- #
# Questions
# --------------------------------------------------------------------------- #
def test_untraced_file_gets_a_why_question():
    qs = ask(ctx(d_add("utils/date.py", ["x = 1"])))
    assert texts(qs) == ["Why does this PR touch `utils/date.py`? No link to the stated intent was found."]
    assert qs[0].path == "utils/date.py" and qs[0].code == "untraced"


def test_untraced_and_isolated_is_one_question_with_both_facts():
    context = ctx(d_add("app/api/users.py", ["x = 1"]), d_add("utils/date.py", ["def today():", "    return 1"]),
                  with_content=True)
    qs = [q for q in ask(context) if q.path == "utils/date.py"]
    assert len(qs) == 1
    assert "No link to the stated intent" in qs[0].text and "nothing else in this change" in qs[0].text.lower()


def test_core_and_supporting_files_get_no_question():
    context = ctx(d_add("app/api/users.py", ["x = 1"]), d_add("tests/test_users.py", ["def test_a():", "    pass"]),
                  d_modify("pyproject.toml", ["a=1"], ["a=2"]))
    assert ask(context) == []


def test_without_intent_an_isolated_file_gets_a_softer_question():
    context = ctx(d_add("app/users.py", ["def a():", "    pass"]), d_add("utils/date.py", ["def b():", "    pass"]),
                  with_content=True)
    qs = ask(context, title="wip")
    assert texts(qs) == [
        "Is `app/users.py` related to the rest of this change? Nothing else in this change imports or uses it.",
        "Is `utils/date.py` related to the rest of this change? Nothing else in this change imports or uses it.",
    ]


def test_without_intent_a_plain_file_gets_no_question():
    assert ask(ctx(d_add("utils/date.py", ["x = 1"])), title="wip") == []


def test_single_implementation_question():
    body = ["class Repo: ...", "class UserFactory:", "    def make(self):", "        return Repo()"]
    qs = ask(ctx(d_add("app/f.py", body), with_content=True))
    q = next(q for q in qs if q.code == "single_implementation")
    assert q.text.startswith("`UserFactory` is a new factory that creates 1 kind of object in this change.")
    assert q.text.endswith("Is the extra layer needed for this PR?")


def test_duplicate_function_question():
    body = ["    total = 0", "    for x in items:", "        total += x * 2", "    return total"]
    qs = ask(ctx(d_add("a/one.py", ["def one(items):", *body]), d_add("b/two.py", ["def two(items):", *body]),
                 with_content=True))
    q = next(q for q in qs if q.code == "duplicate_function" and q.path == "a/one.py")
    assert q.text == "`one` has the same body as `two` in b/two.py. Can one of them be reused?"


def test_size_question_is_a_question_not_a_verdict():
    context = ctx(*(d_add(f"m/f{i}.py", ["x = 1"]) for i in range(12)), with_content=True)
    qs = ask(context)
    q = next(q for q in qs if q.code == "size_vs_intent")
    assert q.path is None
    assert q.text.endswith("Could it be split, or can you explain how the files fit together?")


def test_formatting_rename_and_move_questions():
    block = ["def helper(a):", "    b = a + 1", "    c = b * 2", "    return c"]
    context = ctx(d_modify("a/fmt.py", ["x=1"], ["x = 1"]), d_rename("a/old.py", "a/new.py"),
                  d_modify("m/old.py", block, ["keep = 1"]), d_add("m/new.py", block))
    got = texts(ask(context))
    assert "Is the formatting change in `a/fmt.py` meant to be part of this PR?" in got
    assert "Is the rename of `a/old.py` to `a/new.py` needed for this PR?" in got
    assert "Was the code in `m/new.py` moved on purpose as part of this PR?" in got


def test_untraced_questions_come_first():
    context = ctx(d_modify("a/fmt.py", ["x=1"], ["x = 1"]), d_add("utils/date.py", ["x = 1"]))
    assert ask(context)[0].code == "untraced"


def test_questions_never_claim_a_verdict():
    body = ["class Repo: ...", "class UserFactory:", "    def make(self):", "        return Repo()"]
    context = ctx(d_add("app/f.py", body), d_add("utils/date.py", ["x = 1"]),
                  *(d_add(f"m/f{i}.py", ["x = 1"]) for i in range(12)), with_content=True)
    for q in ask(context):
        assert "?" in q.text
        assert q.text.isascii()
        low = q.text.lower()
        for banned in ("could be one", "unnecessary", "over-engineer", "wrong", "should not", "bad "):
            assert banned not in low


# --------------------------------------------------------------------------- #
# Missing rationale
# --------------------------------------------------------------------------- #
def groups_for(*diffs):
    context = ctx(*diffs)
    files, _ = group_files(context, build_intent(**USERS))
    return files


FOUR = (
    d_add("app/api/users.py", ["x = 1"]),
    d_add("tests/test_users.py", ["def test_a():", "    pass"]),
    d_add("utils/date.py", ["y = 1"]),
    d_add("config/limits.py", ["z = 1"]),
)


def test_no_description_is_not_checked():
    r = check_rationale("", groups_for(*FOUR))
    assert (r.status, r.uncovered) == ("not_checked", [])
    assert "no description" in r.note.lower()


def test_small_changes_are_not_checked():
    r = check_rationale("Adds the endpoint.", groups_for(d_add("a/b.py", ["x = 1"]), d_add("c/d.py", ["y = 1"])))
    assert r.status == "not_checked" and "small" in r.note.lower()


def test_description_that_covers_every_area_is_ok():
    body = "Endpoint in app/api. Tests in tests. utils/date.py needs a helper. config for limits."
    r = check_rationale(body, groups_for(*FOUR))
    assert (r.status, r.uncovered) == ("ok", [])


def test_description_that_mentions_no_area_is_missing():
    r = check_rationale("Adds the endpoint and some other stuff.", groups_for(*FOUR))
    assert r.status == "missing"
    assert r.uncovered == ["app", "config", "tests", "utils"]


def test_partial_coverage_lists_only_the_gaps():
    r = check_rationale("Endpoint in app/api with tests.", groups_for(*FOUR))
    assert r.status == "partial" and r.uncovered == ["config", "utils"]


def test_one_gap_is_partial_not_ok():
    r = check_rationale("Endpoint in app/api, tests in tests, helper in utils.", groups_for(*FOUR))
    assert (r.status, r.uncovered) == ("partial", ["config"])


def test_an_area_name_inside_another_word_is_not_a_mention():
    r = check_rationale("This application happens to contain utilities and testing.", groups_for(*FOUR))
    assert r.status == "missing"


def test_config_and_docs_files_do_not_count_as_areas():
    extra = (d_modify("pyproject.toml", ["a=1"], ["a=2"]), d_modify("docs/guide.md", ["x"], ["y z"]))
    r = check_rationale("app, tests, utils and config.", groups_for(*FOUR, *extra))
    assert r.status == "ok"


def test_a_file_name_counts_as_a_mention():
    body = "Changes users.py, test_users.py, date.py and limits.py."
    assert check_rationale(body, groups_for(*FOUR)).status == "ok"


def test_generated_files_do_not_need_a_rationale():
    context = ctx(*FOUR, excluded=["vendor/uv.lock"])
    files, _ = group_files(context, build_intent(**USERS))
    r = check_rationale("app/api, tests, utils and config.", files)
    assert r.status == "ok"


def test_missing_rationale_becomes_one_question_naming_the_gaps():
    files = groups_for(*FOUR)
    rationale = check_rationale("Adds the endpoint.", files)
    qs = build_questions(files, [], rationale)
    q = next(q for q in qs if q.code == "missing_rationale")
    assert q.text == (
        "The description doesn't say why these areas changed: `app`, `config`, `tests`, `utils`. "
        "Can you add a line for each?"
    )


def test_ok_and_not_checked_rationale_add_no_question():
    files = groups_for(*FOUR)
    for r in (Rationale(status="ok"), Rationale(status="not_checked", note="x")):
        assert all(q.code != "missing_rationale" for q in build_questions(files, [], r))


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #
def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "r"
    repo.mkdir()

    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (repo / "keep.txt").write_text("x\n")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    for path in ("app/api/users.py", "tests/test_users.py", "utils/date.py", "config/limits.py"):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("x = 1\n")
    git("add", ".")
    git("commit", "-q", "-m", "wip")
    return repo


def _json(tmp_path, body, **scope):
    settings = Settings.load(llm={"provider": "none"}, tools={"enabled": False}, scope=scope)
    run = run_review(settings, repo_path=_repo(tmp_path), base="HEAD~1", write=False,
                     pr_title="Add GET /users endpoint", pr_body=body)
    return json.loads(json.dumps(run.result.to_dict()))["comprehension"]


def test_pipeline_reports_questions_and_rationale(tmp_path):
    payload = _json(tmp_path, "Adds the endpoint.")
    assert payload["rationale"]["status"] == "missing"
    codes = {q["code"] for q in payload["questions"]}
    assert {"untraced", "missing_rationale"} <= codes


def test_pipeline_without_a_description_does_not_nag(tmp_path):
    payload = _json(tmp_path, None)
    assert payload["rationale"]["status"] == "not_checked"
    assert all(q["code"] != "missing_rationale" for q in payload["questions"])


def test_the_rationale_check_can_be_switched_off(tmp_path):
    payload = _json(tmp_path, "Adds the endpoint.", check_rationale=False)
    assert payload["rationale"]["status"] == "not_checked"
    assert all(q["code"] != "missing_rationale" for q in payload["questions"])
