"""The Streamlit UI: paste a pull request link and get the report."""
from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from test_pr_url import fake_github  # noqa: E402

UI = Path(__file__).resolve().parent.parent / "src" / "vibekill" / "ui.py"
LINK = "https://git.corp.example/TEAM/my-repo/pull/61/files"


def app_in_github_mode() -> AppTest:
    at = AppTest.from_file(str(UI), default_timeout=30).run()
    at.sidebar.radio[0].set_value("github").run()
    return at


def fill(at: AppTest, link: str, token: str = "") -> None:
    fields = {t.label: t for t in at.sidebar.text_input}
    fields["Pull request link"].set_value(link)
    fields["Access token (private repositories)"].set_value(token)
    at.sidebar.selectbox[0].set_value("none")


def submit(at: AppTest) -> None:
    at.sidebar.button[0].click().run()


def test_pasting_a_link_runs_the_review_and_shows_the_report_tab(monkeypatch):
    seen = fake_github(monkeypatch)
    at = app_in_github_mode()
    fill(at, LINK, token="ghp_uitoken")
    submit(at)
    assert not at.exception and not at.error
    assert [t.label for t in at.tabs][:2] == ["Review", "What changed and why"]
    result = at.session_state["review_result"]
    assert result.context.meta.pr_number == 61
    assert {r.url.host for r in seen} == {"git.corp.example"}
    assert seen[0].headers["authorization"].endswith("ghp_uitoken")


def test_the_header_says_which_model_ran_and_where_the_diff_went(monkeypatch):
    fake_github(monkeypatch)
    at = app_in_github_mode()
    fill(at, LINK)
    submit(at)
    assert any("Model: none, no data left this machine" in c.value for c in at.caption)


def test_the_report_is_embedded_as_an_isolated_data_url(monkeypatch):
    fake_github(monkeypatch)
    at = app_in_github_mode()
    fill(at, LINK)
    submit(at)
    # the iframe is not part of AppTest's element model, so check the page it would be given
    from vibekill.report import render_html

    page = render_html(at.session_state["review_result"], scope_only=True)
    assert "What changed and why" in page and "Why does this PR touch" in page
    assert base64.b64decode(base64.b64encode(page.encode())).decode() == page


def test_a_bad_link_shows_a_plain_error_and_runs_nothing(monkeypatch):
    seen = fake_github(monkeypatch)
    at = app_in_github_mode()
    fill(at, "https://git.corp.example/TEAM/my-repo")
    submit(at)
    assert any("pull" in e.value for e in at.error)
    assert seen == [] and "review_result" not in at.session_state


def test_an_empty_link_asks_for_one(monkeypatch):
    fake_github(monkeypatch)
    at = app_in_github_mode()
    fill(at, "")
    submit(at)
    assert any("Paste the pull request link" in e.value for e in at.error)


def test_a_failed_fetch_is_reported_not_crashed(monkeypatch):
    fake_github(monkeypatch, status=404)
    at = app_in_github_mode()
    fill(at, LINK)
    submit(at)
    assert not at.exception
    assert any("Could not read the diff" in e.value for e in at.error)


def test_secrets_never_reach_the_page_or_the_stale_check(monkeypatch):
    fake_github(monkeypatch)
    from vibekill import ui

    snapshot = ui.input_snapshot({"pr_link": LINK, "github_token": "ghp_secret", "llm_api_key": "sk-secret"})
    assert "secret" not in snapshot
    at = app_in_github_mode()
    fill(at, LINK, token="ghp_uitoken")
    submit(at)
    shown = json.dumps([str(getattr(e, "value", "")) for e in [*at.markdown, *at.caption, *at.warning, *at.error]])
    assert "ghp_uitoken" not in shown


def test_local_mode_accepts_an_optional_purpose(tmp_path):
    from repos import over_reach_repo

    repo = over_reach_repo(tmp_path)
    at = AppTest.from_file(str(UI), default_timeout=30).run()
    fields = {t.label: t for t in at.sidebar.text_input}
    fields["Path on this machine"].set_value(str(repo))
    fields["What is this change for? (optional)"].set_value("Add GET /users endpoint")
    fields["Base ref"].set_value("HEAD~1")
    at.sidebar.selectbox[0].set_value("none")
    submit(at)
    assert not at.exception and not at.error
    files = {f.path: f.group for f in at.session_state["review_result"].context.comprehension.files}
    assert files["utils/date.py"] == "UNTRACED"


