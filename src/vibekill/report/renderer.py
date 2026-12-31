"""Report rendering: Markdown, HTML, JSON and SARIF.

All four read the same `ReviewResult`, so the terminal output and the HTML file
can never disagree about what was found.

Design notes:

* **HTML is self-contained.** Styles are inline and there are no external assets,
  because the report frequently has to open on a machine with no network, from a
  share drive or an email attachment.
* **Dropped and skipped counts are always shown.** A review that quietly discarded
  six findings looks identical to one that found nothing, and those are very
  different situations.
* **SARIF** exists so GitHub-connected deployments can upload results to code
  scanning and get inline annotations without vibekill posting comments itself.
"""

from __future__ import annotations

import base64
import html
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .._version import __version__ as VERSION
from ..models import ReviewResult, Severity, Verdict
from .guidance import CHECKS_INTRO, review_view, status_text
from .scope_report import render_pr_comment, scope_view

VERDICT_LABELS = {
    Verdict.REQUEST_CHANGES: "Changes requested",
    Verdict.COMMENT: "Comments to address",
    Verdict.APPROVE: "No blocking issues",
}

# Inline, so the report shows its icon with no network.
_ICON = base64.b64encode((Path(__file__).parent / "icon.svg").read_bytes()).decode("ascii")


def _model_line(result: ReviewResult) -> str:
    """Which model ran and whether the diff left the machine. Every report shows it."""
    return result.policy.get("model", {}).get("line", "Model: none, no data left this machine")


def _mode_label(result: ReviewResult) -> str:
    if result.context.mode == "github":
        return "GitHub-connected mode"
    if result.airgapped:
        return "Air-gapped local mode"
    return "Guarded local mode (external host allowed)"


# --------------------------------------------------------------------------- #
# Markdown
# --------------------------------------------------------------------------- #


def render_markdown(result: ReviewResult) -> str:
    """Terminal- and CI-friendly report: automatic checks, then the AI review, then the verdict."""
    meta = result.context.meta
    steps = review_view(result)
    title = _one_line(meta.title or f"{meta.base_ref} → {meta.head_ref}")
    scope = f"`{meta.root}` · `{meta.base_ref}` → `{meta.head_ref}`"
    if meta.pr_number:
        scope += f" · PR #{meta.pr_number}"
    out = [
        f"# Review: {title}", "", scope, "",
        f"{_mode_label(result)} · {len(result.context.files)} file(s), "
        f"+{result.context.additions}/-{result.context.deletions} · {result.duration_s:.1f}s", "",
        _model_line(result), "",
    ]
    for warning in result.warnings:
        out += [f"> **Note:** {warning}", ""]

    checks = steps["checks"]
    out += ["## 1. Automatic checks", "", CHECKS_INTRO, "",
            "| Check | Looks for | Result |", "|---|---|---|"]
    out += [f"| {t['label']} | {_cell(t['looks_for'])} | {_cell(status_text(t))} |" for t in checks["tools"]]
    out += ["", f"**Automatic checks: {checks['verdict_label']}** · {checks['summary']}", ""]
    out += _markdown_cards(checks["cards"])

    ai = steps["ai"]
    out += ["## 2. AI review", "", f"{ai['model_line']}.", ""]
    if ai["ran"]:
        out += ["| Reviewer | Result |", "|---|---|"]
        out += [f"| {a['label']} | {_cell(status_text(a))} |" for a in ai["agents"]]
        out += ["", f"**AI review: {ai['verdict_label']}** · {ai['summary']}", ""]
        out += _markdown_cards(ai["cards"])
    else:
        out += [ai["not_run_reason"], ""]

    overall = steps["overall"]
    counts = result.counts()
    out += [
        "## 3. Overall verdict", "",
        f"**{overall['verdict_label']}** · changes are requested at: {result.policy.get('fail_on', 'blocker')}", "",
        overall["reason"], "",
    ]
    out += [f"> {c}" for c in overall["caveats"]] + ([""] if overall["caveats"] else [])
    out += [
        f"<sub>{counts['blocker']} blocker, {counts['major']} major, {counts['minor']} minor, "
        f"{counts['info']} info · {result.dropped_unverified} AI finding(s) dropped because their quote "
        f"didn't match · {result.deduped} duplicate(s) merged · vibekill {VERSION} · advisory only</sub>",
    ]
    return "\n".join(out)


def _markdown_cards(cards) -> list[str]:
    out: list[str] = []
    for c in cards:
        out.append(f"### {c.action_label}: {_one_line(c.title)}")
        out.append("")
        if c.path:
            out += [f"`{c.path}{':' + str(c.line) if c.line else ''}`", ""]
        out += [f"**What it means:** {c.what}", ""]
        if c.evidence:
            out += [*_markdown_code_block(c.evidence), ""]
        if c.suggestion:
            out += [f"**Suggested fix:** {c.suggestion}", ""]
        out += [f"**Fine to let go if** {c.let_go_if}", ""]
        note = f"Found by {c.found_by}." + (f" {c.trust}" if c.trust else "") + (f" Detail: {c.detail}" if c.detail else "")
        out += [f"<sub>{html.escape(_one_line(note))}</sub>", ""]
    return out


