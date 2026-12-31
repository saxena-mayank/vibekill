"""Score the scope check against labelled cases.

    python eval/run.py                      # the synthetic corpus in eval/cases
    python eval/run.py --cases eval/real    # your own real PRs, see eval/README.md
    python eval/run.py -v                   # also list every wrong label

Runs with no model (--provider none), so the numbers are for the deterministic part only.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))

from vibekill.pipeline import run_review  # noqa: E402
from vibekill.settings import Settings  # noqa: E402

FLAGGED = ("UNTRACED", "INCIDENTAL")
# Signals that are judged on their own. Formatting, rename and move signals repeat the
# INCIDENTAL label, so counting them again would double count.
SCORED_SIGNALS = ("isolated_file", "single_implementation", "duplicate_function", "size_vs_intent")


@dataclass
class Case:
    name: str
    path: Path
    synthetic: bool
    title: str
    body: str
    expected: dict[str, str]
    expected_signals: set[str]
    raw: dict


@dataclass
class Outcome:
    case: Case
    groups: dict[str, str] = field(default_factory=dict)
    signals: set[str] = field(default_factory=set)


# --------------------------------------------------------------------------- #
# Loading and running
# --------------------------------------------------------------------------- #
def load_cases(directory: Path) -> list[Case]:
    cases = []
    for path in sorted(directory.glob("*.toml")):
        raw = tomllib.loads(path.read_text("utf-8"))
        info = raw["case"]
        cases.append(Case(
            name=path.stem,
            path=path,
            synthetic=bool(info.get("synthetic", False)),
            title=info.get("title", ""),
            body=info.get("body", ""),
            expected=dict(raw.get("expected", {})),
            expected_signals=set(raw.get("expected_signals", [])),
            raw=raw,
        ))
    return cases


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=eval", "-c", "user.email=eval@example.com", *args],
                   cwd=repo, check=True, capture_output=True)


def _build_repo(case: Case, root: Path) -> Path:
    repo = root / case.name
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    for name, text in case.raw.get("base", {}).items():
        _write(repo, name, text)
    if "README.md" not in case.raw.get("base", {}):
        _write(repo, "README.md", "base\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    for name in case.raw.get("deleted", []):
        (repo / name).unlink()
    for name, text in case.raw.get("head", {}).items():
        _write(repo, name, text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "head")
    return repo


def _write(repo: Path, name: str, text: str) -> None:
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, "utf-8")


def run_case(case: Case, workdir: Path) -> Outcome:
    source = case.raw.get("source")
    if source:
        repo, base, head = Path(source["repo"]).expanduser(), source["base"], source.get("head", "HEAD")
    else:
        repo, base, head = _build_repo(case, workdir), "HEAD~1", "HEAD"
    settings = Settings.load(llm={"provider": "none"}, tools={"enabled": False})
    run = run_review(settings, repo_path=repo, base=base, head=head, write=False,
                     pr_title=case.title, pr_body=case.body)
    comp = run.result.context.comprehension
    signals = set()
    for s in comp.signals:
        if s.code in SCORED_SIGNALS:
            signals.add(f"{s.code}:{s.path}" if s.path else s.code)
    return Outcome(case=case, groups={g.path: g.group for g in comp.files}, signals=signals)


# --------------------------------------------------------------------------- #
# Scoring
# --------------------------------------------------------------------------- #
def ratio(num: int, den: int) -> float | None:
    return num / den if den else None


def score(outcomes: list[Outcome]) -> dict:
    """Micro-averaged over all files in all cases."""
    tally = {name: {"tp": 0, "fp": 0, "fn": 0} for name in ("flag", *FLAGGED, "signal")}
    right = total = 0
    wrong: list[str] = []
    for o in outcomes:
        for path, want in o.case.expected.items():
            got = o.groups.get(path, "(missing)")
            total += 1
            right += got == want
            if got != want:
                wrong.append(f"{o.case.name}: {path} expected {want}, got {got}")
            _count(tally["flag"], got in FLAGGED, want in FLAGGED)
            for g in FLAGGED:
                _count(tally[g], got == g, want == g)
        for path in set(o.groups) - set(o.case.expected):
            wrong.append(f"{o.case.name}: {path} is in the change but has no expected label")
        for sig in o.signals | o.case.expected_signals:
            _count(tally["signal"], sig in o.signals, sig in o.case.expected_signals)
            if (sig in o.signals) != (sig in o.case.expected_signals):
                got = "reported but not expected" if sig in o.signals else "expected but not reported"
                wrong.append(f"{o.case.name}: signal {sig} {got}")
    result = {"cases": len(outcomes), "files": total, "group_accuracy": ratio(right, total), "wrong": wrong}
    for name, t in tally.items():
        result[name] = {**t, "precision": ratio(t["tp"], t["tp"] + t["fp"]), "recall": ratio(t["tp"], t["tp"] + t["fn"])}
    return result


def _count(t: dict, predicted: bool, expected: bool) -> None:
    t["tp"] += predicted and expected
    t["fp"] += predicted and not expected
    t["fn"] += expected and not predicted


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.0f}%"


def report(result: dict, outcomes: list[Outcome], verbose: bool) -> str:
    kind = "synthetic" if all(o.case.synthetic for o in outcomes) else "includes real PRs"
    lines = [f"{result['cases']} cases, {result['files']} labelled files ({kind}), --provider none", ""]
    lines.append(f"{'':<26}{'precision':>10}{'recall':>9}{'TP':>5}{'FP':>5}{'FN':>5}")
    for name, label in (("flag", "UNTRACED or INCIDENTAL"), ("UNTRACED", "UNTRACED"), ("INCIDENTAL", "INCIDENTAL"),
                        ("signal", "structural signals")):
        r = result[name]
        lines.append(f"{label:<26}{_pct(r['precision']):>10}{_pct(r['recall']):>9}{r['tp']:>5}{r['fp']:>5}{r['fn']:>5}")
    lines += ["", f"group accuracy (exact match): {_pct(result['group_accuracy'])}"]
    if verbose or result["wrong"]:
        lines += ["", "wrong or unlabelled files:"] + [f"  {w}" for w in result["wrong"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", type=Path, default=ROOT / "cases", help="directory of case .toml files")
    parser.add_argument("--json", action="store_true", help="print the scores as JSON")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    cases = load_cases(args.cases)
    if not cases:
        print(f"no cases found in {args.cases}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        outcomes = [run_case(c, Path(tmp)) for c in cases]
    result = score(outcomes)
    print(json.dumps(result, indent=2) if args.json else report(result, outcomes, args.verbose))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
