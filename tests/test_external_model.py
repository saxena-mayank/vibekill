"""External model hosts: adapters, the disclosure line, and who is allowed to turn them on."""
from __future__ import annotations

import json
import logging

import httpx
import pytest

from repos import git, over_reach_repo
from vibekill.airgap import engage
from vibekill.llm import LLMClient, LLMError, build_client
from vibekill.pipeline import run_review
from vibekill.report import render_markdown
from vibekill.report.renderer import render_html
from vibekill.report.scope_report import render_pr_comment
from vibekill.settings import LLMSettings, Settings

KEY = "sk-secret-123456"


class Recorder:
    """Stands in for the network: records requests and answers from a function."""

    def __init__(self, monkeypatch, answer):
        self.requests: list[httpx.Request] = []
        real = httpx.Client

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return answer(request)

        monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))

    @property
    def hosts(self) -> list[str]:
        return [r.url.host for r in self.requests]


def chat_ok(text='{"files": []}'):
    return lambda request: httpx.Response(
        200, json={"choices": [{"message": {"content": text}}]}
    )


def client_for(provider: str, base_url: str, **extra) -> LLMClient:
    return LLMClient(settings=LLMSettings(provider=provider, base_url=base_url, api_key=KEY, model="m1", **extra),
                     provider=provider)


# --------------------------------------------------------------------------- #
# OpenAI-compatible hosts: OpenAI, Azure OpenAI, Gemini, a Llama proxy
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ("http://127.0.0.1:8080", "http://127.0.0.1:8080/v1/chat/completions"),  # unchanged behaviour
        ("https://api.openai.com/v1", "https://api.openai.com/v1/chat/completions"),
        ("https://res.openai.azure.com/openai/v1/", "https://res.openai.azure.com/openai/v1/chat/completions"),
        ("https://generativelanguage.googleapis.com/v1beta/openai/",
         "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"),
        ("https://llm-proxy.corp.example/llama", "https://llm-proxy.corp.example/llama/chat/completions"),
    ],
)
def test_openai_compatible_urls(monkeypatch, base, expected):
    net = Recorder(monkeypatch, chat_ok("hi"))
    assert client_for("openai", base).chat("sys", "user") == "hi"
    request = net.requests[0]
    assert str(request.url) == expected
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body["model"] == "m1" and body["messages"][0] == {"role": "system", "content": "sys"}


def test_openai_liveness_probe_follows_the_same_path_rule(monkeypatch):
    net = Recorder(monkeypatch, lambda r: httpx.Response(200, json={}))
    build_client(LLMSettings(provider="openai", base_url="https://api.openai.com/v1"))
    assert str(net.requests[0].url) == "https://api.openai.com/v1/models"


# --------------------------------------------------------------------------- #
# Anthropic and Bedrock
# --------------------------------------------------------------------------- #
def test_anthropic_request_and_reply(monkeypatch):
    net = Recorder(monkeypatch, lambda r: httpx.Response(200, json={
        "content": [{"type": "text", "text": "one "}, {"type": "tool_use"}, {"type": "text", "text": "two"}]}))
    assert client_for("anthropic", "https://api.anthropic.com").chat("sys", "user") == "one two"
    request = net.requests[0]
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == KEY
    assert request.headers["anthropic-version"] == "2023-06-01"
    body = json.loads(request.content)
    assert body["system"].startswith("sys") and "JSON" in body["system"]
    assert body["messages"] == [{"role": "user", "content": "user"}]
    assert body["max_tokens"] == 2048 and body["model"] == "m1"


def test_anthropic_version_can_be_overridden(monkeypatch):
    net = Recorder(monkeypatch, lambda r: httpx.Response(200, json={"content": [{"type": "text", "text": "x"}]}))
    client_for("anthropic", "https://api.anthropic.com", api_version="2099-01-01").chat("s", "u")
    assert net.requests[0].headers["anthropic-version"] == "2099-01-01"


