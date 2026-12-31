"""Plain-language help for each finding, and the review split into three steps.

Every renderer (HTML, Markdown, the Streamlit UI) reads `review_view`, so they show the
same order: automatic checks first, then the AI review, then the overall verdict.

The aim is to help someone decide "flag it or let it go" without reading the code
style guides. Each finding gets a suggested action, a one-line meaning, and a hint for
when it is fine to ignore. The original tool or model text is kept as `detail`.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..aggregate import verdict_for
from ..models import Category, Finding, ReviewResult, Severity, Verdict

ACTIONS = {
    Severity.BLOCKER: ("fix", "Fix before merging"),
    Severity.MAJOR: ("look", "Look at this before merging"),
    Severity.MINOR: ("call", "Your call"),
    Severity.INFO: ("let_go", "Fine to let go"),
}
ACTION_ORDER = ["fix", "look", "call", "let_go"]

VERDICT_LABELS = {
    Verdict.REQUEST_CHANGES: "Changes requested",
    Verdict.COMMENT: "Comments to address",
    Verdict.APPROVE: "No blocking issues",
}

TOOL_LABELS = {
    "ruff": "ruff (code errors)",
    "bandit": "bandit (security checker)",
    "semgrep": "semgrep (security rules)",
    "built-in": "vibekill built-in checks",
}

# What each check looks for, in plain words. Shown next to the result so that "nothing
# found" can be told apart from "didn't look".
LOOKS_FOR = {
    "ruff": "Code that can't run or is probably a mistake: syntax errors, undefined names, "
    "unused imports and variables. Errors only, not style.",
    "bandit": "Security risks in Python: unsafe loading of data, weak hashing, running system "
    "commands, fixed passwords, web requests with no time limit.",
    "semgrep": "vibekill's starter rules for Python and JavaScript/TypeScript: secrets in logs, "
    "shared default values, blocking calls in async code, queries and commands built from text, "
    "unchecked login tokens, open CORS, unsafe HTML and eval. Plus any rules you add.",
    "built-in": "Swallowed errors, overly broad catches, tests that check nothing or very little, "
    "copied code, functions the PR made much longer or deeper, hard-coded secrets, "
    "database queries or commands built from text, debug leftovers.",
}
RUFF_REMOTE_NOTE = " For pull request links, vibekill's fixed rules are used, not the project's own ruff settings."

AGENT_LABELS = {
    "security": "security",
    "quality": "code quality",
    "testing": "test",
    "complexity": "complexity",
}

# rule id or prefix -> (plain title, what it means, fine to let go if ...)
RULES: dict[str, tuple[str, str, str]] = {
    # vibekill built-in checks
    "vibekill.complexity.long_function": (
        "Long function",
        "This function is long, so it is harder to read, test and change safely.",
        "the PR only made a small edit to a function that was already long.",
    ),
    "vibekill.complexity.deep_nesting": (
        "Deeply nested code",
        "Many checks and loops sit inside each other, which makes it easy to miss a case.",
        "each level is a simple check that exits early.",
    ),
    "vibekill.complexity.too_many_parameters": (
        "Function takes many inputs",
        "A function with many inputs is easy to call the wrong way.",
        "most inputs are optional and are passed by name.",
    ),
    "vibekill.complexity.comment_ratio": (
        "Lots of comments",
        "Many new lines are comments. AI tools often add comments that repeat what the code says.",
        "the comments explain why the code does something, not what it does.",
    ),
    "vibekill.correctness.broad_except": (
        "Catches every kind of error",
        "Catching every error can hide real bugs along with the one the code expected.",
        "this is a top-level handler that records the error and stops cleanly.",
    ),
    "vibekill.correctness.swallowed_exception": (
        "Error is caught and ignored",
        "If something fails here nobody will know, and the problem shows up later somewhere else.",
        "ignoring this error is intended and a comment says why.",
    ),
    "vibekill.correctness.syntax_error": (
        "File is not valid code",
        "The file can't be read as Python, so it will fail as soon as it is used.",
        "the file is a template and is not meant to run as Python.",
    ),
    "vibekill.redundancy.cross_file_duplicate": (
        "Code copied from another file",
        "The same code is in another changed file, so a later fix may reach only one copy.",
        "the two copies are meant to change separately, for example test setup.",
    ),
    "vibekill.redundancy.duplicate_block": (
        "Code repeated in this file",
        "The same lines appear twice, so a later fix may reach only one of them.",
        "it is test data or setup, where repeating it keeps each case easy to read.",
    ),
    "vibekill.redundancy.unused_parameter": (
        "Input that is never used",
        "The function accepts something it never uses, which can mean a step was forgotten.",
        "the function must match a fixed shape, such as a callback.",
    ),
    "vibekill.testing.no_assertion": (
        "Test that checks nothing",
        "This test passes even if the code is wrong, because it never checks the result.",
        "the only purpose of the test is to show that no error is raised.",
    ),
    "vibekill.testing.weak_assertion": (
        "Test that checks very little",
        "The test checks so little that many wrong answers would still pass.",
        "another test checks the actual result.",
    ),
    "vibekill.debug.leftover_print": (
        "Debug output left in",
        "Printing to the console was left in the change and will add noise to logs.",
        "the program is a command-line tool that is meant to print.",
    ),
    "vibekill.quality.todo_added": (
        "New note about unfinished work",
        "The change adds a TODO note, which tends to stay forever unless someone owns it.",
        "the note points to a tracked task.",
    ),
    "vibekill.security.hardcoded_secret": (
        "Possible password or key in the code",
        "A value that looks like a password or key is written in the code, where anyone with the code can read it.",
        "it is a test value or a placeholder, not a real secret.",
    ),
    "vibekill.security.insecure_transport": (
        "Security check for connections is off",
        "Certificate checking is switched off, so someone on the network could read or change the traffic.",
        "it only talks to a local test server.",
    ),
    "vibekill.security.dangerous_eval": (
        "Runs code built from text",
        "The program runs code it builds from text. If that text comes from a user, they can run anything.",
        "the text is fixed in the code and never comes from outside.",
    ),
    "vibekill.security.sql_injection": (
        "Database query built from text",
        "A database query is built by joining text. If a value comes from a user, they could change the query.",
        "every value comes from the code itself or is passed as a query parameter.",
    ),
    "vibekill.security.shell_injection_risk": (
        "Runs a system command",
        "The program runs a system command. If part of it comes from a user, they could run other commands.",
        "the whole command is fixed in the code.",
    ),
    # ruff
    "ruff.F401": (
        "Unused import",
        "Something is imported but never used.",
        "it is there on purpose so other code can import it from here.",
    ),
    "ruff.F841": (
        "Value stored but never used",
        "A value is saved and then never used, which can mean a step was forgotten.",
        "it is a harmless leftover.",
    ),
    "ruff.F821": (
        "Name that doesn't exist",
        "The code uses a name that isn't defined, so this line fails when it runs.",
        "the name is created in an unusual way on purpose (rare).",
    ),
    "ruff.E9": (
        "Code that can't run",
        "Python can't run this code as written.",
        "the file is not meant to run as Python.",
    ),
    "ruff.E7": (
        "Statement that is likely a mistake",
        "This statement is written in a way that often hides a bug, such as comparing to None with ==.",
        "the rule doesn't apply to this code.",
    ),
    "ruff.F": (
        "Likely code mistake",
        "ruff found code that is probably wrong, such as an unused or undefined name.",
        "the detail below shows the rule doesn't apply here.",
    ),
    "ruff": (
        "Code rule matched",
        "ruff, a code checker, flagged this line. The detail below names the rule.",
        "the rule doesn't fit this code.",
    ),
    # bandit
    "bandit.B101": (
        "Check that can silently disappear",
        "assert statements are skipped when Python runs in optimised mode, so this check may never run.",
        "it is in a test, or it only checks something that can never be false.",
    ),
    "bandit.B105": (
        "Possible password in the code",
        "A value that looks like a password is written in the code, where anyone with the code can read it.",
        "it is a test value or a placeholder, not a real secret.",
    ),
    "bandit.B106": (
        "Possible password in the code",
        "A value that looks like a password is passed in the code, where anyone with the code can read it.",
        "it is a test value or a placeholder, not a real secret.",
    ),
    "bandit.B107": (
        "Possible password in the code",
        "A default value that looks like a password is written in the code.",
        "it is a test value or a placeholder, not a real secret.",
    ),
    "bandit.B110": (
        "Error is caught and ignored",
        "If something fails here nobody will know, and the problem shows up later somewhere else.",
        "ignoring this error is intended and a comment says why.",
    ),
    "bandit.B112": (
        "Error is skipped inside a loop",
        "An error inside a loop is ignored and the loop carries on, so failures go unnoticed.",
        "skipping bad items is intended and they are logged.",
    ),
    "bandit.B113": (
        "Web request with no time limit",
        "A web request has no timeout, so the program can hang if the other side never answers.",
        "a timeout is set for all requests somewhere else.",
    ),
    "bandit.B301": (
        "Loads data that can run code",
        "Loading pickled data can run code hidden inside that data.",
        "the data only ever comes from your own trusted storage.",
    ),
    "bandit.B311": (
        "Predictable random numbers",
        "This random number generator is predictable, so it must not be used for passwords, tokens or keys.",
        "it is used for something harmless, such as shuffling test data.",
    ),
    "bandit.B324": (
        "Weak hash",
        "MD5 and SHA-1 can be forged, so they must not protect passwords or check that data is genuine.",
        "it is only used as a cache key or a checksum, not for security.",
    ),
    "bandit.B404": (
        "Uses the module that runs system commands",
        "The code imports the module that runs system commands. On its own this is only a note.",
        "the commands it runs are fixed in the code.",
    ),
    "bandit.B501": (
        "Security check for connections is off",
        "Certificate checking is switched off, so someone on the network could read or change the traffic.",
        "it only talks to a local test server.",
    ),
    "bandit.B6": (
        "Runs a system command",
        "The program runs a system command. If part of it comes from a user, they could run other commands.",
        "the whole command is fixed in the code.",
    ),
    "bandit.B608": (
        "Database query built from text",
        "A database query is built by joining text. If a value comes from a user, they could change the query.",
        "every value comes from the code itself or is passed as a query parameter.",
    ),
    "bandit": (
        "Possible security risk",
        "bandit, a security checker, flagged this line. The detail below says what it saw.",
        "the value it worries about can never come from outside the program.",
    ),
    # vibekill's own semgrep rules (src/vibekill/rules)
    "vibekill-log-sensitive-value": (
        "Secret written to the log",
        "A password, key or token is printed to the log, where anyone who can read logs can read it.",
        "the value is a name or a masked version, not the secret itself.",
    ),
    "vibekill-mutable-default-argument": (
        "Default value is shared between calls",
        "A list or dict used as a default is created once, so changes made in one call show up in the next.",
        "the function never changes that value.",
    ),
    "vibekill-sleep-in-async": (
        "Blocking sleep inside async code",
        "time.sleep freezes the whole program while it waits, so every other request is held up too.",
        "this code runs in its own thread, not on the main loop.",
    ),
    "vibekill-blocking-request-in-async": (
        "Blocking web request inside async code",
        "A web request that waits freezes the whole program, so every other request is held up too.",
        "this code runs in its own thread, not on the main loop.",
    ),
    "vibekill-sql-built-from-text": (
        "Database query built from text",
        "A query is built by putting values into text. If a value comes from a user, they could change the query.",
        "every value comes from the code itself, such as a fixed table name.",
    ),
    "vibekill-jwt-signature-not-checked": (
        "Login token accepted without checking it",
        "The token's signature is not checked, so anyone can make up a token and be believed.",
        "this is a test, or the token was already checked earlier in the same request.",
    ),
    "vibekill-cors-allow-all-with-credentials": (
        "Any website can use the visitor's login",
        "Any website may call this API with the visitor's cookies, so a hostile page could act as the visitor.",
        "the API has no login and serves only public data.",
    ),
    "vibekill-js-eval": (
        "Runs code built from text",
        "eval and new Function run text as code. If the text comes from outside, it can run anything.",
        "the text is fixed in the code and never comes from outside.",
    ),
    "vibekill-js-unsafe-html": (
        "Unescaped text put into the page",
        "Text put into the page as HTML can contain script that then runs. If it comes from a user, that is an attack.",
        "the text is fixed in the code or already cleaned by a trusted library.",
    ),
    "vibekill-js-shell-command-from-text": (
        "System command built from text",
        "A command is built by joining text. If any part comes from a user, they could run other commands.",
        "every part of the command is fixed in the code.",
    ),
    "vibekill-js-tls-check-disabled": (
        "Connection security check switched off",
        "Certificate checking is off for the whole process, so anyone on the network could read or change traffic.",
        "it is a local test setup that never reaches production.",
    ),
    "vibekill-js-sql-built-from-text": (
        "Database query built from text",
        "A query is built by putting values into text. If a value comes from a user, they could change the query.",
        "every value comes from the code itself, such as a fixed table name.",
    ),
    "vibekill-js-token-in-local-storage": (
        "Login token kept where page scripts can read it",
        "Any script on the page can read localStorage, so one injected script can steal the token.",
        "the token is short-lived and the site has strict controls on which scripts can run.",
    ),
    "semgrep": (
        "Matched one of your rules",
        "A rule from your own semgrep rule set matched this code.",
        "the rule doesn't fit this code.",
    ),
}

CHECKS_INTRO = (
    "Rules that read the code directly. They need no AI and give the same result every time. "
    "A match means the pattern is definitely there; whether it matters here is your call."
)

AI_LET_GO = {
    Category.SECURITY: "you can show that the input it describes cannot reach this code.",
    Category.CORRECTNESS: "you can explain why the situation it describes cannot happen.",
    Category.TESTING: "another test already checks this behaviour.",
    Category.COMPLEXITY: "the simpler version would miss a case you need.",
    Category.REDUNDANCY: "the copy is intentional, for example to keep two parts independent.",
}


@dataclass
class Guide:
    """One finding, explained for someone deciding whether to act on it."""

    action: str  # fix, look, call or let_go
    action_label: str
    title: str
    what: str
    let_go_if: str
    found_by: str
    trust: str
    detail: str  # the original tool or check text, for developers
    path: str | None
    line: int | None
    evidence: str
    suggestion: str
    rule_id: str
    severity: str


def explain_finding(f: Finding) -> Guide:
    action, label = ACTIONS[f.severity]
    if f.source == "llm":
        title, what = f.title, f.body
        let_go = AI_LET_GO.get(f.category, "you disagree after reading the quoted code.")
        detail = ""
    else:
        title, what, let_go = _rule(f)
        detail = f"{f.title}. {f.body}".strip() if f.body and f.body != f.title else f.title
        detail += f" (rule {f.rule_id})" if f.rule_id else ""
    return Guide(
        action=action,
        action_label=label,
        title=title,
        what=what,
        let_go_if=let_go,
        found_by=_found_by(f),
        trust=_trust(f),
        detail=detail,
        path=f.path,
        line=f.line,
        evidence=f.evidence,
        suggestion=f.suggestion,
        rule_id=f.rule_id,
        severity=f.severity.value,
    )


def _rule(f: Finding) -> tuple[str, str, str]:
    """The most specific entry: the exact id, then shorter prefixes, then the tool."""
    rule = f.rule_id or ""
    for length in range(len(rule), 0, -1):
        if rule[:length] in RULES and (length == len(rule) or rule[length - 1] in ".BEF0123456789"):
            return RULES[rule[:length]]
    if f.agent in RULES:
        return RULES[f.agent]
    return (f.title, f.body, "you have read it and it doesn't apply.")


def _found_by(f: Finding) -> str:
    if f.source == "llm":
        return f"AI {AGENT_LABELS.get(f.agent, f.agent)} reviewer"
    if f.source == "heuristic":
        return "vibekill built-in check"
    return TOOL_LABELS.get(f.agent, f.agent)


def _trust(f: Finding) -> str:
    if f.source != "llm":
        return ""  # said once for the whole step, see CHECKS_INTRO
    if "evidence-relocated" in f.tags:
        text = "The AI quoted a real line from the change (line number corrected)."
    elif "evidence-verified" in f.tags:
        text = "The AI quoted this exact line, so it is looking at real code."
    else:
        text = "The AI did not quote a line, so treat this as a hint."
    if "corroborated" in f.tags:
        text += " An automatic rule found the same problem, which makes it much more likely to be real."
    else:
        text += " Its reasoning can still be wrong, so read it."
    if "capped-uncorroborated" in f.tags:
        text += " It was marked less severe because no automatic rule agreed."
    return text


# --------------------------------------------------------------------------- #
# The review in three steps
# --------------------------------------------------------------------------- #
def review_view(result: ReviewResult) -> dict:
    fail_on = Severity.parse(result.policy.get("fail_on", "blocker"), Severity.BLOCKER)
    checks = [f for f in result.findings if f.source != "llm"]
    ai = [f for f in result.findings if f.source == "llm"]
    model = result.policy.get("model", {})
    agents = [_agent_row(a) for a in result.agent_results]
    # The AI ran if at least one reviewer finished. A model that was chosen but failed on every
    # call did not run, and saying it did would leave an empty section with no explanation.
    ai_ran = model.get("mode", "none") != "none" and any(a["status"] == "ran" for a in agents)
    tools = _tool_rows(result)
    return {
        "checks": {"tools": tools, **_section(checks, fail_on)},
        "ai": {"ran": ai_ran, "model_line": model.get("line", "Model: none"), "agents": agents,
               "not_run_reason": "" if ai_ran else _not_run_reason(model, agents),
               **_section(ai, fail_on)},
        "overall": _overall(result, fail_on, tools, agents, ai_ran),
    }


def _not_run_reason(model: dict, agents: list[dict]) -> str:
    """Why there is no AI review, in words someone can act on."""
    errors = [a["note"] for a in agents if a["status"] == "failed"]
    if errors and len(set(errors)) == 1:
        return f"Every AI reviewer failed with the same error: {errors[0]}"
    if errors:
        return "Every AI reviewer failed. " + " ".join(f"{a['label']}: {a['note']}" for a in agents if a["status"] == "failed")
    if model.get("reason"):
        return f"The chosen model could not be used: {model['reason']}. Nothing was sent to it."
    return "The AI review did not run. Choose a model in the sidebar to add it; the automatic checks do not need one."


def _section(findings: list[Finding], fail_on: Severity) -> dict:
    cards = sorted(
        (explain_finding(f) for f in findings),
        key=lambda g: (ACTION_ORDER.index(g.action), g.path or "", g.line or 0),
    )
    counts = {a: sum(1 for c in cards if c.action == a) for a in ACTION_ORDER}
    verdict = verdict_for(findings, fail_on)
    return {
        "cards": cards,
        "counts": counts,
        "verdict": verdict.value,
        "verdict_label": VERDICT_LABELS[verdict],
        "summary": _summary(counts),
    }


def _summary(counts: dict[str, int]) -> str:
    if not any(counts.values()):
        return "Nothing found."
    labels = {"fix": "to fix", "look": "to look at", "call": "your call", "let_go": "fine to let go"}
    return ", ".join(f"{counts[a]} {labels[a]}" for a in ACTION_ORDER if counts[a]) + "."


def _overall(result: ReviewResult, fail_on: Severity, tools: list[dict], agents: list[dict], ai_ran: bool) -> dict:
    label = VERDICT_LABELS[result.verdict]
    at_or_above = sum(1 for f in result.findings if f.severity.rank >= fail_on.rank)
    worth_a_look = sum(1 for f in result.findings if f.severity.rank >= Severity.MINOR.rank)
    if result.verdict is Verdict.REQUEST_CHANGES:
        reason = f"{_n(at_or_above)} at or above '{fail_on.value}', the level set for requesting changes."
    elif result.verdict is Verdict.COMMENT:
        reason = f"Nothing reached '{fail_on.value}', but {_n(worth_a_look)} worth a look."
    else:
        reason = "Nothing above 'info' was found in the reviewed files."
    caveats = []
    if not ai_ran:
        caveats.append("The AI review did not run, so this verdict rests on the automatic checks only.")
    failed = [a for a in agents if a["status"] == "failed"]
    if failed and ai_ran:
        caveats.append(f"{len(failed)} of {len(agents)} AI reviewers failed, so their part of the review is missing.")
    for t in tools:
        if t["status"] in ("failed", "missing"):
            caveats.append(f"{t['label']} did not run ({t['note']}).")
    if result.context.skipped_files:
        caveats.append(f"{len(result.context.skipped_files)} file(s) were too big to review and were left out.")
    return {"verdict": result.verdict.value, "verdict_label": label, "reason": reason, "caveats": caveats}


def _n(count: int) -> str:
    return "1 finding is" if count == 1 else f"{count} findings are"


def _tool_rows(result: ReviewResult) -> list[dict]:
    rows = []
    for item in result.analyzer_results:
        name = item["name"]
        count = sum(1 for f in result.findings if f.source == "tool" and f.agent == name)
        reason = item.get("error") or item.get("skipped_reason") or ""
        if item.get("ran"):
            status, note = "ran", f"{count} finding(s)"
        elif item.get("error"):
            status, note = "failed", reason
        elif reason.startswith("optional"):
            status, note = "optional", reason
        elif "not installed" in reason:
            status, note = "missing", reason
        else:
            status, note = "skipped", reason
        looks_for = LOOKS_FOR.get(name, "")
        if name == "ruff" and result.context.mode == "github":
            looks_for += RUFF_REMOTE_NOTE
        rows.append({"name": name, "label": TOOL_LABELS.get(name, name), "status": status, "count": count,
                     "note": note, "scanned": item.get("files_scanned", 0), "looks_for": looks_for})
    if "heuristics" in result.tools_used:
        count = sum(1 for f in result.findings if f.source == "heuristic")
        rows.append({"name": "built-in", "label": TOOL_LABELS["built-in"], "status": "ran", "count": count,
                     "note": f"{count} finding(s)", "scanned": len(result.context.reviewable_files()),
                     "looks_for": LOOKS_FOR["built-in"]})
    for row in rows:
        row["result"] = status_text(row)
    return rows


def _files(n: int) -> str:
    return f"{n} file" if n == 1 else f"{n} files"


def _found(n: int) -> str:
    return "nothing found" if n == 0 else (f"{n} finding" if n == 1 else f"{n} findings")


def status_text(row: dict) -> str:
    """A tool or reviewer row in a few words, for tables."""
    scanned = row.get("scanned", 0)
    ran = f"Ran on {_files(scanned)}: {_found(row['count'])}" if scanned else f"Ran: {_found(row['count']).replace('nothing found', '0 findings')}"
    return {
        "ran": ran,
        "optional": "Optional, not installed",
        "failed": f"Failed: {row['note']}",
        "missing": f"Not installed: {row['note']}",
    }.get(row["status"], f"Skipped: {row['note']}")


def _agent_row(a) -> dict:
    if a.error:
        status, note = "failed", a.error
    elif a.skipped_reason:
        status, note = "skipped", a.skipped_reason
    else:
        status, note = "ran", a.summary or f"{len(a.findings)} finding(s)"
    row = {"name": a.name, "label": f"AI {AGENT_LABELS.get(a.name, a.name)} reviewer", "status": status,
           "count": len(a.findings), "note": " ".join(str(note).split())[:240]}
    row["result"] = status_text(row)
    return row
