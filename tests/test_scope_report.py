"""The "What changed and why" HTML section and the single PR-comment body."""
from __future__ import annotations

import json
import re

from typer.testing import CliRunner

from repos import over_reach_result
from vibekill.cli import app
from vibekill.report import write_reports
from vibekill.report.renderer import render_html
from vibekill.report.scope_report import MARKER, render_pr_comment


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #
def test_html_has_the_section_with_groups_and_plain_text(tmp_path):
    page = render_html(over_reach_result(tmp_path))
    assert "What changed and why" in page
    for title in ("Core: needed for the stated change", "Untraced: no visible link to the intent"):
        assert title in page
    assert "Probably needed for the stated change" in page
    assert "No link to the stated intent was found" in page
    assert "Why does this PR touch" in page


def test_html_states_the_model_mode(tmp_path):
    assert "Model: none, no data left this machine" in render_html(over_reach_result(tmp_path))


def test_every_changed_block_has_an_info_button_with_four_parts(tmp_path):
    page = render_html(over_reach_result(tmp_path))
    assert page.count('<summary class="info-btn">Info</summary>') >= 5
    for part in ("What changed", "Why it may be here", "Question for the author", "Technical detail"):
        assert part in page


def test_html_needs_no_javascript_and_no_network(tmp_path):
    page = render_html(over_reach_result(tmp_path))
    assert "<script" not in page.lower()
    assert not re.search(r'(src|href)\s*=\s*"https?:', page)
    assert "url(" not in page and "@import" not in page


def test_html_escapes_untrusted_text(tmp_path):
    result = over_reach_result(tmp_path, title="<script>alert(1)</script> users endpoint")
    result.context.comprehension.files[0].model_note = "<img src=x onerror=alert(1)>"
    page = render_html(result)
    assert "<script>alert(1)" not in page
    assert "<img src=x" not in page
    assert "&lt;img src=x" in page


def test_untraced_files_are_open_by_default_and_supporting_is_closed(tmp_path):
    page = render_html(over_reach_result(tmp_path))
    assert re.search(r'<details class="group untraced" open>', page)
    assert re.search(r'<details class="group supporting">', page)


def test_html_without_scope_has_no_section_and_keeps_findings(tmp_path):
    page = render_html(over_reach_result(tmp_path, enabled=False))
    assert "What changed and why" not in page
    assert "1. Automatic checks" in page and "3. Overall verdict" in page


def test_no_intent_html_explains_how_to_add_one(tmp_path):
    page = render_html(over_reach_result(tmp_path, title="wip", body=""))
    assert "No intent was supplied" in page
    assert "Not compared: no intent given" in page


# --------------------------------------------------------------------------- #
# PR comment
# --------------------------------------------------------------------------- #
def test_comment_layout(tmp_path):
    text = render_pr_comment(over_reach_result(tmp_path))
    lines = text.splitlines()
    assert lines[0] == "### vibekill: what changed and why"
    assert "Model: none, no data left this machine" in text
    assert "| Group | Files | What it means |" in text
    assert "| UNTRACED (1) | `utils/date.py` |" in text
    assert "#### Questions for the author" in text
    assert "- Why does this PR touch `utils/date.py`?" in text
    assert text.rstrip().endswith(MARKER)
    assert MARKER == "<!-- vibekill:comprehension -->"


def test_comment_says_it_is_advisory_and_lists_limits(tmp_path):
    text = render_pr_comment(over_reach_result(tmp_path))
    assert "Advisory only" in text


def test_comment_is_stable_between_runs(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert render_pr_comment(over_reach_result(tmp_path / "a")) == render_pr_comment(over_reach_result(tmp_path / "b"))


def test_comment_is_one_comment_within_githubs_size_limit(tmp_path):
    result = over_reach_result(tmp_path)
    comp = result.context.comprehension
    template = comp.files[0]
    comp.files = [type(template)(path=f"pkg{i}/module_{i}.py", group="UNTRACED", reason="untraced.no_link")
                  for i in range(3000)]
    from vibekill.scope.questions import build_questions

    comp.questions = build_questions(comp.files, [], None)
    text = render_pr_comment(result)
    assert len(text) < 60_000
    assert "more" in text and text.rstrip().endswith(MARKER)


def test_comment_neutralises_markdown_in_paths(tmp_path):
    result = over_reach_result(tmp_path)
    result.context.comprehension.files[0].path = "a|b`@someone.py"
    text = render_pr_comment(result)
    assert "a\\|b'@someone.py" in text


def test_paths_with_brackets_are_left_readable_inside_code_spans(tmp_path):
    from vibekill.scope.questions import build_questions

    result = over_reach_result(tmp_path)
    comp = result.context.comprehension
    comp.files[0].path = "pages/[id].tsx"
    comp.files[0].group = "UNTRACED"
    comp.questions = build_questions(comp.files, [], None)
    text = render_pr_comment(result)
    assert "`pages/[id].tsx`" in text and "\\[" not in text.split("Questions")[1].split("`pages")[1][:20]


def test_text_outside_code_spans_cannot_ping_or_link(tmp_path):
    result = over_reach_result(tmp_path)
    result.context.comprehension.notes = ["thanks @octocat see [x](http://evil.example)"]
    text = render_pr_comment(result)
    assert "@octocat" not in text and "[x](" not in text


def test_comment_when_scope_is_off(tmp_path):
    text = render_pr_comment(over_reach_result(tmp_path, enabled=False))
    assert "turned off" in text and text.rstrip().endswith(MARKER)


def test_comment_without_questions_says_so(tmp_path):
    result = over_reach_result(tmp_path)
    result.context.comprehension.questions = []
    assert "No questions." in render_pr_comment(result)


# --------------------------------------------------------------------------- #
# Wiring
# --------------------------------------------------------------------------- #
def test_write_reports_writes_the_comment_file(tmp_path):
    paths = write_reports(over_reach_result(tmp_path), tmp_path / "out", ["pr-comment", "json"])
    assert paths["pr-comment"].name == "review.comment.md"
    assert json.loads(paths["json"].read_text())["schema"] == "vibekill/review/v1"


def test_cli_accepts_the_pr_comment_format(tmp_path):
    from repos import over_reach_repo

    repo = over_reach_repo(tmp_path)
    out = tmp_path / "out"
    result = CliRunner().invoke(app, ["review", "--repo", str(repo), "--base", "HEAD~1", "--provider", "none",
                                      "-q", "-f", "pr-comment,html", "-o", str(out), "--pr-title", "Add users endpoint"])
    assert result.exit_code in (0, 1), result.output
    assert (out / "review.comment.md").read_text().startswith("### vibekill: what changed and why")
    assert "What changed and why" in (out / "review.html").read_text()


def test_scope_only_page_has_the_section_and_nothing_else(tmp_path):
    page = render_html(over_reach_result(tmp_path), scope_only=True)
    assert "What changed and why" in page and "Why does this PR touch" in page
    assert "Model: none, no data left this machine" in page
    for heading in ("Review summary", "Where to look first", "Findings</h2>", "Coverage</h2>", "How this review ran"):
        assert heading not in page
    assert "<script" not in page.lower()


def test_full_report_lists_the_model_disclosure_in_how_it_ran(tmp_path):
    page = render_html(over_reach_result(tmp_path))
    method = page.split("How this review ran", 1)[1]
    assert "Model: none, no data left this machine" in method
