"""The documentation and the example config match what the code accepts."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

from pydantic import BaseModel
from typer.testing import CliRunner

from vibekill.cli import app
from vibekill.settings import Settings


def _plain(text):
    """Help text without colour codes, which CI turns on."""
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


ROOT = Path(__file__).resolve().parent.parent
DOCS = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "SECURITY.md", *sorted((ROOT / "docs").glob("*.md")),
        ROOT / "eval" / "README.md"]


def _unknown_keys(model: type[BaseModel], data: dict, path: str = "") -> list[str]:
    unknown = []
    for key, value in data.items():
        field = model.model_fields.get(key)
        if field is None:
            unknown.append(f"{path}{key}")
        elif isinstance(value, dict) and isinstance(field.annotation, type) and issubclass(field.annotation, BaseModel):
            unknown += _unknown_keys(field.annotation, value, f"{path}{key}.")
    return unknown


def test_every_key_in_the_example_config_is_a_real_setting():
    data = tomllib.loads((ROOT / "vibekill.example.toml").read_text())
    assert _unknown_keys(Settings, data) == []


def test_the_example_config_loads():
    Settings.load(ROOT / "vibekill.example.toml")


def test_relative_links_in_the_docs_point_at_real_files():
    broken = []
    for doc in DOCS:
        for target in re.findall(r"\]\((?!https?:|#|mailto:)([^)\s]+)\)", doc.read_text()):
            if not (doc.parent / target.split("#")[0]).exists():
                broken.append(f"{doc.relative_to(ROOT)} -> {target}")
    assert broken == []


def test_every_command_line_flag_the_docs_show_exists():
    helps = {name: _plain(CliRunner().invoke(app, [name, "--help"], terminal_width=200).output)
             for name in ("review", "ui", "serve", "doctor")}
    everything = " ".join(helps.values())
    missing = []
    for doc in DOCS:
        for line in doc.read_text().splitlines():
            if re.search(r"\bvibekill (review|ui|serve|doctor)\b|^\s+--[a-z]", line):
                missing += [f"{doc.name}: {flag}" for flag in re.findall(r"(?<![\w-])--[a-z][a-z-]+", line)
                            if flag not in everything and flag not in {"--no-index", "--network", "--format"}]
    assert missing == []


def test_no_doc_names_a_tool_this_project_is_not_built_with():
    for doc in DOCS + [ROOT / "src" / "vibekill" / "report" / "template.html"]:
        assert "kiro" not in doc.read_text().lower(), doc.name