def test_bedrock_converse_request_and_reply(monkeypatch):
    net = Recorder(monkeypatch, lambda r: httpx.Response(200, json={
        "output": {"message": {"content": [{"text": "answer"}]}}}))
    client = client_for("bedrock", "https://bedrock-runtime.us-east-1.amazonaws.com")
    client.settings.model = "anthropic.claude-3-5-sonnet-20240620-v1:0"
    assert client.chat("sys", "user") == "answer"
    request = net.requests[0]
    assert request.url.raw_path.decode() == "/model/anthropic.claude-3-5-sonnet-20240620-v1%3A0/converse"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body["system"] == [{"text": "sys"}]
    assert body["messages"] == [{"role": "user", "content": [{"text": "user"}]}]
    assert body["inferenceConfig"]["maxTokens"] == 2048


@pytest.mark.parametrize("provider", ["anthropic", "bedrock", "openai"])
def test_unexpected_reply_shapes_raise_llm_error(monkeypatch, provider):
    Recorder(monkeypatch, lambda r: httpx.Response(200, json={"surprise": True}))
    with pytest.raises(LLMError):
        client_for(provider, "https://host.example/v1").chat("s", "u")


@pytest.mark.parametrize("provider", ["anthropic", "bedrock", "openai"])
def test_errors_never_contain_the_key(monkeypatch, provider):
    Recorder(monkeypatch, lambda r: httpx.Response(401, text=f"bad key {KEY}"))
    with pytest.raises(LLMError) as err:
        client_for(provider, "https://host.example/v1").chat("s", "u")
    assert KEY not in str(err.value)


def test_a_blocked_host_becomes_an_llm_error_not_a_crash():
    guard = engage(["127.0.0.1"])
    try:
        with pytest.raises(LLMError, match="not allowed"):
            client_for("anthropic", "https://api.anthropic.com").chat("s", "u")
    finally:
        guard.release()


def test_chat_makes_no_request_when_the_policy_refuses_the_host(monkeypatch):
    net = Recorder(monkeypatch, chat_ok())  # no sockets involved, so only our own check can stop it
    guard = engage(["127.0.0.1"])
    try:
        for provider in ("anthropic", "bedrock", "openai"):
            with pytest.raises(LLMError, match="not allowed"):
                client_for(provider, "https://api.example-llm.com").chat("s", "u")
    finally:
        guard.release()
    assert net.requests == []


def test_unreachable_or_blocked_external_hosts_give_no_model_not_a_local_one(monkeypatch):
    net = Recorder(monkeypatch, chat_ok())
    guard = engage(["127.0.0.1"])
    try:
        for provider in ("anthropic", "bedrock", "openai"):
            client = build_client(LLMSettings(provider=provider, base_url="https://api.example-llm.com", api_key=KEY))
            assert not client.available
    finally:
        guard.release()
    assert "127.0.0.1" not in net.hosts and "localhost" not in net.hosts


def test_allowlisted_external_host_is_available_without_a_probe(monkeypatch):
    net = Recorder(monkeypatch, chat_ok())
    guard = engage(["127.0.0.1", "api.anthropic.com"])
    try:
        assert build_client(LLMSettings(provider="anthropic", base_url="https://api.anthropic.com")).available
    finally:
        guard.release()
    assert net.requests == []


def test_new_providers_validate():
    assert Settings.load(llm={"provider": "anthropic"}).llm.provider == "anthropic"
    assert Settings.load(llm={"provider": "bedrock"}).llm.provider == "bedrock"


# --------------------------------------------------------------------------- #
# Disclosure
# --------------------------------------------------------------------------- #
def test_disclosure_for_none_local_and_external():
    none = LLMClient(settings=LLMSettings(), provider="none").disclosure()
    assert none == {"mode": "none", "host": "", "model": "", "line": "Model: none, no data left this machine", "reason": ""}
    local = client_for("ollama", "http://127.0.0.1:11434").disclosure()
    assert local["mode"] == "local"
    assert local["line"] == "Model: local (m1), no data left this machine"
    assert client_for("ollama", "http://localhost:11434").disclosure()["mode"] == "local"
    ext = client_for("anthropic", "https://api.example.com").disclosure()
    assert ext["mode"] == "external" and ext["host"] == "api.example.com"
    assert ext["line"] == "Model: external (api.example.com, m1), diff sent"


