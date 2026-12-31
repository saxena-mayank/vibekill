"""vibekill's own semgrep rules: they are tested, shipped, and used by default."""
from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

from conftest import make_context
from vibekill.analysis import tools
from vibekill.models import Category, Severity
from vibekill.report.guidance import RULES, explain_finding
from vibekill.settings import Settings

ROOT = Path(__file__).resolve().parent.parent
RULES_DIR = ROOT / "src" / "vibekill" / "rules"
CASES = ROOT / "tests" / "semgrep"
SEMGREP = tools.find_tool("semgrep")
needs_semgrep = pytest.mark.skipif(not SEMGREP, reason="semgrep is not installed")


def all_rules() -> list[dict]:
    return [r for f in sorted(RULES_DIR.glob("*.yaml")) for r in yaml.safe_load(f.read_text())["rules"]]


# --------------------------------------------------------------------------- #
# The rules themselves
# --------------------------------------------------------------------------- #
@needs_semgrep
def test_every_rule_passes_its_own_must_match_and_must_not_match_cases():
    done = subprocess.run([SEMGREP, "--test", "--config", str(RULES_DIR), str(CASES), "--metrics", "off"],
                          capture_output=True, text=True, timeout=240)
    assert "All tests passed" in done.stdout + done.stderr, done.stdout + done.stderr


def test_every_rule_has_both_kinds_of_test_case():
    text = "\n".join(p.read_text() for p in CASES.iterdir() if p.is_file())
    for rule in all_rules():
        assert re.search(rf"ruleid: {re.escape(rule['id'])}\b", text), f"{rule['id']} has no must-match case"
        assert re.search(rf"ok: {re.escape(rule['id'])}\b", text), f"{rule['id']} has no must-not-match case"


def test_every_rule_is_described_in_plain_words():
    for rule in all_rules():
        assert rule["id"].startswith("vibekill-")
        assert rule["metadata"]["category"] in {"security", "correctness"}
        assert rule["metadata"]["shortDescription"] and rule["message"].isascii() and len(rule["message"]) < 260
        assert rule["id"] in RULES, f"{rule['id']} needs an entry in report/guidance.py RULES"


def test_errors_are_kept_for_near_certain_problems_only():
    errors = {r["id"] for r in all_rules() if r["severity"] == "ERROR"}
    assert errors == {"vibekill-jwt-signature-not-checked", "vibekill-js-tls-check-disabled"}


def test_guidance_for_a_rule_is_plain_and_shows_the_original_text():
    from vibekill.models import Finding

    f = Finding(title="Secret written to the log", body="A password ...", category=Category.SECURITY,
                severity=Severity.MAJOR, source="tool", agent="semgrep", rule_id="vibekill-log-sensitive-value")
    g = explain_finding(f)
    assert g.title == "Secret written to the log" and g.found_by == "semgrep (security rules)"
    assert g.let_go_if and "vibekill-log-sensitive-value" in g.detail


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_semgrep_comes_with_vibekill_and_the_old_extra_still_installs():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    names = {re.split(r"[<>=\[ ]", d)[0] for d in project["project"]["dependencies"]}
    assert {"ruff", "bandit", "semgrep"} <= names
    assert project["project"]["optional-dependencies"]["analysers"] == []
    assert "rules/*.yaml" in project["tool"]["setuptools"]["package-data"]["vibekill"]


def test_the_rule_test_cases_are_not_linted_as_project_code():
    ruff = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["ruff"]
    assert "tests/semgrep" in ruff["extend-exclude"]


# --------------------------------------------------------------------------- #
# Running them
# --------------------------------------------------------------------------- #
def project(tmp_path: Path, name: str, text: str):
    target = tmp_path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    context = make_context(name, text.splitlines())
    context.meta.root = str(tmp_path)
    return context


LOGGER = 'import logging\nlogger = logging.getLogger(__name__)\n\n\ndef login(token):\n    logger.info(f"login {token}")\n'


@needs_semgrep
def test_the_bundled_rules_run_by_default_even_in_an_air_gapped_review(tmp_path):
    settings = Settings(llm={"provider": "none"})
    assert settings.enforce_airgap and settings.tools.semgrep_configs == []
    outcome = tools.run_semgrep(project(tmp_path, "app/auth.py", LOGGER), settings)
    assert outcome.ran, outcome.skipped_reason or outcome.error
    (finding,) = outcome.findings
    assert finding.rule_id == "vibekill-log-sensitive-value"
    assert finding.severity is Severity.MAJOR and finding.category is Category.SECURITY
    assert finding.path == "app/auth.py" and finding.line == 6
    assert outcome.files_scanned == 1


@needs_semgrep
def test_the_evidence_is_the_real_line_not_requires_login(tmp_path):
    (finding,) = tools.run_semgrep(project(tmp_path, "app/auth.py", LOGGER), Settings(llm={"provider": "none"})).findings
    assert finding.evidence == 'logger.info(f"login {token}")'
    assert "login" in finding.evidence and "requires" not in finding.evidence


@needs_semgrep
def test_javascript_and_typescript_files_are_covered(tmp_path):
    js = project(tmp_path, "web/app.js", "function show(html) {\n  el.innerHTML = html;\n}\n")
    ts = project(tmp_path, "web/app.ts", "export function run(code: string) {\n  eval(code);\n}\n")
    settings = Settings(llm={"provider": "none"})
    assert [f.rule_id for f in tools.run_semgrep(js, settings).findings] == ["vibekill-js-unsafe-html"]
    assert [f.rule_id for f in tools.run_semgrep(ts, settings).findings] == ["vibekill-js-eval"]


