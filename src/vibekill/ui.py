"""Streamlit interface for people who prefer not to use the CLI.

Run with ``vibekill ui``. Reviews execute in this process; repository paths are
therefore paths on the machine running Streamlit, not paths on the browser's
computer.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import streamlit as st

from vibekill.models import ReviewResult
from vibekill.pipeline import SourceError, run_review
from vibekill.prurl import PRLinkError, parse_pr_url
from vibekill.report import (
    VERSION,
    render_html,
    render_json,
    render_markdown,
    render_pr_comment,
    render_sarif,
)
from vibekill.report.guidance import CHECKS_INTRO, review_view, status_text
from vibekill.settings import Settings, find_config_file

ICON = Path(__file__).parent / "report" / "icon.svg"
st.set_page_config(page_title="vibekill", page_icon=str(ICON), layout="wide")

# What each provider needs. `url` and `model` are the starting values; a blank means the
# person has to supply it. Hints are shown under the field, not hidden in a tooltip.
PROVIDERS: dict[str, dict[str, Any]] = {
    "auto": {"label": "Auto-detect local model"},
    "none": {"label": "Deterministic checks only (fastest)"},
    "ollama": {
        "label": "Ollama",
        "url": "http://127.0.0.1:11434",
        "url_hint": "Where Ollama is running. This machine by default, so nothing leaves it.",
        "model": "qwen2.5-coder:7b",
        "model_hint": "A model you have pulled, for example qwen2.5-coder:7b.",
        "key": False,
    },
    "openai": {
        "label": "OpenAI-compatible (OpenAI, Azure OpenAI, Gemini, Llama gateway)",
        "url": "",
        "url_hint": "Azure OpenAI: https://YOUR-RESOURCE.openai.azure.com/openai/v1 . "
        "OpenAI: https://api.openai.com/v1 . Gemini: https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "",
        "model_hint": "Azure OpenAI: the deployment name, not the model family. OpenAI and Gemini: the model name.",
        "key": True,
    },
    "anthropic": {
        "label": "Anthropic",
        "url": "https://api.anthropic.com",
        "url_hint": "Leave as is unless you use a gateway.",
        "model": "",
        "model_hint": "A Claude model name from your Anthropic console.",
        "key": True,
    },
    "bedrock": {
        "label": "Amazon Bedrock (API key)",
        "url": "",
        "url_hint": "https://bedrock-runtime.REGION.amazonaws.com , for example us-east-1.",
        "model": "",
        "model_hint": "The Bedrock model id, for example anthropic.claude-3-5-sonnet-20240620-v1:0.",
        "key": True,
    },
}
LOCAL_HOSTS = ["127.0.0.1", "localhost", "::1"]


def _env_default(provider: str, name: str) -> str:
    """The value from VIBEKILL_LLM__* when that provider is the one the environment chose."""
    if os.environ.get("VIBEKILL_LLM__PROVIDER") != provider:
        return ""
    return os.environ.get(f"VIBEKILL_LLM__{name}", "")


def review_form() -> tuple[bool, dict[str, Any]]:
    """Render the sidebar and return ``(submitted, values)``.

    There is deliberately no st.form here: a form holds every change until it is
    submitted, so the model fields could not appear when a provider is chosen.
    """
    st.sidebar.title("vibekill")
    st.sidebar.caption(f"Kills the vibe before your diff kills production · {VERSION}")
    mode = st.sidebar.radio(
        "Review source",
        ["airgapped", "github"],
        format_func=lambda value: "Local repository" if value == "airgapped" else "Pull request link",
        help="Local mode blocks public egress. A pull request link permits only that server and the model host.",
    )
    values: dict[str, Any] = {"mode": mode}
    with st.sidebar:
        if mode == "airgapped":
            st.subheader("1 · Repository")
            values["repo_path"] = st.text_input(
                "Path on this machine",
                value=".",
                help="The folder must be a Git repository on the machine running Streamlit.",
            )
            values["pr_title"] = st.text_input(
                "What is this change for? (optional)",
                placeholder="Add GET /users endpoint",
                help="Used to check which files trace back to the stated purpose.",
            )
            values["pr_body"] = st.text_area("Description (optional)", height=80)
            comparison = st.radio("Review", ["Commit range", "Working tree"])
            values["include_uncommitted"] = comparison == "Working tree"
            if values["include_uncommitted"]:
                values["base"], values["head"] = "HEAD", "HEAD"
                st.caption("Includes staged, unstaged, and untracked text files.")
            else:
                values["base"] = st.text_input("Base ref", value="HEAD~1")
                values["head"] = st.text_input("Head ref", value="HEAD")
        else:
            st.subheader("1 · Pull request")
            values["pr_link"] = st.text_input(
                "Pull request link",
                placeholder="https://github.com/owner/repo/pull/12/files",
                help="Works with github.com and GitHub Enterprise. The title and description are read from the PR.",
            )
            values["github_token"] = st.text_input(
                "Access token (private repositories)",
                type="password",
                help="Leave empty to use GITHUB_TOKEN for github.com, or GH_ENTERPRISE_TOKEN for your "
                "company's GitHub server. A token only works on the server that made it. Kept in memory only.",
            )
            st.caption("Fetch-only: vibekill never posts to the PR.")

        st.subheader("2 · Analysis")
        names = list(PROVIDERS)
        chosen = os.environ.get("VIBEKILL_LLM__PROVIDER")
        provider = st.selectbox(
            "Model provider",
            names,
            index=names.index(chosen) if chosen in PROVIDERS else 0,
            format_func=lambda name: PROVIDERS[name]["label"],
        )
        values["provider"] = provider
        _model_fields(provider, values)
        values["fail_on"] = st.selectbox(
            "Request changes at",
            ["blocker", "major", "minor", "info"],
            help="The lowest severity that changes the verdict and CLI exit code.",
        )
        submitted = st.button("Run review", type="primary", use_container_width=True)
    if mode == "airgapped":
        st.sidebar.info("Local mode blocks public egress by default.")
    else:
        st.sidebar.warning(
            "The pull request server and the model host are allowed. Use a model on this machine "
            "to keep model processing local."
        )
    return submitted, values


def _remembered(label: str, key: str, default: str, **kwargs: Any) -> str:
    """A text box that keeps its value when the provider is switched away and back.

    Streamlit forgets a widget's state in any run where it isn't drawn.
    """
    saved = st.session_state.setdefault("remembered_fields", {})
    value = st.text_input(label, value=saved.get(key, default), key=key, **kwargs)
    saved[key] = value
    return value


def _model_fields(provider: str, values: dict[str, Any]) -> None:
    """The URL, model and key fields for one provider. Each provider keeps its own values."""
    spec = PROVIDERS[provider]
    if provider == "auto":
        st.caption("Looks for Ollama on this machine, then an OpenAI-compatible server. Nothing leaves it.")
        return
    if provider == "none":
        return
    values["llm_base_url"] = _remembered(
        "Model URL", f"url_{provider}", _env_default(provider, "BASE_URL") or spec["url"]
    )
    st.caption(spec["url_hint"])
    values["model"] = _remembered("Model", f"model_{provider}", _env_default(provider, "MODEL") or spec["model"])
    st.caption(spec["model_hint"])
    if spec["key"]:
        values["llm_api_key"] = _remembered(
            "Model API key", f"key_{provider}", "", type="password",
            help="Kept in memory only. Never written to the report.",
        )
        if _env_default(provider, "API_KEY"):
            st.caption("Left empty, the key from VIBEKILL_LLM__API_KEY is used.")
        st.caption("A model outside this machine receives the diff. The report says so.")


def build_settings(values: dict[str, Any]) -> tuple[Settings, Path | None]:
    """Load repository policy first, then apply values selected in the form."""
    config_file: Path | None = None
    search_from: Path | None = None
    if values["mode"] == "airgapped":
        search_from = Path(values["repo_path"]).expanduser()
        config_file = find_config_file(search_from)

    overrides: dict[str, Any] = {
        "mode": values["mode"],
        "fail_on": values["fail_on"],
        "llm": {"provider": values["provider"]},
    }
    if values.get("llm_base_url"):
        overrides["llm"]["base_url"] = values["llm_base_url"]
    if values.get("model"):
        overrides["llm"]["model"] = values["model"]
    if values.get("llm_api_key"):
        overrides["llm"]["api_key"] = values["llm_api_key"]
    if values["mode"] == "github":
        link = parse_pr_url(values["pr_link"])
        overrides["github"] = {
            "repo": link.repo,
            "pr_number": link.number,
            "api_url": link.api_url,
            "from_link": True,
            "token": values.get("github_token") or None,
        }
    settings = Settings.load(config_file, search_from=search_from, **overrides)
    host = urlparse(values.get("llm_base_url") or "").hostname
    if host and values["provider"] in ("ollama", "openai", "anthropic", "bedrock") and host not in settings.allow_hosts:
        # Choosing a model host in this form is the operator's decision, so allow that host and no other.
        settings.allow_hosts = [*settings.allow_hosts, host]
    return settings, config_file


def _validate_model(values: dict[str, Any]) -> str | None:
    provider = values["provider"]
    spec = PROVIDERS[provider]
    if "url" not in spec:
        return None
    url = (values.get("llm_base_url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return f"Enter the Model URL, starting with https://. {spec['url_hint']}"
    if not (values.get("model") or "").strip():
        return f"Enter the Model. {spec['model_hint']}"
    if spec["key"] and not values.get("llm_api_key") and not _env_default(provider, "API_KEY"):
        return f"Enter the Model API key for {spec['label']}."
    return None


def validate_inputs(values: dict[str, Any]) -> str | None:
    if values["mode"] == "github":
        try:
            parse_pr_url(values.get("pr_link", ""))
        except PRLinkError as exc:
            return str(exc)
        return _validate_model(values)

    path = Path(values.get("repo_path", "")).expanduser()
    if not path.is_dir():
        return f"Repository path does not exist or is not a directory: {path}"
    if not (path / ".git").exists():
        return f"No .git directory found at {path}. Choose the repository root."
    if not values.get("include_uncommitted") and (
        not values.get("base") or not values.get("head")
    ):
        return "Both base and head refs are required."
    return _validate_model(values)


def input_snapshot(values: dict[str, Any]) -> str:
    """Stable, secret-free identity used to detect stale displayed results."""
    safe = {key: value for key, value in values.items() if "token" not in key and "key" not in key}
    return json.dumps(safe, sort_keys=True, default=str)


def show_header(result: ReviewResult) -> None:
    meta = result.context.meta
    scope = (
        f"{meta.root} · PR #{meta.pr_number} · {meta.base_ref} → {meta.head_ref}"
        if meta.pr_number
        else f"{meta.root} · {meta.base_ref} → {meta.head_ref}"
    )
    st.subheader(meta.title or "Code review")
    st.caption(f"{scope} · {len(result.context.files)} file(s) · {result.duration_s:.1f}s")
    st.caption(result.policy.get("model", {}).get("line", "Model: none, no data left this machine"))
    for warning in result.warnings:
        st.warning(_plain(warning))


VERDICT_COLORS = {"request_changes": "red", "comment": "orange", "approve": "green"}
ACTION_COLORS = {"fix": "red", "look": "orange", "call": "blue", "let_go": "gray"}


def _plain(text: object) -> str:
    """Show text from the PR or the model as text, not markdown.

    Without this, a crafted finding could add an image whose web address the browser
    fetches as soon as the review is opened.
    """
    out = str(text)
    for ch in "\\`*_{}[]()#+!|<>~$":
        out = out.replace(ch, "\\" + ch)
    return out


def show_review(result: ReviewResult) -> None:
    steps = review_view(result)

    checks = steps["checks"]
    st.markdown("### 1. Automatic checks")
    st.caption(CHECKS_INTRO)
    st.dataframe(
        [{"Check": t["label"], "Looks for": t["looks_for"], "Result": status_text(t)} for t in checks["tools"]],
        hide_index=True,
        use_container_width=True,
    )
    _step_verdict("Automatic checks", checks)
    _cards(checks["cards"])

    ai = steps["ai"]
    st.markdown("### 2. AI review")
    st.caption(f"{ai['model_line']}. AI findings must quote a real line from the change, or they are dropped.")
    if ai["ran"]:
        st.dataframe(
            [{"Reviewer": a["label"], "Result": status_text(a)} for a in ai["agents"]],
            hide_index=True,
            use_container_width=True,
        )
        _step_verdict("AI review", ai)
        _cards(ai["cards"])
    else:
        if result.policy.get("model", {}).get("reason") or any(a["status"] == "failed" for a in ai["agents"]):
            st.error(_plain(ai["not_run_reason"]))
        else:
            st.info(_plain(ai["not_run_reason"]))

    overall = steps["overall"]
    st.markdown("### 3. Overall verdict")
    color = VERDICT_COLORS[overall["verdict"]]
    st.markdown(f"#### :{color}[{overall['verdict_label']}]")
    st.write(f"{overall['reason']} Changes are requested at: {result.policy.get('fail_on', 'blocker')}.")
    for caveat in overall["caveats"]:
        st.warning(_plain(caveat))
    counts = result.counts()
    st.caption(
        f"{counts['blocker']} blocker, {counts['major']} major, {counts['minor']} minor, {counts['info']} info · "
        f"{result.dropped_unverified} AI finding(s) dropped because their quote didn't match · "
        f"{result.deduped} duplicate(s) merged"
    )


def _step_verdict(name: str, section: dict) -> None:
    color = VERDICT_COLORS[section["verdict"]]
    st.markdown(f"**{name}: :{color}[{section['verdict_label']}]** · {section['summary']}")


def _cards(cards) -> None:
    for c in cards:
        where = f" · {c.path}{':' + str(c.line) if c.line else ''}" if c.path else ""
        with st.expander(f"{c.action_label} · {c.title}{where}", expanded=c.action in ("fix", "look")):
            st.markdown(f"**:{ACTION_COLORS[c.action]}[{c.action_label}]**")
            st.markdown(f"**What it means:** {_plain(c.what)}")
            if c.evidence:
                st.code(c.evidence, language=None)
            if c.suggestion:
                st.markdown(f"**Suggested fix:** {_plain(c.suggestion)}")
            st.markdown(f"**Fine to let go if** {_plain(c.let_go_if)}")
            st.caption(_plain(f"Found by {c.found_by}." + (f" {c.trust}" if c.trust else "")))
            if c.detail:
                st.caption(_plain(f"Technical detail: {c.detail}"))


MAX_EMBED_CHARS = 1_500_000  # browsers refuse very large data: URLs


def show_report(result: ReviewResult) -> None:
    """The full HTML report, including "What changed and why" with its Info buttons.

    Shown as a data: URL so the page gets its own origin and cannot touch this app.
    """
    page = render_html(result, scope_only=True)
    if len(page) > MAX_EMBED_CHARS:
        st.info("This report is too large to show here. Download the HTML file from the Download tab.")
        return
    encoded = base64.b64encode(page.encode("utf-8")).decode("ascii")
    st.iframe(f"data:text/html;base64,{encoded}", height=900)


def show_downloads(result: ReviewResult) -> None:
    st.write("Download a self-contained report. The HTML file works without internet access.")
    columns = st.columns(5)
    downloads = [
        ("HTML", render_html(result), "review.html", "text/html"),
        ("PR comment", render_pr_comment(result), "review.comment.md", "text/markdown"),
        ("Markdown", render_markdown(result), "review.md", "text/markdown"),
        ("JSON", render_json(result), "review.json", "application/json"),
        ("SARIF", render_sarif(result), "review.sarif", "application/sarif+json"),
    ]
    for column, (label, data, filename, mime) in zip(columns, downloads, strict=True):
        column.download_button(label, data=data, file_name=filename, mime=mime, use_container_width=True)


def main() -> None:
    submitted, values = review_form()
    st.title("Kills the vibe before your diff kills production")
    if values["mode"] == "airgapped":
        st.caption("Review a local Git diff. Local mode blocks public egress by default.")
    else:
        st.caption(
            "Paste a pull request link. Code is sent only to the model you choose, if any."
        )

    if submitted:
        error = validate_inputs(values)
        if error:
            st.error(error)
        else:
            try:
                settings, config_file = build_settings(values)
                with st.status("Fetching and analyzing the diff…", expanded=True) as status:
                    st.write(
                        f"Provider: {settings.llm.provider} · "
                        f"Policy: {config_file or 'defaults and environment'}"
                    )
                    run = run_review(
                        settings,
                        repo_path=values.get("repo_path", "."),
                        base=values.get("base", "HEAD~1"),
                        head=values.get("head", "HEAD"),
                        include_uncommitted=values.get("include_uncommitted", False),
                        write=False,
                        pr_title=values.get("pr_title") or None,
                        pr_body=values.get("pr_body") or None,
                    )
                    status.update(label="Review complete", state="complete")
                st.session_state.review_result = run.result
                st.session_state.review_input = input_snapshot(values)
            except SourceError as exc:
                st.error(f"Could not read the diff: {exc}")
            except Exception as exc:  # noqa: BLE001 - user-facing process boundary
                st.error(f"Review failed: {type(exc).__name__}: {exc}")

    result: ReviewResult | None = st.session_state.get("review_result")
    if result is None:
        st.info("Complete the three steps in the sidebar, then select **Run review**.")
        return

    if st.session_state.get("review_input") != input_snapshot(values):
        st.warning("Inputs changed after this review. Run it again before relying on these results.")

    show_header(result)
    review, report, downloads = st.tabs(["Review", "What changed and why", "Download"])
    with review:
        show_review(result)
    with report:
        show_report(result)
    with downloads:
        show_downloads(result)


if __name__ == "__main__":
    main()
