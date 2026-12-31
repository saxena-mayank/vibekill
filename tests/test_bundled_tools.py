"""ruff and bandit ship with vibekill and are found even when they are not on PATH."""
from __future__ import annotations

import stat
import sys
from pathlib import Path

from conftest import make_context
from vibekill.analysis import tools
from vibekill.settings import Settings

ROOT = Path(__file__).resolve().parent.parent


def test_a_tool_next_to_this_python_is_preferred_over_path(tmp_path, monkeypatch):
    bin_dir = tmp_path / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    fake = bin_dir / "ruff"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.setenv("PATH", "")
    assert tools.find_tool("ruff") == str(fake)
    assert tools.find_tool("not-a-real-tool") is None


def _project(tmp_path: Path):
    (tmp_path / "app.py").write_text("import os\nimport pickle\n\n\ndef load(blob):\n    return pickle.loads(blob)\n")
    context = make_context("app.py", (tmp_path / "app.py").read_text().splitlines())
    context.meta.root = str(tmp_path)
    return context


def test_ruff_and_bandit_run_with_an_empty_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "")
    findings, outcomes = tools.run_tools(_project(tmp_path), Settings(llm={"provider": "none"}))
    by_name = {o.name: o for o in outcomes}
    assert by_name["ruff"].ran and by_name["bandit"].ran, {n: o.skipped_reason or o.error for n, o in by_name.items()}
    rules = {f.rule_id for f in findings}
    assert "ruff.F401" in rules and any(r.startswith("bandit.B") for r in rules)


def _bandit(tmp_path: Path, path: str, text: str):
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    context = make_context(path, text.splitlines())
    context.meta.root = str(tmp_path)
    return tools.run_bandit(context, Settings(llm={"provider": "none"})).findings


TEST_CODE = 'def test_login():\n    token = make(password="hunter2-secret")\n    assert token\n'


def test_assert_in_a_test_file_is_not_reported(tmp_path):
    findings = _bandit(tmp_path, "tests/test_login.py", TEST_CODE)
    assert not [f for f in findings if f.rule_id == "bandit.B101"]


def test_assert_in_application_code_is_still_reported(tmp_path):
    findings = _bandit(tmp_path, "app/login.py", "def check(token):\n    assert token\n    return token\n")
    assert [f for f in findings if f.rule_id == "bandit.B101"]


def test_a_test_password_is_info_but_an_app_password_is_not(tmp_path):
    from vibekill.models import Severity

    in_test = [f for f in _bandit(tmp_path, "tests/test_login.py", TEST_CODE) if f.rule_id == "bandit.B106"]
    in_app = [f for f in _bandit(tmp_path / "x", "app/login.py", 'client = make(password="hunter2-secret")\n')
              if f.rule_id == "bandit.B106"]
    assert in_test and all(f.severity is Severity.INFO for f in in_test)
    assert in_app and all(f.severity is not Severity.INFO for f in in_app)
