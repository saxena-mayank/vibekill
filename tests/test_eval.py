"""The evaluation harness runs, scores correctly, and its cases are labelled as synthetic."""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "eval"
sys.path.insert(0, str(ROOT))

import run as evalrun  # noqa: E402


def test_every_case_is_marked_synthetic_and_labels_all_its_files():
    for case in evalrun.load_cases(ROOT / "cases"):
        text = case.path.read_text()
        assert text.startswith("# SYNTHETIC case"), case.name
        assert case.synthetic and case.expected, case.name
        known = set(case.raw.get("head", {})) | set(case.raw.get("base", {}))
        assert set(case.expected) <= known | {"README.md"}, case.name


def test_there_are_at_least_ten_cases():
    assert len(evalrun.load_cases(ROOT / "cases")) >= 10


def test_scoring_math():
    case = evalrun.Case("c", Path("c.toml"), True, "", "", {"a": "UNTRACED", "b": "CORE", "c": "INCIDENTAL"}, set(), {})
    outcome = evalrun.Outcome(case, groups={"a": "UNTRACED", "b": "UNTRACED", "c": "CORE"})
    result = evalrun.score([outcome])
    assert (result["flag"]["tp"], result["flag"]["fp"], result["flag"]["fn"]) == (1, 1, 1)
    assert result["flag"]["precision"] == 0.5 and result["flag"]["recall"] == 0.5
    assert result["group_accuracy"] == 1 / 3
    assert evalrun.ratio(0, 0) is None


def test_synthetic_scores_stay_above_a_floor(tmp_path):
    cases = evalrun.load_cases(ROOT / "cases")
    result = evalrun.score([evalrun.run_case(c, tmp_path) for c in cases])
    assert result["flag"]["precision"] >= 0.85
    assert result["flag"]["recall"] >= 0.85


def test_real_example_parses():
    assert tomllib.loads((ROOT / "real.example.toml").read_text())["case"]["synthetic"] is False


def test_a_case_can_point_at_a_real_repository(tmp_path):
    from repos import over_reach_repo

    repo = over_reach_repo(tmp_path)
    case_file = tmp_path / "mine.toml"
    case_file.write_text(
        f'''[case]
synthetic = false
title = "Add GET /users endpoint"
body = "Adds the users endpoint."

[source]
repo = "{repo}"
base = "HEAD~1"

[expected]
"app/api/users.py" = "CORE"
"utils/date.py" = "UNTRACED"
"config/legacy.py" = "INCIDENTAL"
'''
    )
    (case,) = evalrun.load_cases(tmp_path)
    outcome = evalrun.run_case(case, tmp_path / "work")
    assert outcome.groups["utils/date.py"] == "UNTRACED"
    result = evalrun.score([outcome])
    assert result["flag"]["recall"] == 1.0
    # files the changes touched but the labels left out are reported, not ignored
    assert any("has no expected label" in w for w in result["wrong"])
    assert "includes real PRs" in evalrun.report(result, [outcome], verbose=False)
