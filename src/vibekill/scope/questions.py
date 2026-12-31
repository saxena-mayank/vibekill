"""Turn groups and signals into questions for the PR author, and check the description.

Everything here is worded as a question. A signal is a fact about the diff, not proof
the author did something wrong.
"""
from __future__ import annotations

import re

from ..models import FileGroup, Question, Rationale, Signal

# The description check only makes sense for changes big enough to need explaining.
RATIONALE_MIN_FILES = 4

# Lower number is shown first.
_ORDER = {
    "untraced": 0,
    "isolated_file": 1,
    "single_implementation": 2,
    "duplicate_function": 3,
    "size_vs_intent": 4,
    "missing_rationale": 5,
    "formatting_only": 6,
    "pure_rename": 7,
    "moved_code": 8,
}

# Files whose purpose is clear from their type, so the description needn't cover them.
_SELF_EXPLAINING = {
    "incidental.generated_path",
    "supporting.config",
    "supporting.docs",
    "supporting.wiring",
}

_ISOLATED = "Nothing else in this change imports or uses it."


def build_questions(
    files: list[FileGroup], signals: list[Signal], rationale: Rationale | None = None
) -> list[Question]:
    """One list of questions, most important first."""
    by_path = {g.path: g for g in files}
    isolated = {s.path for s in signals if s.code == "isolated_file"}
    out: list[Question] = []

    for g in files:
        if g.group == "UNTRACED":
            text = f"Why does this PR touch `{g.path}`? No link to the stated intent was found"
            text += ", and nothing else in this change imports or uses it." if g.path in isolated else "."
            out.append(Question("untraced", text, g.path))
        elif g.group == "UNCLASSIFIED" and g.path in isolated:
            out.append(Question("isolated_file", f"Is `{g.path}` related to the rest of this change? {_ISOLATED}", g.path))

    for s in signals:
        q = _from_signal(s, by_path)
        if q:
            out.append(q)

    if rationale and rationale.status in ("missing", "partial"):
        areas = ", ".join(f"`{a}`" for a in rationale.uncovered)
        out.append(Question(
            "missing_rationale",
            f"The description doesn't say why these areas changed: {areas}. Can you add a line for each?",
        ))
    return sorted(out, key=lambda q: (_ORDER.get(q.code, 99), q.path or ""))


def _from_signal(s: Signal, by_path: dict[str, FileGroup]) -> Question | None:
    if s.code == "single_implementation":
        return Question(s.code, f"{s.message} Is the extra layer needed for this PR?", s.path)
    if s.code == "duplicate_function":
        return Question(s.code, f"{s.message} Can one of them be reused?", s.path)
    if s.code == "size_vs_intent":
        return Question(s.code, f"{s.message} Could it be split, or can you explain how the files fit together?")
    if s.code == "formatting_only":
        return Question(s.code, f"Is the formatting change in `{s.path}` meant to be part of this PR?", s.path)
    if s.code == "pure_rename" and s.path in by_path:
        return Question(s.code, f"Is the rename of `{by_path[s.path].old_path}` to `{s.path}` needed for this PR?", s.path)
    if s.code == "moved_code":
        return Question(s.code, f"Was the code in `{s.path}` moved on purpose as part of this PR?", s.path)
    return None


# --------------------------------------------------------------------------- #
# Does the description explain each area?
# --------------------------------------------------------------------------- #
def check_rationale(body: str | None, files: list[FileGroup]) -> Rationale:
    """Look for each changed area (top-level folder) in the PR description.

    An area counts as explained if the description mentions the folder or the name of
    any changed file in it. Config, docs and generated files are skipped because their
    purpose is obvious from the type. This checks that an area is mentioned, not that
    the explanation is any good.
    """
    if not body or not body.strip():
        return Rationale(note="No description was supplied, so there was nothing to check.")
    real = [g for g in files if g.reason not in _SELF_EXPLAINING]
    if len(real) < RATIONALE_MIN_FILES:
        return Rationale(note=f"Small change (fewer than {RATIONALE_MIN_FILES} files); not checked.")

    text = body.lower()
    areas: dict[str, list[FileGroup]] = {}
    for g in real:
        areas.setdefault(g.path.split("/", 1)[0] if "/" in g.path else "(root)", []).append(g)
    uncovered = sorted(a for a, members in areas.items() if not _mentioned(text, a, members))
    if not uncovered:
        return Rationale(status="ok")
    return Rationale(status="missing" if len(uncovered) == len(areas) else "partial", uncovered=uncovered)


def _mentioned(text: str, area: str, members: list[FileGroup]) -> bool:
    if area != "(root)" and re.search(rf"\b{re.escape(area.lower())}\b", text):
        return True
    return any(g.path.lower() in text or g.path.rsplit("/", 1)[-1].lower() in text for g in members)
