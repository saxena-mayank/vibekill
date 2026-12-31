"""One-line explanations for each changed file, for readers who don't know the code.

The text comes from templates, so it works with no model. If a model is available it
can add one extra sentence per file, but only if it quotes a line the change really
added (same check as review findings). The model never changes a file's group.
"""
from __future__ import annotations

import logging
import re
from typing import Protocol

from ..aggregate import _find_line
from ..llm import LLMError, extract_json
from ..models import FileDiff, FileGroup, ReviewContext
from .grouping import DEFINITION, defined_names

logger = logging.getLogger("vibekill.scope")

GROUP_TEXT = {
    "CORE": "Needed for the stated change.",
    "SUPPORTING": "Tests, configuration and wiring that go with the core change.",
    "INCIDENTAL": "Formatting, renames, moved or generated files. They add no new behaviour.",
    "UNTRACED": "No visible link to the stated change. These are the files to ask the author about.",
    "UNCLASSIFIED": "Can't be compared, because no intent was given.",
}

# {e} is the first piece of evidence the grouping rule recorded.
WHY = {
    "core.path_named": "Needed for the stated change: {e}.",
    "core.symbol_named": "Needed for the stated change: {e}.",
    "core.term_match": "Probably needed for the stated change: {e}.",
    "supporting.test_of_core": "Tests the core change: {e}.",
    "supporting.test_linked_to_intent": "A test related to the stated change: {e}.",
    "supporting.config": "Config, packaging or CI file. These usually follow a code change, "
    "so it is grouped as supporting without being checked against the intent.",
    "supporting.docs": "Documentation. It usually follows a code change and was not checked "
    "against the intent.",
    "supporting.wiring": "Package file that re-exports or wires modules together.",
    "supporting.imports_core": "Connected to the core change: {e}.",
    "supporting.imported_by_core": "Connected to the core change: {e}.",
    "incidental.generated_path": "Generated or lock file. It changes as a side effect of other edits.",
    "incidental.pure_rename": "Only the name or location changed. {e}.",
    "incidental.formatting_only": "Layout only. The behaviour should be the same.",
    "incidental.moved_code": "Code was moved, not rewritten: {e}.",
    "untraced.no_link": "No link to the stated intent was found. This may be fine, "
    "but the author should explain it.",
    "unclassified.no_intent": "No intent was supplied, so this can't be compared. "
    "Pass --pr-title or --pr-body-file.",
}

MAX_MODEL_FILES = 20
BATCH_FILES = 5
BATCH_CHARS = 10_000
FILE_CHARS = 1_200
MAX_SENTENCE = 200


# --------------------------------------------------------------------------- #
# Templates
# --------------------------------------------------------------------------- #
def explain_files(files: list[FileGroup], context: ReviewContext) -> None:
    """Fill in `what` and `why` for every file."""
    for g in files:
        g.what = _what(g, context.file_by_path(g.path))
        evidence = g.evidence[0] if g.evidence else ""
        g.why = WHY.get(g.reason, "").format(e=evidence)


def _what(g: FileGroup, f: FileDiff | None) -> str:
    if f is None:
        return "A generated or lock file. Its contents were not reviewed."
    if g.reason == "incidental.pure_rename":
        return f"Renamed from {g.old_path}. The contents did not change."
    if f.is_binary:
        return "A binary file changed."
    if f.change_type == "deleted":
        return f"Deleted, {_lines(f.deletions)} removed."
    added = defined_names(f)
    if f.change_type == "added":
        text = f"New file, {_lines(f.additions)}."
    else:
        text = f"Edits {_lines(f.additions + f.deletions)} (+{f.additions}, -{f.deletions})."
    if added:
        text += f" Adds {_names(added)}."
    around = [n for n in _hunk_names(f) if n not in added]
    if around and f.change_type != "added":
        text += f" Changes code in {_names(around)}."
    return text


