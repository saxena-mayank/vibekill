"""The "What changed and why" view, shared by the HTML report and the PR comment."""
from __future__ import annotations

import re

from ..models import GROUP_ORDER, ReviewResult
from ..scope.blocks import build_blocks

MARKER = "<!-- vibekill:comprehension -->"
HEADING = "### vibekill: what changed and why"

GROUP_TITLES = {
    "CORE": "Core: needed for the stated change",
    "SUPPORTING": "Supporting: tests, config and wiring",
    "INCIDENTAL": "Incidental: formatting, renames and moves",
    "UNTRACED": "Untraced: no visible link to the intent",
    "UNCLASSIFIED": "Not compared: no intent given",
}
OPEN_BY_DEFAULT = {"CORE", "UNTRACED", "UNCLASSIFIED"}

MAX_COMMENT_CHARS = 60_000  # GitHub allows 65,536 per comment
MAX_FILES_PER_ROW = 8
MAX_QUESTIONS = 15


def scope_view(result: ReviewResult) -> dict | None:
    """Everything the HTML section needs, or None when the scope check didn't run."""
    comp = result.context.comprehension
    if comp is None:
        return None
    by_path: dict[str, dict[str, list[str]]] = {}
    for s in comp.signals:
        if s.path:
            by_path.setdefault(s.path, {"signals": [], "questions": []})["signals"].append(s.message)
    for q in comp.questions:
        if q.path:
            by_path.setdefault(q.path, {"signals": [], "questions": []})["questions"].append(q.text)

    groups = []
    for name in GROUP_ORDER:
        members = [g for g in comp.files if g.group == name]
        if not members:
            continue
        files = []
        for g in members:
            extra = by_path.get(g.path, {"signals": [], "questions": []})
            files.append({
                "path": g.path, "what": g.what, "why": g.why, "model_note": g.model_note,
                "added": g.additions, "removed": g.deletions,
                "signals": extra["signals"], "questions": extra["questions"],
                "blocks": build_blocks(g, result.context.file_by_path(g.path), comp.intent),
            })
        groups.append({
            "name": name, "css": name.lower(), "title": GROUP_TITLES[name],
            "text": comp.group_text.get(name, ""), "open": name in OPEN_BY_DEFAULT,
            "count": len(members), "files": files,
        })
    return {

        "intent_line": _intent_line(comp),
        "files": len(comp.files),
        "added": sum(g.additions for g in comp.files),
        "removed": sum(g.deletions for g in comp.files),
        "counts": comp.counts(),
        "groups": groups,
        "questions": [q.text for q in comp.questions],
        "overall": [s.message for s in comp.signals if not s.path],
        "notes": list(comp.notes),
    }


def _intent_line(comp) -> str:
    if comp.intent.status == "none":
        return "No intent was supplied. Pass --pr-title, --pr-body-file or --intent-file to compare."
    if comp.intent.status == "weak":
        return "Only commit subjects were available, which is too weak to compare against."
    labels = [s.label for s in comp.intent.sources if s.kind != "commits"]
    return "Compared against: " + ", ".join(labels) + "."


# --------------------------------------------------------------------------- #
# PR comment
# --------------------------------------------------------------------------- #
def render_pr_comment(result: ReviewResult) -> str:
    """One Markdown body for a PR comment. The marker lets a later run find and update it."""
    comp = result.context.comprehension
    if comp is None:
        return f"{HEADING}\n\n{_model_line(result)}\n\nThe scope check was turned off for this run.\n\n{MARKER}\n"
    added = sum(g.additions for g in comp.files)
    removed = sum(g.deletions for g in comp.files)
    out = [
        HEADING, "",
        _model_line(result), "",
        f"{_safe(_intent_line(comp))} {len(comp.files)} files, +{added}/-{removed}.", "",
        "| Group | Files | What it means |", "|---|---|---|",
    ]
    for name in GROUP_ORDER:
        members = [g.path for g in comp.files if g.group == name]
        if members:
            out.append(f"| {name} ({len(members)}) | {_file_list(members)} | {_safe(comp.group_text.get(name, ''))} |")
    out += ["", "#### Questions for the author", ""]
    if comp.questions:
        out += [f"- {_safe(q.text)}" for q in comp.questions[:MAX_QUESTIONS]]
        if len(comp.questions) > MAX_QUESTIONS:
            out.append(f"- ... and {len(comp.questions) - MAX_QUESTIONS} more (see the full report)")
    else:
        out.append("No questions.")
    if comp.notes:
        out += ["", "#### Limits of this check", ""] + [f"- {_safe(n)}" for n in comp.notes]
    out += ["", "<sub>Advisory only. These are questions, not a verdict on the change.</sub>", "", MARKER, ""]
    return "\n".join(out)[:MAX_COMMENT_CHARS]


def _model_line(result: ReviewResult) -> str:
    return _safe(result.policy.get("model", {}).get("line", "Model: none, no data left this machine"))


def _file_list(paths: list[str]) -> str:
    shown = ", ".join(f"`{_cell(p)}`" for p in paths[:MAX_FILES_PER_ROW])
    extra = len(paths) - MAX_FILES_PER_ROW
    return shown + (f" and {extra} more" if extra > 0 else "")


def _cell(path: str) -> str:
    """A path safe to put in a table cell inside a code span."""
    return path.replace("|", "\\|").replace("`", "'")


def _safe(text: str) -> str:
    """Stop author-controlled text from pinging people or making links.

    Text inside `code spans` is left alone: GitHub doesn't link or notify there.
    """
    parts = re.split(r"(`[^`]*`)", text)
    return "".join(p if i % 2 else _neutralise(p) for i, p in enumerate(parts))


def _neutralise(text: str) -> str:
    return text.replace("@", "@\u200b").replace("[", "\\[").replace("]", "\\]")