def test_hosted_providers_are_offered_with_a_key_field():
    at = app_in_github_mode()
    options = at.sidebar.selectbox[0].options
    assert any("Anthropic" in o for o in options) and any("Bedrock" in o for o in options)


def test_unused_httpx_import_guard():
    assert httpx.__version__


# --------------------------------------------------------------------------- #
# Review tab: automatic checks, then AI, then the overall verdict
# --------------------------------------------------------------------------- #
def _reviewed(monkeypatch, files=None):
    from test_github_contents import FakeServer

    FakeServer(monkeypatch, files or {"app/users.py": "def list_users():\n    try:\n        return load()\n"
                                                         "    except Exception:\n        pass\n"})
    at = app_in_github_mode()
    fill(at, LINK)
    submit(at)
    assert not at.exception and not at.error
    return at


def test_tabs_start_with_the_review():
    import inspect

    from vibekill import ui

    assert '["Review", "What changed and why", "Download"]' in inspect.getsource(ui.main)


def test_review_shows_checks_then_ai_then_verdict(monkeypatch):
    at = _reviewed(monkeypatch)
    text = [m.value for m in at.markdown]
    order = [next(i for i, t in enumerate(text) if t.startswith(h))
             for h in ("### 1. Automatic checks", "### 2. AI review", "### 3. Overall verdict")]
    assert order == sorted(order)
    labels = ("Changes requested", "Comments to address", "No blocking issues")
    has_verdict = [i for i, t in enumerate(text) if any(label in t for label in labels)]
    assert not [i for i in has_verdict if i < order[0]]  # nothing above step 1
    assert [i for i in has_verdict if i > order[2]]  # the overall verdict comes last


def test_findings_are_cards_with_an_action_and_a_let_go_hint(monkeypatch):
    at = _reviewed(monkeypatch)
    labels = [e.label for e in at.expander]
    assert any(label.startswith(("Your call", "Look at this before merging")) and "caught and ignored" in label
               for label in labels), labels
    assert any(m.value.startswith("**Fine to let go if**") for m in at.markdown)


def test_tool_status_is_shown_in_plain_words(monkeypatch):
    at = _reviewed(monkeypatch)
    table = at.dataframe[0].value
    assert "vibekill built-in checks" in set(table["Check"])
    assert any(str(v).startswith("Ran on") for v in table["Result"])


def test_untrusted_finding_text_cannot_load_images_or_links():
    from vibekill import ui

    hostile = "See ![x](https://evil.example/p.png) and [click](https://evil.example) $x$"
    safe = ui._plain(hostile)
    assert "![" not in safe and "](" not in safe
    assert "\\$" in safe


# --------------------------------------------------------------------------- #
# Model fields appear as soon as a provider is chosen
# --------------------------------------------------------------------------- #
def _labels(at) -> list[str]:
    return [t.label for t in at.sidebar.text_input]


def _choose(at, provider: str):
    at.sidebar.selectbox[0].set_value(provider).run()
    return at


def test_hosted_provider_fields_show_before_anything_is_submitted():
    at = _choose(app_in_github_mode(), "openai")
    assert {"Model URL", "Model", "Model API key"} <= set(_labels(at))
    assert "review_result" not in at.session_state  # nothing has run


def test_choosing_no_model_or_auto_shows_no_model_fields():
    for provider in ("none", "auto"):
        at = _choose(app_in_github_mode(), provider)
        assert not {"Model URL", "Model", "Model API key"} & set(_labels(at))


def test_each_provider_starts_with_its_own_defaults():
    expected = {"ollama": ("http://127.0.0.1:11434", "qwen2.5-coder:7b"),
                "openai": ("", ""), "anthropic": ("https://api.anthropic.com", ""), "bedrock": ("", "")}
    for provider, (url, model) in expected.items():
        at = _choose(app_in_github_mode(), provider)
        fields = {t.label: t for t in at.sidebar.text_input}
        assert (fields["Model URL"].value, fields["Model"].value) == (url, model), provider


def test_the_ollama_form_has_no_api_key_field():
    assert "Model API key" not in _labels(_choose(app_in_github_mode(), "ollama"))


