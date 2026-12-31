"""One neutral icon everywhere, and no skull."""
from __future__ import annotations

import base64
import re
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICON = ROOT / "src" / "vibekill" / "report" / "icon.svg"
SKULL = "\U0001f480"


def test_no_skull_anywhere_we_ship_or_show():
    files = [ROOT / "README.md", *ROOT.joinpath("docs").rglob("*"), *ROOT.joinpath("src", "vibekill").rglob("*")]
    hits = [str(p.relative_to(ROOT)) for p in files
            if p.is_file() and p.suffix in {".py", ".html", ".md", ".svg", ".toml"} and SKULL in p.read_text("utf-8")]
    assert hits == []


def test_the_icon_is_a_valid_svg_and_ships_in_the_wheel():
    assert ET.parse(ICON).getroot().tag.endswith("svg")
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["vibekill"]
    assert "report/*.svg" in data


def test_the_html_report_carries_the_icon_inline(tmp_path):
    from repos import over_reach_result
    from vibekill.report.renderer import render_html

    page = render_html(over_reach_result(tmp_path))
    match = re.search(r'<link rel="icon" href="data:image/svg\+xml;base64,([^"]+)">', page)
    assert match and base64.b64decode(match.group(1)) == ICON.read_bytes()
    assert "http://" not in page.replace("http://127.0.0.1", "")  # still needs no network


def test_the_ui_uses_the_same_icon():
    from vibekill import ui

    assert Path(ui.ICON) == ICON and ICON.is_file()


def test_the_icon_is_small_and_self_contained():
    """It is embedded in every report and shown as a favicon, so it must load nothing."""
    text = ICON.read_text()
    assert len(text) < 3000 and 'viewBox="0 0 64 64"' in text
    for forbidden in ("<script", "href", "url(", "<image", "<foreignObject", "onload", "@import", "http://", "https://"):
        assert forbidden not in text.replace('xmlns="http://www.w3.org/2000/svg"', ""), forbidden
