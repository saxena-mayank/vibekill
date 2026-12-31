"""Built-in checks speak only about what the PR changed, and don't call good tests weak.

A small edit to a long function is not a long-function finding, and `assert x is not None`
before real value checks is not a weak assertion.
"""
from __future__ import annotations

from diffs import ctx, d_add, d_modify
from vibekill.analysis.heuristics import run_heuristics


def found(context, rule: str):
    return [f for f in run_heuristics(context) if f.rule_id == f"vibekill.{rule}"]


def edit_inside(path: str, body: list[str], *, edited: slice, new: list[str]):
    """A file where `body` already existed and the PR replaced the lines in `edited` with `new`."""
    lines = list(body)
    removed = lines[edited]
    lines[edited] = new
    before = body[: edited.start]
    content = "\n".join(lines) + "\n"
    return ctx(d_modify(path, removed, new, before=before), contents={path: content})


# --------------------------------------------------------------------------- #
# Weak assertions: only when nothing in the test checks a value
# --------------------------------------------------------------------------- #
def test_not_none_guard_before_real_checks_is_fine():
    lines = ["def test_a(db):", "    row = db.get(1)", "    assert row is not None",
             "    assert row.name == 'x'", "    assert row.age == 3"]
    assert found(ctx(d_add("tests/test_a.py", lines), with_content=True), "testing.weak_assertion") == []


def test_not_none_as_a_type_guard_before_using_the_value_is_fine():
    lines = ["def test_a(db):", "    racing = db.get(1)", "    assert racing is not None",
             "    racing.email = 'new@example.com'", "    result = run()", "    assert result.exit_code == 0"]
    assert found(ctx(d_add("tests/test_a.py", lines), with_content=True), "testing.weak_assertion") == []


def test_a_mock_assertion_counts_as_a_real_check():
    lines = ["def test_a(mock):", "    r = build()", "    assert r is not None", "    mock.save.assert_called_once()"]
    assert found(ctx(d_add("tests/test_a.py", lines), with_content=True), "testing.weak_assertion") == []


def test_pytest_raises_counts_as_a_real_check():
    lines = ["def test_a():", "    r = build()", "    assert r is not None", "    with pytest.raises(ValueError):",
             "        build(None)"]
    assert found(ctx(d_add("tests/test_a.py", lines), with_content=True), "testing.weak_assertion") == []


def test_a_test_whose_every_assertion_is_weak_is_one_finding():
    lines = ["def test_a():", "    a = build()", "    assert a is not None", "    b = other()",
             "    assert b is not None", "    assert isinstance(a, dict)"]
    hits = found(ctx(d_add("tests/test_a.py", lines), with_content=True), "testing.weak_assertion")
    assert len(hits) == 1 and hits[0].line == 3
    assert "every assertion" in hits[0].body.lower() and "3 of them" in hits[0].body


def test_constant_true_beside_a_real_check_is_still_noise_but_not_the_whole_test():
    lines = ["def test_a():", "    assert True", "    assert build() == 3"]
    assert found(ctx(d_add("tests/test_a.py", lines), with_content=True), "testing.weak_assertion") == []


# --------------------------------------------------------------------------- #
# Long functions: only when the PR added a meaningful part of it
# --------------------------------------------------------------------------- #
def registry(n: int) -> list[str]:
    return ["def init_app(app):"] + [f"    register_{i}(app)" for i in range(n)]


def test_a_small_edit_to_an_already_long_function_is_not_reported():
    context = edit_inside("ext.py", registry(100), edited=slice(50, 51), new=["    register_x(app)", "    register_y(app)"])
    assert found(context, "complexity.long_function") == []


def test_a_new_long_function_is_reported_with_how_much_the_pr_added():
    context = ctx(d_add("ext.py", registry(80)), with_content=True)
    (hit,) = found(context, "complexity.long_function")
    assert "81 lines" in hit.body and "added 81" in hit.body


def test_growing_a_function_by_a_third_or_ten_lines_is_reported():
    big = edit_inside("ext.py", registry(100), edited=slice(50, 51), new=[f"    more_{i}(app)" for i in range(12)])
    assert len(found(big, "complexity.long_function")) == 1
    ten = edit_inside("ext.py", registry(100), edited=slice(50, 51), new=[f"    more_{i}(app)" for i in range(10)])
    assert len(found(ten, "complexity.long_function")) == 1
    nine = edit_inside("ext.py", registry(100), edited=slice(50, 51), new=[f"    more_{i}(app)" for i in range(9)])
    assert found(nine, "complexity.long_function") == []


# --------------------------------------------------------------------------- #
# The other shape checks follow the same rule
# --------------------------------------------------------------------------- #
DEEP = ["def f(a):", "    if a:", "        for x in a:", "            while x:", "                with x:",
        "                    try:", "                        if x:", "                            go(x)", "                    except Exception:", "                        pass"]


def test_deep_nesting_is_reported_only_when_the_deep_code_changed():
    elsewhere = edit_inside("n.py", [*DEEP, "    return 1"], edited=slice(len(DEEP), len(DEEP) + 1), new=["    return 2"])
    assert found(elsewhere, "complexity.deep_nesting") == []
    inside = edit_inside("n.py", [*DEEP, "    return 1"], edited=slice(7, 8), new=["                            go2(x)"])
    assert len(found(inside, "complexity.deep_nesting")) == 1


def test_a_brand_new_deeply_nested_function_is_reported():
    assert len(found(ctx(d_add("n.py", DEEP), with_content=True), "complexity.deep_nesting")) == 1


SIG = ["def f(a, b, c, d, e, f2, g):", "    return a + b + c + d + e + f2 + g"]


def test_many_parameters_are_reported_only_when_the_signature_changed():
    body_edit = edit_inside("p.py", SIG, edited=slice(1, 2), new=["    return a"])
    assert found(body_edit, "complexity.too_many_parameters") == []
    assert len(found(ctx(d_add("p.py", SIG), with_content=True), "complexity.too_many_parameters")) == 1
    sig_edit = edit_inside("p.py", ["def f(a, b, c, d, e, f2):", "    return a"], edited=slice(0, 1),
                           new=["def f(a, b, c, d, e, f2, g):"])
    assert len(found(sig_edit, "complexity.too_many_parameters")) == 1


UNUSED = ["def f(a, b, c):", "    return a + b"]


def test_an_unused_parameter_is_reported_only_when_the_signature_changed():
    body_edit = edit_inside("u.py", UNUSED, edited=slice(1, 2), new=["    return a + b + 1"])
    assert found(body_edit, "redundancy.unused_parameter") == []
    assert len(found(ctx(d_add("u.py", UNUSED), with_content=True), "redundancy.unused_parameter")) == 1
