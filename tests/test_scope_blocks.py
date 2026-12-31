"""Splitting a file's diff into blocks the info button can explain."""
from __future__ import annotations

from diffs import ctx, d_add, d_delete, d_modify
from vibekill.scope.blocks import MAX_ROWS, build_blocks
from vibekill.scope.explain import explain_files
from vibekill.scope.grouping import group_files
from vibekill.scope.intent import build_intent

CODE = [
    "import os",
    "from app import db",
    "",
    "def list_users():",
    "    return db.all()",
    "",
    "class UserRepo:",
    "    def get(self):",
    "        return 1",
    "",
    "LIMIT = 10",
]


def blocks_for(context, path, **intent):
    intent = build_intent(**(intent or {"title": "Add users endpoint"}))
    files, _ = group_files(context, intent)
    explain_files(files, context)
    group = next(g for g in files if g.path == path)
    return build_blocks(group, context.file_by_path(path), intent)


def test_new_python_file_is_split_into_units():
    context = ctx(d_add("app/users.py", CODE), with_content=True)
    labels = [b.label for b in blocks_for(context, "app/users.py")]
    assert labels == ["imports", "function `list_users`", "class `UserRepo`", "module-level code"]


def test_new_function_is_described_as_added_with_its_size():
    context = ctx(d_add("app/users.py", CODE), with_content=True)
    block = next(b for b in blocks_for(context, "app/users.py") if b.label == "function `list_users`")
    assert block.what == "Adds function `list_users` (2 lines)."
    assert (block.added, block.removed) == (3, 0)  # the function plus its leading blank line


def test_editing_one_function_gives_one_block_with_context():
    old = ["    return db.all()"]
    new = ["    return db.all(limit=5)"]
    before = ["def other():", "    pass", "", "def list_users():"]
    content = "\n".join([*before, *new]) + "\n"
    context = ctx(d_modify("app/users.py", old, new, before=before), contents={"app/users.py": content})
    blocks = blocks_for(context, "app/users.py")
    assert [b.label for b in blocks] == ["function `list_users`"]
    assert blocks[0].what == "Changes function `list_users` (+1, -1)."
    assert [r.kind for r in blocks[0].rows] == ["ctx", "del", "add"]


def test_adding_a_line_inside_an_existing_function_is_a_change_not_a_new_function():
    before = ["def list_users():", "    a = 1"]
    content = "\n".join([*before, "    b = 2"]) + "\n"
    diff = d_modify("app/users.py", [], ["    b = 2"], before=before)
    block = blocks_for(ctx(diff, contents={"app/users.py": content}), "app/users.py")[0]
    assert block.what == "Changes function `list_users` (+1, -0)."


def test_deleted_lines_stay_with_the_function_they_were_removed_from():
    before = ["def list_users():"]
    new = ["    return []"]
    content = "\n".join([*before, *new]) + "\n"
    context = ctx(d_modify("app/users.py", ["    return db.all()", "    # old"], new, before=before),
                  contents={"app/users.py": content})
    block = blocks_for(context, "app/users.py")[0]
    assert block.label == "function `list_users`" and block.removed == 2


def test_new_imports_are_one_block_with_import_tags():
    context = ctx(d_add("app/users.py", CODE), with_content=True)
    block = blocks_for(context, "app/users.py")[0]
    assert block.what == "Adds imports."
    assert [r.tag for r in block.rows if r.kind == "add"][:2] == ["import", "import"]


def test_comment_and_blank_lines_are_tagged():
    lines = ["def f():", "    # explain", "    x = 1", "", "    return x"]
    context = ctx(d_add("a.py", lines), with_content=True)
    tags = {r.text.strip(): r.tag for r in blocks_for(context, "a.py")[0].rows}
    assert tags["# explain"] == "comment" and tags[""] == "blank line" and tags["x = 1"] == ""


def test_non_python_files_get_one_block_per_hunk_named_by_the_heading():
    diff = (
        "diff --git a/web/app.js b/web/app.js\n--- a/web/app.js\n+++ b/web/app.js\n"
        "@@ -10,2 +10,3 @@ function render(items) {\n-  a();\n+  b();\n+  c();\n"
        "@@ -40,1 +41,1 @@\n-  x();\n+  y();\n"
    )
    blocks = blocks_for(ctx(diff), "web/app.js")
    assert [b.label for b in blocks] == ["code in `render`", "lines 41-41"]
    assert blocks[1].what == "Changes lines 41-41 (+1, -1)."


def test_python_without_contents_falls_back_to_hunks():
    context = ctx(d_add("a.py", CODE))
    assert [b.label for b in blocks_for(context, "a.py")] == ["lines 1-11"]


def test_python_that_does_not_parse_falls_back_to_hunks():
    context = ctx(d_add("a.py", ["def broken(:"]), with_content=True)
    assert [b.label for b in blocks_for(context, "a.py")] == ["lines 1-1"]


def test_deleted_file_is_one_block():
    context = ctx(d_delete("old/x.py", ["a = 1", "b = 2"]))
    block = blocks_for(context, "old/x.py")[0]
    assert block.what == "Removes 2 lines." and block.removed == 2


def test_block_why_prefers_a_name_link_to_the_intent():
    context = ctx(d_add("app/users.py", CODE), with_content=True)
    by_label = {b.label: b for b in blocks_for(context, "app/users.py")}
    assert by_label["function `list_users`"].why == 'Named like the stated change: "user" is in the PR title.'
    assert by_label["module-level code"].why.startswith("Probably needed for the stated change")


def test_long_blocks_are_cut_and_say_how_much_is_hidden():
    lines = ["def big():", *(f"    x{i} = {i}" for i in range(MAX_ROWS + 20))]
    block = blocks_for(ctx(d_add("a.py", lines), with_content=True), "a.py")[0]
    assert len(block.rows) == MAX_ROWS and block.hidden == 21


def test_gaps_between_hunks_in_one_block_are_marked():
    before = ["def f():"]
    diff = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n"
        "@@ -1,2 +1,2 @@\n def f():\n-    a = 1\n+    a = 2\n"
        "@@ -20,1 +20,1 @@\n-    b = 1\n+    b = 2\n"
    )
    content = "def f():\n    a = 2\n" + "\n" * 17 + "    b = 2\n"
    blocks = blocks_for(ctx(diff, contents={"a.py": content}), "a.py")
    assert [r.kind for r in blocks[0].rows].count("gap") == 1
    assert before  # keeps the fixture readable


def test_technical_detail_names_the_rule_and_lines():
    context = ctx(d_add("app/users.py", CODE), with_content=True)
    block = blocks_for(context, "app/users.py")[1]
    assert block.technical.startswith("rule core.term_match;") and "lines 4-5" in block.technical
