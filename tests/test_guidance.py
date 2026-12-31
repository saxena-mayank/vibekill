"""Plain-language help for deciding whether to flag a finding or let it go."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from vibekill.aggregate import verdict_for
from vibekill.models import Category, Finding, Severity, Verdict
from vibekill.report.guidance import RULES, explain_finding, review_view
from vibekill.settings import Settings

HEURISTICS = Path(__file__).resolve().parent.parent / "src" / "vibekill" / "analysis" / "heuristics.py"


def finding(**kw) -> Finding:
    base = {"title": "t", "body": "b", "category": Category.QUALITY, "severity": Severity.MINOR,
            "path": "app.py", "line": 3, "source": "heuristic", "agent": "heuristics", "rule_id": ""}
    base.update(kw)
    return Finding(**base)


# --------------------------------------------------------------------------- #
# One finding
# --------------------------------------------------------------------------- #
def test_every_built_in_rule_has_plain_guidance():
    source = HEURISTICS.read_text()
    rules = set(re.findall(r'rule="([a-z]+\.[a-z_]+)"', source)) | set(re.findall(r'^\s+"([a-z]+\.[a-z_]+)",$', source, re.M))
    assert len(rules) >= 15, rules
    missing = {r for r in rules if f"vibekill.{r}" not in RULES}
    assert not missing


@pytest.mark.parametrize(
    ("severity", "action"),
    [(Severity.BLOCKER, "Fix before merging"), (Severity.MAJOR, "Look at this before merging"),
     (Severity.MINOR, "Your call"), (Severity.INFO, "Fine to let go")],
)
def test_the_suggested_action_follows_severity(severity, action):
    assert explain_finding(finding(severity=severity)).action_label == action


def test_a_built_in_finding_gets_a_plain_title_meaning_and_let_go_hint():
    g = explain_finding(finding(rule_id="vibekill.correctness.broad_except", title="Overly broad `except Exception`",
                                body="`except Exception` also catches AttributeError and TypeError..."))
    assert g.title == "Catches every kind of error"
    assert "hide real bugs" in g.what
    assert g.let_go_if.startswith("this is a top-level handler")
    assert "AttributeError" in g.detail  # the developer text is still there
    assert g.found_by == "vibekill built-in check"


def test_tool_codes_are_translated():
    g = explain_finding(finding(source="tool", agent="bandit", rule_id="bandit.B110",
                                title="B110: Try, Except, Pass detected.", body="Try, Except, Pass detected."))
    assert g.title == "Error is caught and ignored"
    assert g.found_by == "bandit (security checker)"
    assert "B110" in g.detail


def test_tool_prefixes_and_fallbacks():
    assert explain_finding(finding(source="tool", agent="ruff", rule_id="ruff.F999")).title == "Likely code mistake"
    assert explain_finding(finding(source="tool", agent="bandit", rule_id="bandit.B699")).title == "Runs a system command"
    unknown = explain_finding(finding(source="tool", agent="semgrep", rule_id="my.rule"))
    assert unknown.title == "Matched one of your rules"


def test_an_ai_finding_keeps_its_own_words_and_says_how_sure_it_is():
    g = explain_finding(finding(source="llm", agent="security", category=Category.SECURITY,
                                title="Token logged in plain text", body="The refresh token is written to the log.",
                                tags=["evidence-verified"]))
    assert g.title == "Token logged in plain text" and g.what == "The refresh token is written to the log."
    assert g.found_by == "AI security reviewer"
    assert "quoted this exact line" in g.trust and "can still be wrong" in g.trust
    assert "cannot reach this code" in g.let_go_if


def test_agreement_between_a_rule_and_the_ai_is_called_out():
    g = explain_finding(finding(source="llm", agent="quality", tags=["evidence-verified", "corroborated"]))
    assert "automatic rule found the same problem" in g.trust


def test_a_capped_ai_finding_says_why():
    g = explain_finding(finding(source="llm", agent="quality", tags=["evidence-relocated", "capped-uncorroborated"]))
    assert "line number corrected" in g.trust and "no automatic rule agreed" in g.trust


def test_every_text_is_plain_ascii_without_jargon():
    for key, (title, what, let_go) in RULES.items():
        text = f"{title} {what} {let_go}"
        assert text.isascii(), key
        for word in ("AST", "regex", "heuristic", "corroborat", "evidence gate"):
            assert word not in text, (key, word)
        assert len(what) <= 160 and len(let_go) <= 130, key


# --------------------------------------------------------------------------- #
# Verdicts
# --------------------------------------------------------------------------- #
def test_verdict_for_matches_the_existing_policy():
    assert verdict_for([], Severity.BLOCKER) is Verdict.APPROVE
    assert verdict_for([finding(severity=Severity.MINOR)], Severity.BLOCKER) is Verdict.COMMENT
    assert verdict_for([finding(severity=Severity.MAJOR)], Severity.MAJOR) is Verdict.REQUEST_CHANGES
    assert verdict_for([finding(severity=Severity.INFO)], Severity.BLOCKER) is Verdict.APPROVE


def _result(tmp_path, findings, *, agents=None, model_mode="none", fail_on="blocker", analyzers=None):
    import uuid

    from repos import over_reach_result

    where = tmp_path / uuid.uuid4().hex
    where.mkdir()
    result = over_reach_result(where)
    result.findings = findings
    result.verdict = verdict_for(findings, Severity.parse(fail_on))  # as the review itself would
    result.policy["fail_on"] = fail_on
    result.policy["model"] = {"mode": model_mode, "line": f"Model: {model_mode}", "host": "", "model": ""}
    if agents is not None:
        result.agent_results = agents
    if analyzers is not None:
        result.analyzer_results = analyzers
    return result


def test_review_is_split_into_checks_then_ai_then_overall(tmp_path):
    from vibekill.models import AgentResult

    rule = finding(source="tool", agent="ruff", rule_id="ruff.F401", severity=Severity.INFO)
    ai = finding(source="llm", agent="security", severity=Severity.MAJOR, tags=["evidence-verified"])
    view = review_view(_result(tmp_path, [rule, ai], model_mode="external",
                               agents=[AgentResult(name="security", findings=[ai], model="m")]))
    assert [c.rule_id for c in view["checks"]["cards"]] == ["ruff.F401"]
    assert [c.found_by for c in view["ai"]["cards"]] == ["AI security reviewer"]
    assert view["checks"]["verdict_label"] == "No blocking issues"
    assert view["ai"]["verdict_label"] == "Comments to address"
    assert view["overall"]["verdict_label"] == "Comments to address"


def test_cards_are_ordered_most_urgent_first(tmp_path):
    items = [finding(severity=s, line=i) for i, s in enumerate([Severity.INFO, Severity.BLOCKER, Severity.MINOR, Severity.MAJOR])]
    cards = review_view(_result(tmp_path, items))["checks"]["cards"]
    assert [c.action for c in cards] == ["fix", "look", "call", "let_go"]


def test_overall_reason_names_the_threshold(tmp_path):
    view = review_view(_result(tmp_path, [finding(severity=Severity.MINOR)] * 3, fail_on="info"))
    assert view["overall"]["verdict_label"] == "Changes requested"
    assert "3 findings are at or above 'info'" in view["overall"]["reason"]
    view = review_view(_result(tmp_path, [finding(severity=Severity.MINOR)]))
    assert "Nothing reached 'blocker'" in view["overall"]["reason"] and "1 finding is" in view["overall"]["reason"]
    assert "Nothing above 'info'" in review_view(_result(tmp_path, []))["overall"]["reason"]


def test_overall_warns_when_the_ai_did_not_run_or_failed(tmp_path):
    from vibekill.models import AgentResult

    none = review_view(_result(tmp_path, []))
    assert not none["ai"]["ran"]
    assert any("automatic checks only" in c for c in none["overall"]["caveats"])
    failed = review_view(_result(tmp_path, [], model_mode="external", agents=[
        AgentResult(name="complexity", error="model call failed: HTTP 400: bad"),
        AgentResult(name="security", model="m")]))
    assert failed["ai"]["ran"]
    assert any("1 of 2 AI reviewers failed" in c for c in failed["overall"]["caveats"])
    row = next(a for a in failed["ai"]["agents"] if a["name"] == "complexity")
    assert row["status"] == "failed" and "HTTP 400" in row["note"]


def test_tool_rows_say_plainly_what_ran(tmp_path):
    analyzers = [
        {"name": "ruff", "ran": True, "error": None, "skipped_reason": None, "finding_count": 180},
        {"name": "bandit", "ran": False, "error": "boom", "skipped_reason": None, "finding_count": 0},
        {"name": "semgrep", "ran": False, "error": None, "available": False,
         "skipped_reason": "optional, not installed; add it with: pip install 'vibekill[analysers]'", "finding_count": 0},
    ]
    rule = finding(source="tool", agent="ruff", rule_id="ruff.F401")
    rows = {r["name"]: r for r in review_view(_result(tmp_path, [rule], analyzers=analyzers))["checks"]["tools"]}
    assert rows["ruff"]["status"] == "ran" and rows["ruff"]["count"] == 1  # what survived, not the raw 180
    assert rows["bandit"]["status"] == "failed"
    assert rows["semgrep"]["status"] == "optional"
    assert rows["built-in"]["status"] == "ran"
    assert rows["ruff"]["label"] == "ruff (code errors)"
    caveats = review_view(_result(tmp_path, [], analyzers=analyzers))["overall"]["caveats"]
    assert any("bandit" in c for c in caveats) and not any("semgrep" in c for c in caveats)


# --------------------------------------------------------------------------- #
# Markdown follows the same three steps
# --------------------------------------------------------------------------- #
def test_markdown_shows_checks_then_ai_then_verdict(tmp_path):
    from vibekill.models import AgentResult
    from vibekill.report import render_markdown

    rule = finding(source="tool", agent="bandit", rule_id="bandit.B110", title="B110: Try, Except, Pass detected.",
                   severity=Severity.MINOR, evidence="except Exception: pass")
    ai = finding(source="llm", agent="security", category=Category.SECURITY, severity=Severity.MAJOR,
                 title="Token logged", body="The token is written to the log.", tags=["evidence-verified"])
    text = render_markdown(_result(tmp_path, [rule, ai], model_mode="external",
                                   agents=[AgentResult(name="security", findings=[ai], model="m")]))
    steps = [text.index(h) for h in ("## 1. Automatic checks", "## 2. AI review", "## 3. Overall verdict")]
    assert steps == sorted(steps)
    checks = text[steps[0]:steps[1]]
    assert "Your call: Error is caught and ignored" in checks and "Fine to let go if" in checks
    assert "Token logged" in text[steps[1]:steps[2]]
    assert "**Comments to address**" in text[steps[2]:]
    assert "B110" in checks  # the technical id is still there for developers


def test_rule_cards_do_not_repeat_the_same_trust_sentence():
    g = explain_finding(finding(source="tool", agent="ruff", rule_id="ruff.F401"))
    assert g.trust == ""


def test_choosing_no_model_is_not_reported_as_a_problem(tmp_path):
    from repos import over_reach_result

    result = over_reach_result(tmp_path)
    assert not any("No local model was reachable" in w or "llm.base_url" in w for w in result.warnings)


def test_a_model_that_did_not_answer_is_reported_plainly(tmp_path, monkeypatch):
    from repos import over_reach_repo
    from vibekill.llm import LLMClient
    from vibekill.pipeline import run_review
    from vibekill.settings import LLMSettings, Settings

    monkeypatch.setattr("vibekill.pipeline.build_client",
                        lambda s: LLMClient(settings=LLMSettings(provider="ollama"), provider="none"))
    settings = Settings.load(llm={"provider": "ollama"}, tools={"enabled": False})
    run = run_review(settings, repo_path=over_reach_repo(tmp_path), base="HEAD~1", write=False)
    assert any(w.startswith("No model answered at http://127.0.0.1:11434") for w in run.result.warnings)


# --------------------------------------------------------------------------- #
# A check says what it looked at, so "0 findings" is distinguishable from "didn't look"
# --------------------------------------------------------------------------- #
def test_rows_say_how_many_files_were_scanned_and_what_for(tmp_path):
    analyzers = [{"name": "ruff", "ran": True, "error": None, "skipped_reason": None, "finding_count": 0,
                  "files_scanned": 14}]
    rows = {r["name"]: r for r in review_view(_result(tmp_path, [], analyzers=analyzers))["checks"]["tools"]}
    assert rows["ruff"]["result"] == "Ran on 14 files: nothing found"
    assert "undefined names" in rows["ruff"]["looks_for"] and "not style" in rows["ruff"]["looks_for"]
    assert rows["built-in"]["looks_for"].startswith("Swallowed errors")


def test_result_text_pluralises_and_counts():
    from vibekill.report.guidance import status_text

    row = {"status": "ran", "count": 1, "scanned": 1, "note": ""}
    assert status_text(row) == "Ran on 1 file: 1 finding"
    assert status_text({**row, "count": 3, "scanned": 5}) == "Ran on 5 files: 3 findings"
    assert status_text({**row, "count": 0, "scanned": 5}) == "Ran on 5 files: nothing found"
    assert status_text({**row, "scanned": 0}) == "Ran: 1 finding"


def test_pull_request_links_say_the_projects_own_ruff_settings_are_not_used(tmp_path):
    analyzers = [{"name": "ruff", "ran": True, "error": None, "skipped_reason": None, "finding_count": 0,
                  "files_scanned": 3}]
    result = _result(tmp_path, [], analyzers=analyzers)
    local = {r["name"]: r for r in review_view(result)["checks"]["tools"]}["ruff"]["looks_for"]
    result.context.mode = "github"
    remote = {r["name"]: r for r in review_view(result)["checks"]["tools"]}["ruff"]["looks_for"]
    assert "project's own" not in local and "project's own ruff settings" in remote


def test_scanned_counts_come_from_the_real_runs(tmp_path):
    from conftest import make_context
    from vibekill.analysis import tools

    (tmp_path / "app.py").write_text("import os\n\n\ndef f():\n    return 1\n")
    context = make_context("app.py", (tmp_path / "app.py").read_text().splitlines())
    context.meta.root = str(tmp_path)
    outcome = tools.run_ruff(context, Settings(llm={"provider": "none"}))
    assert outcome.files_scanned == 1 and outcome.to_dict()["files_scanned"] == 1


def test_markdown_and_html_show_the_looks_for_column(tmp_path):
    from vibekill.report import render_markdown
    from vibekill.report.renderer import render_html

    result = _result(tmp_path, [])
    assert "| Check | Looks for | Result |" in render_markdown(result)
    assert "Looks for" in render_html(result)