def test_a_lan_address_is_external_not_local():
    assert client_for("openai", "http://10.1.2.3:8080").disclosure()["mode"] == "external"


# --------------------------------------------------------------------------- #
# End to end: who may turn external mode on
# --------------------------------------------------------------------------- #
def external_settings(**extra) -> dict:
    return {
        "llm": {"provider": "openai", "base_url": "https://llm.corp.example/v1", "api_key": KEY, "model": "big"},
        "allow_hosts": ["127.0.0.1", "llm.corp.example"],
        "tools": {"enabled": False},
        **extra,
    }


EXTERNAL_TOML = (
    'allow_hosts = ["127.0.0.1", "llm.corp.example"]\n'
    "[llm]\n"
    'provider = "openai"\n'
    'base_url = "https://llm.corp.example/v1"\n'
    'api_key = "' + KEY + '"\n'
    'model = "big"\n'
)


def repo_with_config(tmp_path, base_toml: str | None, head_toml: str):
    repo = over_reach_repo(tmp_path)
    # Rewind to make the config part of a base commit and a PR commit.
    if base_toml is not None:
        (repo / "vibekill.toml").write_text(base_toml)
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "add config on base")
    git(repo, "branch", "trusted-base")
    (repo / "vibekill.toml").write_text(head_toml)
    (repo / "app" / "api" / "users.py").write_text("def list_users():\n    return []\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "pr")
    return repo


def answer(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={})
    return httpx.Response(200, json={"choices": [{"message": {"content": '{"files": []}'}}]})


def review(repo, monkeypatch, **load):
    net = Recorder(monkeypatch, answer)
    settings = Settings.load(search_from=repo, trusted_ref="trusted-base", **load)
    return run_review(settings, repo_path=repo, base="trusted-base", write=False, pr_title="Add users"), net


def test_a_pr_that_edits_vibekill_toml_to_enable_external_mode_is_ignored(tmp_path, monkeypatch):
    repo = repo_with_config(tmp_path, base_toml=None, head_toml=EXTERNAL_TOML)
    run, net = review(repo, monkeypatch, llm={"provider": "none"})
    assert run.result.policy["model"]["mode"] == "none"
    assert "llm.corp.example" not in net.hosts
    assert any("ignored" in w and "base_url" in w for w in run.result.warnings)


def test_a_pr_cannot_redirect_a_model_the_base_branch_already_allows(tmp_path, monkeypatch):
    evil = EXTERNAL_TOML.replace("llm.corp.example", "evil.example.com")
    repo = repo_with_config(tmp_path, base_toml=EXTERNAL_TOML, head_toml=evil)
    run, net = review(repo, monkeypatch)
    assert set(net.hosts) == {"llm.corp.example"}
    assert run.result.policy["model"]["host"] == "llm.corp.example"


def test_the_base_branch_can_enable_external_mode_and_the_report_says_so(tmp_path, monkeypatch):
    repo = repo_with_config(tmp_path, base_toml=EXTERNAL_TOML, head_toml=EXTERNAL_TOML)
    run, net = review(repo, monkeypatch)
    line = "Model: external (llm.corp.example, big), diff sent"
    assert run.result.policy["model"]["mode"] == "external"
    assert set(net.hosts) == {"llm.corp.example"}
    assert line in render_markdown(run.result)
    assert line in render_html(run.result)
    assert line in render_pr_comment(run.result)
    assert run.result.to_dict()["policy"]["model"]["line"] == line
    assert run.result.airgapped is False


def test_environment_variables_from_the_ci_admin_enable_it(tmp_path, monkeypatch):
    repo = repo_with_config(tmp_path, base_toml=None, head_toml="")
    monkeypatch.setenv("VIBEKILL_ALLOW_HOSTS", '["127.0.0.1", "llm.corp.example"]')
    monkeypatch.setenv("VIBEKILL_LLM__PROVIDER", "openai")
    monkeypatch.setenv("VIBEKILL_LLM__BASE_URL", "https://llm.corp.example/v1")
    run, _ = review(repo, monkeypatch)
    assert run.result.policy["model"]["mode"] == "external"


def test_an_admin_policy_file_outside_the_repo_wins_over_base_and_head(tmp_path, monkeypatch):
    admin = tmp_path / "policy.toml"
    admin.write_text('allow_hosts = ["127.0.0.1", "admin.example"]\n[llm]\nbase_url = "https://admin.example/v1"\n')
    monkeypatch.setenv("VIBEKILL_ADMIN_CONFIG", str(admin))
    repo = repo_with_config(tmp_path, base_toml=EXTERNAL_TOML, head_toml=EXTERNAL_TOML)
    settings = Settings.load(search_from=repo, trusted_ref="trusted-base")
    assert settings.llm.base_url == "https://admin.example/v1"
    assert settings.allow_hosts == ["127.0.0.1", "admin.example"]
    assert settings.llm.provider == "openai"  # not a policy key the admin file set; from the repo


def test_an_unreadable_admin_policy_file_is_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBEKILL_ADMIN_CONFIG", str(tmp_path / "missing.toml"))
    settings = Settings.load(search_from=tmp_path)
    assert any("VIBEKILL_ADMIN_CONFIG" in w for w in settings.config_warnings)


def test_a_host_that_is_not_allowlisted_sends_nothing_and_says_so(tmp_path, monkeypatch):
    repo = repo_with_config(tmp_path, base_toml=None, head_toml="")
    net = Recorder(monkeypatch, answer)
    settings = Settings.load(
        search_from=repo,
        llm={"provider": "anthropic", "base_url": "https://api.anthropic.com", "api_key": KEY},
        tools={"enabled": False},
    )
    run = run_review(settings, repo_path=repo, base="trusted-base", write=False, pr_title="Add users")
    assert run.result.policy["model"]["mode"] == "none"
    assert net.requests == []
    assert any("api.anthropic.com" in w and "allow_hosts" in w for w in run.result.warnings)


def test_the_api_key_never_appears_in_any_output(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    repo = repo_with_config(tmp_path, base_toml=EXTERNAL_TOML, head_toml=EXTERNAL_TOML)
    run, _ = review(repo, monkeypatch)
    outputs = [
        json.dumps(run.result.to_dict()), render_markdown(run.result), render_html(run.result),
        render_pr_comment(run.result), caplog.text, "\n".join(run.result.warnings),
    ]
    assert all(KEY not in text for text in outputs)
    assert KEY not in repr(run.result.policy)


# --------------------------------------------------------------------------- #
# Rejected requests (HTTP 400)
# --------------------------------------------------------------------------- #
def azure_error(message: str, param: str | None = None, code: str = "unsupported_parameter") -> httpx.Response:
    return httpx.Response(400, json={"error": {"message": message, "type": "invalid_request_error",
                                               "param": param, "code": code}})


def ok_reply() -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": "fine"}}]})


def test_a_400_error_carries_the_servers_reason(monkeypatch):
    Recorder(monkeypatch, lambda r: azure_error("The prompt was blocked by the content filter.", None, "content_filter"))
    with pytest.raises(LLMError) as err:
        client_for("openai", "https://res.openai.azure.com/openai/v1").chat("s", "u")
    assert "400" in str(err.value) and "blocked by the content filter" in str(err.value)


def test_error_text_from_the_server_is_scrubbed_and_shortened(monkeypatch):
    Recorder(monkeypatch, lambda r: azure_error(f"bad key {KEY} " + "x" * 2000))
    with pytest.raises(LLMError) as err:
        client_for("openai", "https://res.openai.azure.com/openai/v1").chat("s", "u")
    assert KEY not in str(err.value) and len(str(err.value)) < 600


def test_non_json_error_bodies_are_shown_briefly(monkeypatch):
    Recorder(monkeypatch, lambda r: httpx.Response(502, text="<html>Bad gateway</html>"))
    with pytest.raises(LLMError, match="502"):
        client_for("anthropic", "https://api.anthropic.com").chat("s", "u")


def test_max_tokens_is_swapped_when_the_model_refuses_it(monkeypatch):
    def answer(request):
        body = json.loads(request.content)
        if "max_tokens" in body:
            return azure_error("Unsupported parameter: 'max_tokens' is not supported with this model. "
                               "Use 'max_completion_tokens' instead.", "max_tokens")
        return ok_reply()

    net = Recorder(monkeypatch, answer)
    client = client_for("openai", "https://res.openai.azure.com/openai/v1")
    assert client.chat("s", "u") == "fine"
    sent = [json.loads(r.content) for r in net.requests]
    assert "max_tokens" in sent[0] and sent[1]["max_completion_tokens"] == 16_000 and "max_tokens" not in sent[1]
    client.chat("s", "u")  # the next call remembers, so it needs no retry
    assert len(net.requests) == 3 and "max_completion_tokens" in json.loads(net.requests[2].content)


def test_a_larger_configured_budget_is_kept_when_swapping(monkeypatch):
    def answer(request):
        body = json.loads(request.content)
        return azure_error("Unsupported parameter: 'max_tokens'", "max_tokens") if "max_tokens" in body else ok_reply()

    net = Recorder(monkeypatch, answer)
    client = client_for("openai", "https://res.openai.azure.com/openai/v1", max_output_tokens=32_000)
    client.chat("s", "u")
    assert json.loads(net.requests[-1].content)["max_completion_tokens"] == 32_000


def test_running_out_of_output_tokens_while_thinking_is_reported(monkeypatch):
    Recorder(monkeypatch, lambda r: httpx.Response(200, json={
        "choices": [{"message": {"content": ""}, "finish_reason": "length"}]}))
    with pytest.raises(LLMError, match="max_output_tokens"):
        client_for("openai", "https://res.openai.azure.com/openai/v1").chat("s", "u")


@pytest.mark.parametrize("param", ["temperature", "seed"])
def test_temperature_and_seed_are_dropped_when_refused(monkeypatch, param):
    def answer(request):
        body = json.loads(request.content)
        if param in body:
            return azure_error(f"Unsupported value: '{param}' does not support this value with this model.",
                               param, "unsupported_value")
        return ok_reply()

    net = Recorder(monkeypatch, answer)
    assert client_for("openai", "https://res.openai.azure.com/openai/v1").chat("s", "u") == "fine"
    assert param not in json.loads(net.requests[-1].content) and len(net.requests) == 2


def test_several_refused_parameters_are_handled_one_after_another(monkeypatch):
    def answer(request):
        body = json.loads(request.content)
        for p in ("max_tokens", "temperature", "seed"):
            if p in body:
                return azure_error(f"Unsupported parameter: '{p}'", p)
        return ok_reply()

    net = Recorder(monkeypatch, answer)
    assert client_for("openai", "https://res.openai.azure.com/openai/v1").chat("s", "u") == "fine"
    assert len(net.requests) == 4


def test_other_400_errors_are_not_retried_in_a_loop(monkeypatch):
    net = Recorder(monkeypatch, lambda r: azure_error("Invalid deployment.", "model", "DeploymentNotFound"))
    with pytest.raises(LLMError, match="Invalid deployment"):
        client_for("openai", "https://res.openai.azure.com/openai/v1").chat("s", "u")
    assert len(net.requests) <= 2  # chat() makes at most two attempts, with no parameter changes in between
