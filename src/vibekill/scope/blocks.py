"""Split one file's diff into blocks that the report can explain one at a time.

For Python a block is a top-level function, class, run of imports or run of other
statements. For other languages, or if the file can't be parsed, a block is one diff
hunk. Deleted lines are shown with the nearest code above them, so a removed function
can appear under the function before it.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from ..models import FileDiff, FileGroup, Intent
from .grouping import DEFINITION, KIND_LABEL
from .intent import tokens

MAX_ROWS = 60  # rows shown per block; the rest is counted, not shown


@dataclass
class Row:
    kind: str  # add, del, ctx or gap
    num: int | None
    text: str
    tag: str = ""  # small note for lines with an obvious meaning: import, comment, blank line


@dataclass
class Block:
    label: str
    what: str
    why: str
    technical: str
    rows: list[Row] = field(default_factory=list)
    added: int = 0
    removed: int = 0
    hidden: int = 0


@dataclass
class _Unit:
    label: str
    start: int
    end: int
    name: str = ""
    run: bool = False  # imports or module-level code, which absorb their neighbours


def build_blocks(group: FileGroup, f: FileDiff | None, intent: Intent) -> list[Block]:
    """Blocks for one changed file, in file order. Empty for binary or generated files."""
    if f is None or f.is_binary or not f.hunks:
        return []
    units = _python_units(f)
    parts = _split_by_unit(f, units) if units else _split_by_hunk(f)
    return [_finish(group, f, intent, *part) for part in parts if _changed(part[2])]


# --------------------------------------------------------------------------- #
# Splitting
# --------------------------------------------------------------------------- #
def _python_units(f: FileDiff) -> list[_Unit]:
    if f.language != "python" or not f.new_content:
        return []
    try:
        tree = ast.parse(f.new_content)
    except (SyntaxError, ValueError, RecursionError):
        return []
    units: list[_Unit] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            units.append(_Unit(f"{kind} `{node.name}`", start, node.end_lineno or node.lineno, node.name))
            continue
        label = "imports" if isinstance(node, ast.Import | ast.ImportFrom) else "module-level code"
        end = node.end_lineno or node.lineno
        if units and units[-1].run and units[-1].label == label:
            units[-1].end = end
        else:
            units.append(_Unit(label, node.lineno, end, run=True))
    return units


def _split_by_unit(f: FileDiff, units: list[_Unit]):
    rows: dict[int, list[tuple[int, Row]]] = {}
    for h, hunk in enumerate(f.hunks):
        owner = _owners(hunk.lines, units)
        for ln, i in zip(hunk.lines, owner, strict=True):
            if i is not None:
                rows.setdefault(i, []).append((h, _row(f, ln)))
    for i in sorted(rows):
        u = units[i]
        yield u.label, u.name, _with_gaps(rows[i]), (u.start, u.end)


def _owners(lines, units: list[_Unit]) -> list[int | None]:
    """Which unit each diff line belongs to. None means the line isn't shown."""
    owner: list[int | None] = []
    for ln in lines:
        if ln.new_lineno is None:
            owner.append(None)  # deleted: placed below
            continue
        inside = next((i for i, u in enumerate(units) if u.start <= ln.new_lineno <= u.end), None)
        if inside is None and ln.kind == "ctx":
            owner.append(-1)  # unchanged line between units: leave out
        elif inside is None:
            after = next((i for i, u in enumerate(units) if ln.new_lineno < u.start), len(units) - 1)
            owner.append(after)  # a new blank line or comment goes with the code below it
        else:
            owner.append(inside)
    for j, ln in enumerate(lines):
        if ln.kind == "del":
            before = [o for o in owner[:j] if o not in (None, -1)]
            after = [o for o in owner[j + 1 :] if o not in (None, -1)]
            owner[j] = before[-1] if before else (after[0] if after else 0)
    return [None if o == -1 else o for o in owner]


def _split_by_hunk(f: FileDiff):
    for h, hunk in enumerate(f.hunks):
        names = DEFINITION.findall(hunk.heading)
        if names:
            label, name = f"code in `{names[0]}`", names[0]
        elif hunk.new_count == 0:
            label, name = "removed lines", ""
        else:
            label, name = f"lines {hunk.new_start}-{hunk.new_end}", ""
        rows = [(h, _row(f, ln)) for ln in hunk.lines]
        yield label, name, _with_gaps(rows), (hunk.new_start, hunk.new_end)


def _with_gaps(rows: list[tuple[int, Row]]) -> list[Row]:
    out: list[Row] = []
    for i, (h, row) in enumerate(rows):
        if i and rows[i - 1][0] != h:
            out.append(Row("gap", None, "..."))
        out.append(row)
    return out


def _changed(rows: list[Row]) -> bool:
    return any(r.kind in ("add", "del") for r in rows)


# --------------------------------------------------------------------------- #
# Describing a block
# --------------------------------------------------------------------------- #
def _finish(group: FileGroup, f: FileDiff, intent: Intent, label: str, name: str, rows: list[Row], span) -> Block:
    added = sum(r.kind == "add" for r in rows)
    removed = sum(r.kind == "del" for r in rows)
    start, end = span
    what = _what(label, rows, added, removed, size=_lines(end - start + 1))
    shown = rows[:MAX_ROWS]
    return Block(
        label=label,
        what=what,
        why=_why(group, intent, name),
        technical=f"rule {group.reason}; lines {start}-{end}",
        rows=shown,
        added=added,
        removed=removed,
        hidden=len(rows) - len(shown),
    )


def _what(label: str, rows: list[Row], added: int, removed: int, size: str) -> str:
    if added == 0:
        return f"Removes {_lines(removed)}."
    brand_new = all(r.kind in ("add", "gap") for r in rows)  # no unchanged lines around it
    if removed == 0 and brand_new:
        if label == "imports":
            return "Adds imports."
        if label.startswith(("function", "class")):
            return f"Adds {label} ({size})."
        return f"Adds {_lines(added)}."
    return f"Changes {label} (+{added}, -{removed})."


def _lines(n: int) -> str:
    return f"{n} line" if n == 1 else f"{n} lines"


def _why(group: FileGroup, intent: Intent, name: str) -> str:
    """A link between this block's name and the intent if there is one, else the file's reason."""
    if name:
        wanted = {t: k for t, k in intent.terms.items() if k != "commits"}
        hits = sorted(tokens(name) & wanted.keys())
        if hits:
            return f'Named like the stated change: "{hits[0]}" is in {KIND_LABEL[wanted[hits[0]]]}.'
    return group.why


_PY_IMPORT = re.compile(r"^\s*(import\s|from\s+\S+\s+import\s)")
_JS_IMPORT = re.compile(r"^\s*import\b")


def _row(f: FileDiff, ln) -> Row:
    num = ln.old_lineno if ln.kind == "del" else ln.new_lineno
    tag = _tag(f.language, ln.content) if ln.kind in ("add", "del") else ""
    return Row(ln.kind, num, ln.content, tag)


def _tag(language: str, text: str) -> str:
    stripped = text.strip()
    if not stripped:
        return "blank line"
    if language == "python":
        if stripped.startswith("#"):
            return "comment"
        return "import" if _PY_IMPORT.match(text) else ""
    if language in ("javascript", "typescript"):
        if stripped.startswith(("//", "/*")):
            return "comment"
        return "import" if _JS_IMPORT.match(text) else ""
    return ""