def _cell(text: str) -> str:
    return _one_line(text).replace("|", "\\|")[:200]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _markdown_code_block(text: str) -> list[str]:
    """Choose a fence longer than any backtick run in untrusted model output."""
    fence = "```"
    while fence in text:
        fence += "`"
    return [fence, text, fence]


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #


def render_html(result: ReviewResult, *, scope_only: bool = False) -> str:
    """The self-contained HTML report. `scope_only` keeps just "What changed and why"."""
    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(
        loader=FileSystemLoader(str(Path(__file__).parent)),
        autoescape=select_autoescape(["html"]),
    )
    template = env.get_template("template.html")

    payload = result.to_dict()
    meta = result.context.meta
    return template.render(
        title=meta.title or f"{meta.base_ref} → {meta.head_ref}",
        repo=payload["repo"],
        stats=payload["stats"],
        verdict=result.verdict.value,
        verdict_label=VERDICT_LABELS[result.verdict],
        mode_label=_mode_label(result),
        airgapped=result.airgapped,
        guard_enabled=result.policy.get("network_guard_enabled", result.airgapped),
        require_evidence=result.policy.get("require_evidence", True),
        fail_on=result.policy.get("fail_on", "blocker"),
        tools_used=result.tools_used,
        duration=f"{result.duration_s:.1f}",
        generated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        warnings=result.warnings,
        version=VERSION,
        scope=scope_view(result),
        scope_only=scope_only,
        steps=review_view(result),
        icon=_ICON,
        checks_intro=CHECKS_INTRO,
        model_line=_model_line(result),
    )


# --------------------------------------------------------------------------- #
# JSON and SARIF
# --------------------------------------------------------------------------- #


def render_json(result: ReviewResult) -> str:
    return json.dumps(result.to_dict(), indent=2)


# SARIF wants a 4-level scale; ours maps cleanly onto three of them.
_SARIF_LEVEL = {
    Severity.BLOCKER: "error",
    Severity.MAJOR: "error",
    Severity.MINOR: "warning",
    Severity.INFO: "note",
}


def render_sarif(result: ReviewResult) -> str:
    """SARIF 2.1.0, for upload to GitHub code scanning.

    Lets a connected deployment get inline PR annotations through GitHub's own
    machinery instead of vibekill posting comments, which most orgs prefer.
    """
    rules: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []

    for finding in result.findings:
        rule_id = finding.rule_id or f"vibekill.{finding.agent}.{finding.category.value}"
        rules.setdefault(
            rule_id,
            {
                "id": rule_id,
                "name": rule_id.replace(".", "_"),
                "shortDescription": {"text": finding.title[:120]},
                "fullDescription": {"text": finding.body[:1000] or finding.title},
                "defaultConfiguration": {"level": _SARIF_LEVEL[finding.severity]},
                "properties": {"category": finding.category.value, "agent": finding.agent},
            },
        )
        entry: dict[str, Any] = {
            "ruleId": rule_id,
            "level": _SARIF_LEVEL[finding.severity],
            "message": {"text": f"{finding.title}\n\n{finding.body}".strip()},
            "partialFingerprints": {"vibekillFindingId/v1": finding.fingerprint()},
            "properties": {
                "severity": finding.severity.value,
                "confidence": round(finding.confidence, 3),
                "agent": finding.agent,
                "source": finding.source,
                "tags": finding.tags,
            },
        }
        if finding.path:
            region: dict[str, Any] = {}
            if finding.line:
                region["startLine"] = finding.line
                region["endLine"] = finding.end_line or finding.line
            entry["locations"] = [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": finding.path},
                        **({"region": region} if region else {}),
                    }
                }
            ]
        results.append(entry)

    document = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "vibekill",
                        "version": VERSION,
                        "rules": list(rules.values()),
                    }
                },
                "properties": {
                    "verdict": result.verdict.value,
                    "stats": result.to_dict()["stats"],
                    "policy": result.policy,
                    "warnings": result.warnings,
                },
                "results": results,
            }
        ],
    }
    return json.dumps(document, indent=2)


# --------------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------------- #

RENDERERS = {
    "markdown": (render_markdown, "review.md"),
    "md": (render_markdown, "review.md"),
    "html": (render_html, "review.html"),
    "json": (render_json, "review.json"),
    "sarif": (render_sarif, "review.sarif"),
    "pr-comment": (render_pr_comment, "review.comment.md"),
}


def write_reports(result: ReviewResult, output_dir: Path, formats: list[str]) -> dict[str, Path]:
    """Render the requested formats into `output_dir`. Returns format -> path."""
    unknown = [fmt for fmt in formats if fmt not in RENDERERS]
    if unknown:
        raise ValueError(f"unknown report format(s): {', '.join(unknown)}")

    output_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for fmt in dict.fromkeys(formats):  # de-duplicate, preserve order
        entry = RENDERERS.get(fmt)
        if entry is None:
            continue
        render, filename = entry
        path = output_dir / filename
        path.write_text(render(result), encoding="utf-8")
        written[fmt] = path
    return written
