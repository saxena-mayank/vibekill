"""The quick start is linked from the top of the README and its commands exist."""
from __future__ import annotations

import re
from pathlib import Path

from typer.testing import CliRunner

from vibekill.cli import app


def _plain(text):
    """Help text without colour codes, which CI turns on."""
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text()
GUIDE = (ROOT / "docs" / "QUICKSTART.md").read_text()


def test_the_quick_start_is_linked_near_the_top_of_the_readme():
    top = "\n".join(README.splitlines()[:25])
    assert "(docs/QUICKSTART.md)" in top


def test_nothing_tells_people_to_install_from_pypi_yet():
    # vibekill is not published; these commands fail for everyone until it is.
    for text in (README, GUIDE):
        commands = [line for line in text.splitlines() if not line.lstrip().startswith(("#", "|")) and "won't work" not in line]
        assert not [c for c in commands if re.search(r"\bpipx? install vibekill\b", c)]


def test_every_flag_in_the_guide_exists():
    help_text = {
        "review": _plain(CliRunner().invoke(app, ["review", "--help"], terminal_width=200).output),
        "ui": _plain(CliRunner().invoke(app, ["ui", "--help"], terminal_width=200).output),
    }
    for command, flags in (("review", re.findall(r"vibekill review ([^\n`]+)", GUIDE)),
                           ("ui", re.findall(r"vibekill ui ([^\n`]+)", GUIDE))):
        for line in flags:
            for flag in re.findall(r"--[a-z][a-z-]+", line):
                assert flag in help_text[command], (command, flag)