def _lines(n: int) -> str:
    return f"{n} line" if n == 1 else f"{n} lines"


def _hunk_names(f: FileDiff) -> list[str]:
    """Functions or classes the diff says each hunk sits in."""
    names: list[str] = []
    for hunk in f.hunks:
        names += DEFINITION.findall(hunk.heading)
    return names


def _names(names: list[str]) -> str:
    unique = list(dict.fromkeys(names))
    quoted = [f"`{n}`" for n in unique]
    if len(quoted) <= 4:
        return quoted[0] if len(quoted) == 1 else ", ".join(quoted[:-1]) + f" and {quoted[-1]}"
    return ", ".join(quoted[:3]) + f" and {len(quoted) - 3} more"


# --------------------------------------------------------------------------- #
# Optional model sentence
# --------------------------------------------------------------------------- #
class _Chat(Protocol):
    available: bool

    def chat(self, system: str, user: str, *, json_mode: bool = True) -> str: ...


SYSTEM_PROMPT = """You explain code changes in plain language for a reader who does not \
program. For each file below, write ONE sentence (under 25 words) saying what the change \
does. Do not judge quality, and do not guess why the author made it.
Also quote ONE line, copied exactly, from the added lines you based the sentence on.
Skip a file if you are unsure.
Reply with JSON only: {"files": [{"path": "...", "sentence": "...", "quote": "..."}]}"""


def add_model_notes(
    files: list[FileGroup], context: ReviewContext, client: _Chat
) -> tuple[int, int, str | None]:
    """Ask the model for one sentence per file. Returns (kept, dropped, error)."""
    if not client.available:
        return 0, 0, None
    targets = _model_targets(files, context)
    kept = dropped = 0
    for batch in _batches(targets):
        try:
            reply = client.chat(SYSTEM_PROMPT, _prompt(batch), json_mode=True)
        except LLMError as exc:
            return kept, dropped, f"Model explanations were unavailable: {exc}"
        try:
            items = extract_json(reply)["files"]
            assert isinstance(items, list)
        except (ValueError, TypeError, KeyError, AssertionError):
            return kept, dropped, "Model explanations were skipped: the reply was unreadable."
        by_path = {g.path: (g, f) for g, f in batch}
        for item in items:
            if _accept(item, by_path):
                kept += 1
            else:
                dropped += 1
    return kept, dropped, None


def _model_targets(files: list[FileGroup], context: ReviewContext) -> list[tuple[FileGroup, FileDiff]]:
    out = []
    for g in files:
        f = context.file_by_path(g.path)
        if f and g.group != "INCIDENTAL" and not f.is_binary and f.added_source().strip():
            out.append((g, f))
    return out[:MAX_MODEL_FILES]


def _batches(targets):
    batch, size = [], 0
    for g, f in targets:
        chunk = len(f.added_source()[:FILE_CHARS])
        if batch and (len(batch) >= BATCH_FILES or size + chunk > BATCH_CHARS):
            yield batch
            batch, size = [], 0
        batch.append((g, f))
        size += chunk
    if batch:
        yield batch


def _prompt(batch) -> str:
    parts = [f"### {g.path}\n{f.added_source()[:FILE_CHARS]}" for g, f in batch]
    return "\n\n".join(parts)


def _accept(item, by_path: dict) -> bool:
    """Keep the sentence only if the file is known and the quote is a real added line."""
    if not isinstance(item, dict) or item.get("path") not in by_path:
        return False
    sentence, quote = item.get("sentence"), item.get("quote")
    if not isinstance(sentence, str) or not isinstance(quote, str):
        return False
    sentence = sentence.strip()
    if not sentence or len(sentence) > MAX_SENTENCE or re.search(r"[\r\n]", sentence):
        return False
    g, f = by_path[item["path"]]
    if _find_line(f, quote) is None:
        logger.debug("dropping model note for %s: quote not found in the change", g.path)
        return False
    g.model_note = sentence
    return True