@needs_semgrep
def test_code_that_is_fine_produces_nothing(tmp_path):
    clean = project(tmp_path, "app/ok.py", "def add(a, b=None):\n    return a + (b or 0)\n")
    outcome = tools.run_semgrep(clean, Settings(llm={"provider": "none"}))
    assert outcome.ran and outcome.findings == [] and outcome.files_scanned == 1


@needs_semgrep
def test_your_own_rules_run_alongside_the_bundled_ones(tmp_path):
    (tmp_path / "mine.yaml").write_text(
        "rules:\n  - id: no-print\n    languages: [python]\n    severity: WARNING\n    message: no print\n"
        "    pattern: print(...)\n")
    context = project(tmp_path, "app/auth.py", LOGGER + '    print("hi")\n')
    settings = Settings(llm={"provider": "none"}, tools={"semgrep_configs": [str(tmp_path / "mine.yaml")]})
    ids = sorted(f.rule_id.rsplit(".", 1)[-1] for f in tools.run_semgrep(context, settings).findings)
    assert ids == ["no-print", "vibekill-log-sensitive-value"]


def test_bundled_rules_can_be_switched_off(tmp_path):
    settings = Settings(llm={"provider": "none"}, tools={"semgrep_bundled_rules": False})
    outcome = tools.run_semgrep(project(tmp_path, "app/auth.py", LOGGER), settings)
    assert not outcome.ran and "no local rules configured" in outcome.skipped_reason


def test_the_command_never_contacts_semgrep_and_uses_the_bundled_folder(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, cwd, timeout):
        seen["cmd"] = cmd
        return 0, '{"results": []}', ""

    monkeypatch.setattr(tools, "_run", fake_run)
    monkeypatch.setattr(tools, "find_tool", lambda name: "/bin/semgrep")
    tools.run_semgrep(project(tmp_path, "app/auth.py", LOGGER), Settings(llm={"provider": "none"}))
    cmd = seen["cmd"]
    assert cmd[cmd.index("--metrics") + 1] == "off" and "--disable-version-check" in cmd
    assert "auto" not in cmd
    assert str(RULES_DIR) in cmd


def test_a_semgrep_crash_is_reported_not_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "_run", lambda cmd, cwd, timeout: (2, "", "boom: bad rule"))
    monkeypatch.setattr(tools, "find_tool", lambda name: "/bin/semgrep")
    outcome = tools.run_semgrep(project(tmp_path, "app/auth.py", LOGGER), Settings(llm={"provider": "none"}))
    assert not outcome.ran and "boom" in outcome.error


def test_a_missing_semgrep_says_to_reinstall_not_that_it_is_optional(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "find_tool", lambda name: None)
    outcome = tools.run_semgrep(project(tmp_path, "app/auth.py", LOGGER), Settings(llm={"provider": "none"}))
    assert "not installed" in outcome.skipped_reason and "reinstall vibekill" in outcome.skipped_reason
    assert "optional" not in outcome.skipped_reason


# --------------------------------------------------------------------------- #
# Only run where the rules apply
# --------------------------------------------------------------------------- #
def test_a_change_with_no_python_or_javascript_skips_semgrep_without_starting_it(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "_run", lambda *a, **k: pytest.fail("semgrep should not have started"))
    monkeypatch.setattr(tools, "find_tool", lambda name: "/bin/semgrep")
    outcome = tools.run_semgrep(project(tmp_path, "docs/notes.md", "# Notes\n"), Settings(llm={"provider": "none"}))
    assert not outcome.ran and "no Python, JavaScript or TypeScript files" in outcome.skipped_reason


def test_only_the_files_the_rules_cover_are_scanned_and_counted(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(tools, "_run", lambda cmd, cwd, timeout: seen.update(cmd=cmd) or (0, "{}", ""))
    monkeypatch.setattr(tools, "find_tool", lambda name: "/bin/semgrep")
    context = project(tmp_path, "app/a.py", "x = 1\n")
    context.files += project(tmp_path, "web/b.ts", "let y = 2;\n").files + project(tmp_path, "README.md", "hi\n").files
    outcome = tools.run_semgrep(context, Settings(llm={"provider": "none"}))
    assert [a for a in seen["cmd"] if a.endswith((".py", ".ts", ".md"))] == ["app/a.py", "web/b.ts"]
    assert outcome.files_scanned == 2


def test_your_own_rules_still_see_every_file(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(tools, "_run", lambda cmd, cwd, timeout: seen.update(cmd=cmd) or (0, "{}", ""))
    monkeypatch.setattr(tools, "find_tool", lambda name: "/bin/semgrep")
    (tmp_path / "mine.yaml").write_text("rules: []\n")
    context = project(tmp_path, "docs/notes.md", "# Notes\n")
    settings = Settings(llm={"provider": "none"}, tools={"semgrep_configs": [str(tmp_path / "mine.yaml")]})
    outcome = tools.run_semgrep(context, settings)
    assert "docs/notes.md" in seen["cmd"] and outcome.files_scanned == 1


@pytest.mark.uses_semgrep
@needs_semgrep
def test_a_whole_review_reports_a_semgrep_finding_with_a_plain_card(tmp_path):
    from repos import git
    from vibekill.pipeline import run_review
    from vibekill.report import render_markdown

    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("x\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    (repo / "auth.py").write_text(LOGGER)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "login")
    settings = Settings.load(llm={"provider": "none"}, tools={"ruff": False, "bandit": False, "heuristics": False})
    run = run_review(settings, repo_path=repo, base="HEAD~1", write=False, pr_title="Add login")
    row = next(a for a in run.result.analyzer_results if a["name"] == "semgrep")
    assert row["ran"] and row["files_scanned"] == 1
    report = render_markdown(run.result)
    assert "Secret written to the log" in report and "semgrep (security rules)" in report
    assert "requires login" not in report