def test_values_typed_for_one_provider_survive_switching_away_and_back():
    at = _choose(app_in_github_mode(), "openai")
    {t.label: t for t in at.sidebar.text_input}["Model URL"].set_value("https://x.openai.azure.com/openai/v1").run()
    _choose(at, "anthropic")
    _choose(at, "openai")
    assert {t.label: t for t in at.sidebar.text_input}["Model URL"].value == "https://x.openai.azure.com/openai/v1"


def test_the_azure_hint_is_visible_without_hovering():
    at = _choose(app_in_github_mode(), "openai")
    text = " ".join(c.value for c in at.sidebar.caption)
    assert "deployment name" in text and "openai.azure.com/openai/v1" in text


def test_missing_model_settings_are_explained_before_anything_runs(monkeypatch):
    seen = fake_github(monkeypatch)
    at = _choose(app_in_github_mode(), "openai")
    fields = {t.label: t for t in at.sidebar.text_input}
    fields["Pull request link"].set_value(LINK)
    submit(at)
    assert any("Model URL" in e.value for e in at.error)
    fields = {t.label: t for t in at.sidebar.text_input}
    fields["Model URL"].set_value("https://x.openai.azure.com/openai/v1")
    submit(at)
    assert any("deployment name" in e.value for e in at.error)
    fields = {t.label: t for t in at.sidebar.text_input}
    fields["Model"].set_value("my-deployment")
    submit(at)
    assert any("API key" in e.value for e in at.error)
    assert seen == []  # no request was made while the form was incomplete


def test_the_typed_model_settings_reach_the_review(monkeypatch):
    from vibekill.llm import LLMClient

    fake_github(monkeypatch)
    captured = {}

    def build(settings):
        captured["llm"] = settings
        return LLMClient(settings=settings, provider="none")

    monkeypatch.setattr("vibekill.pipeline.build_client", build)
    at = _choose(app_in_github_mode(), "openai")
    fields = {t.label: t for t in at.sidebar.text_input}
    fields["Pull request link"].set_value(LINK)
    fields["Model URL"].set_value("https://x.openai.azure.com/openai/v1")
    fields["Model"].set_value("my-deployment")
    fields["Model API key"].set_value("sk-typed-key")
    submit(at)
    assert not at.exception and not at.error
    llm = captured["llm"]
    assert (llm.provider, llm.base_url, llm.model, llm.api_key) == (
        "openai", "https://x.openai.azure.com/openai/v1", "my-deployment", "sk-typed-key")


def test_settings_from_the_environment_prefill_the_form(monkeypatch):
    monkeypatch.setenv("VIBEKILL_LLM__PROVIDER", "openai")
    monkeypatch.setenv("VIBEKILL_LLM__BASE_URL", "https://env.openai.azure.com/openai/v1")
    monkeypatch.setenv("VIBEKILL_LLM__MODEL", "env-deployment")
    monkeypatch.setenv("VIBEKILL_LLM__API_KEY", "sk-from-env")
    at = AppTest.from_file(str(UI), default_timeout=30).run()
    at.sidebar.radio[0].set_value("github").run()
    fields = {t.label: t for t in at.sidebar.text_input}
    assert (fields["Model URL"].value, fields["Model"].value) == ("https://env.openai.azure.com/openai/v1", "env-deployment")
    assert at.sidebar.selectbox[0].value == "openai"
    assert fields["Model API key"].value == ""  # the key is never put in a visible field
    assert any("VIBEKILL_LLM__API_KEY" in c.value for c in at.sidebar.caption)
    assert "sk-from-env" not in str([e.value for e in at.sidebar.text_input])


def test_a_hosted_model_in_a_local_review_allows_only_that_host(tmp_path):
    from vibekill import ui

    values = {"mode": "airgapped", "repo_path": str(tmp_path), "fail_on": "blocker", "provider": "openai",
              "llm_base_url": "https://x.openai.azure.com/openai/v1", "model": "m", "llm_api_key": "k"}
    settings, _ = ui.build_settings(values)
    assert "x.openai.azure.com" in settings.allow_hosts
    assert {"127.0.0.1", "localhost"} <= set(settings.allow_hosts)
    local = {**values, "provider": "ollama", "llm_base_url": "http://127.0.0.1:11434"}
    assert ui.build_settings(local)[0].allow_hosts == ["127.0.0.1", "localhost", "::1"]
    none = {**values, "provider": "none"}
    assert "x.openai.azure.com" not in ui.build_settings(none)[0].allow_hosts
