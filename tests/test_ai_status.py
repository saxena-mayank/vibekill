"""The AI section never contradicts the model line, and says why the AI did not run."""
from __future__ import annotations

import logging

import httpx
import pytest

from repos import over_reach_repo
from vibekill.airgap import engage
from vibekill.llm import LLMClient, build_client
from vibekill.models import AgentResult
from vibekill.pipeline import run_review
from vibekill.report import render_markdown
from vibekill.report.guidance import review_view
from vibekill.settings import LLMSettings, Settings

AZURE = "https://res.openai.azure.com/openai/v1"


def azure(**kw) -> LLMSettings:
    return LLMSettings(provider="openai", base_url=AZURE, model="gpt-6.1-sol", api_key="k", **kw)


def network(monkeypatch, handler):
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))


# --------------------------------------------------------------------------- #
# The client remembers why it has no model
# --------------------------------------------------------------------------- #
def test_a_probe_that_times_out_is_explained(monkeypatch):
    def slow(request):
        raise httpx.ReadTimeout("timed out", request=request)

    network(monkeypatch, slow)
    client = build_client(azure())
    assert not client.available
    assert "res.openai.azure.com" in client.reason and "timed out" in client.reason


def test_a_probe_that_gets_a_server_error_is_explained(monkeypatch):
    network(monkeypatch, lambda r: httpx.Response(503, text="busy"))
    client = build_client(azure())
    assert not client.available and "503" in client.reason


def test_a_refused_host_is_explained():
    guard = engage(["127.0.0.1"])
    try:
        client = build_client(azure())
    finally:
        guard.release()
    assert not client.available and "allow_hosts" in client.reason


def test_choosing_no_model_has_no_reason_to_explain():
    assert build_client(LLMSettings(provider="none")).reason == ""


def test_the_probe_waits_long_enough_for_a_distant_gateway(monkeypatch):
    seen = {}
    real = httpx.Client

    def capture(*a, **k):
        seen["timeout"] = k.get("timeout")
        return real(*a, transport=httpx.MockTransport(lambda r: httpx.Response(401)), **k)

    monkeypatch.setattr(httpx, "Client", capture)
    assert build_client(azure()).available  # 401 without a key means the endpoint is there
    assert seen["timeout"] >= 15


# --------------------------------------------------------------------------- #
# The disclosure says what really happened
# --------------------------------------------------------------------------- #
def test_a_model_that_was_chosen_but_not_used_says_nothing_was_sent():
    client = LLMClient(settings=azure(), provider="none", reason="no answer from res.openai.azure.com (timed out)")
    d = client.disclosure()
    assert d["mode"] == "none"
    assert d["line"] == "Model: none (gpt-6.1-sol at res.openai.azure.com did not answer), no data left this machine"


def test_disclosure_after_a_successful_call_still_says_the_diff_was_sent():
    assert LLMClient(settings=azure(), provider="openai").disclosure()["line"].endswith("diff sent")


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #
def _review(tmp_path, monkeypatch, client: LLMClient):
    monkeypatch.setattr("vibekill.pipeline.build_client", lambda llm: client)
    settings = Settings.load(llm={"provider": "openai", "base_url": AZURE, "model": "gpt-6.1-sol"},
                             allow_hosts=["127.0.0.1", "res.openai.azure.com"], tools={"enabled": False})
    return run_review(settings, repo_path=over_reach_repo(tmp_path), base="HEAD~1", write=False,
                      pr_title="Add users").result


def test_when_the_model_did_not_answer_the_report_says_why_and_not_to_choose_one(tmp_path, monkeypatch):
    client = LLMClient(settings=azure(), provider="none", reason="no answer from res.openai.azure.com (timed out after 15s)")
    result = _review(tmp_path, monkeypatch, client)
    ai = review_view(result)["ai"]
    assert not ai["ran"]
    assert ai["model_line"].startswith("Model: none (gpt-6.1-sol at res.openai.azure.com did not answer)")
    assert "timed out after 15s" in ai["not_run_reason"]
    assert "Choose a model" not in ai["not_run_reason"]
    text = render_markdown(result)
    assert "timed out after 15s" in text and "diff sent" not in text


def test_when_no_model_was_chosen_the_report_says_how_to_add_one(tmp_path):
    from repos import over_reach_result

    ai = review_view(over_reach_result(tmp_path))["ai"]
    assert "Choose a model" in ai["not_run_reason"]


@pytest.mark.parametrize("error", ["model call failed: HTTP 429: Rate limit exceeded",
                                   "model call failed: HTTP 400: Unsupported value: 'temperature'"])
def test_when_every_reviewer_failed_the_reason_is_shown_once_in_plain_words(tmp_path, error):
    from repos import over_reach_result

    result = over_reach_result(tmp_path)
    result.policy["model"] = {"mode": "external", "line": "Model: external (res.openai.azure.com, m), diff sent"}
    result.agent_results = [AgentResult(name=n, error=error) for n in ("security", "quality", "testing", "complexity")]
    ai = review_view(result)["ai"]
    assert not ai["ran"]
    assert ai["not_run_reason"] == f"Every AI reviewer failed with the same error: {error}"


def test_when_some_reviewers_failed_the_ai_section_still_shows_the_others(tmp_path):
    from repos import over_reach_result

    result = over_reach_result(tmp_path)
    result.policy["model"] = {"mode": "external", "line": "Model: external (h, m), diff sent"}
    result.agent_results = [AgentResult(name="security", error="model call failed: HTTP 429"),
                            AgentResult(name="quality", summary="ok")]
    ai = review_view(result)["ai"]
    assert ai["ran"] and ai["not_run_reason"] == ""


def test_the_reason_is_also_written_to_the_log(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    client = LLMClient(settings=azure(), provider="none", reason="no answer from res.openai.azure.com (timed out after 15s)")
    _review(tmp_path, monkeypatch, client)
    assert "timed out after 15s" in caplog.text
