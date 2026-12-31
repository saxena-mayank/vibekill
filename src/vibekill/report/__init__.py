"""Report rendering. One `ReviewResult` in, five formats out."""

from .renderer import (
    VERSION,
    render_html,
    render_json,
    render_markdown,
    render_sarif,
    write_reports,
)
from .scope_report import render_pr_comment

__all__ = [
    "VERSION",
    "render_html",
    "render_json",
    "render_markdown",
    "render_pr_comment",
    "render_sarif",
    "write_reports",
]
