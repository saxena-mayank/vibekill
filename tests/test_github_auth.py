"""Which token goes to which server, and what a refusal means.

A token only works on the server that issued it, so each is sent to its own server only.
GitHub refuses a bad token outright, even for public repositories, so the messages say so.
"""
from __future__ import annotations

import httpx
import pytest

from vibekill.settings import Settings
from vibekill.sources import GitHubPRSource, SourceError, github_token

PUBLIC = "https://api.github.com"
COMPANY = "https://git.corp.example/api/v3"
ALL_VARS = ("GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GITHUB_API_URL",
            "VIBEKILL_GITHUB__TOKEN")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ALL_VARS:
        monkeypatch.delenv(name, raising=False)


def settings(api_url: str = PUBLIC, *, from_link: bool = True, token: str | None = None) -> Settings:
    return Settings(mode="github", llm={"provider": "none"},
                    github={"api_url": api_url, "repo": "a/b", "pr_number": 1, "from_link": from_link, "token": token})


# --------------------------------------------------------------------------- #
# Choosing the token
# --------------------------------------------------------------------------- #
def test_github_com_uses_github_token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "pub")
    assert github_token(settings(PUBLIC)) == ("pub", "GITHUB_TOKEN")


def test_gh_token_wins_over_github_token_like_the_gh_cli(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "a")
    monkeypatch.setenv("GH_TOKEN", "b")
    assert github_token(settings(PUBLIC)) == ("b", "GH_TOKEN")


def test_a_github_com_token_is_never_sent_to_a_server_named_in_a_link(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "pub")
    assert github_token(settings(COMPANY)) == (None, "")


def test_a_company_server_uses_the_enterprise_token(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "pub")
    monkeypatch.setenv("GH_ENTERPRISE_TOKEN", "corp")
    assert github_token(settings(COMPANY)) == ("corp", "GH_ENTERPRISE_TOKEN")
    monkeypatch.delenv("GH_ENTERPRISE_TOKEN")
    monkeypatch.setenv("GITHUB_ENTERPRISE_TOKEN", "corp2")
    assert github_token(settings(COMPANY)) == ("corp2", "GITHUB_ENTERPRISE_TOKEN")


def test_the_enterprise_token_is_never_sent_to_github_com(monkeypatch):
    monkeypatch.setenv("GH_ENTERPRISE_TOKEN", "corp")
    assert github_token(settings(PUBLIC)) == (None, "")


def test_a_server_the_operator_configured_still_gets_github_token(monkeypatch):
    # The way GitHub mode worked before links: github.api_url set in vibekill.toml or env.
    monkeypatch.setenv("GITHUB_TOKEN", "corp-from-ci")
    assert github_token(settings(COMPANY, from_link=False)) == ("corp-from-ci", "GITHUB_TOKEN")


def test_github_actions_on_an_enterprise_server_works(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "actions")
    monkeypatch.setenv("GITHUB_API_URL", "https://git.corp.example/api/v3")
    assert github_token(settings(COMPANY)) == ("actions", "GITHUB_TOKEN")
    monkeypatch.setenv("GITHUB_API_URL", "https://other.example/api/v3")
    assert github_token(settings(COMPANY)) == (None, "")


def test_a_token_typed_into_the_app_is_used_for_the_server_in_the_link(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "pub")
    assert github_token(settings(COMPANY, token="typed")) == ("typed", "the access token you entered")


def test_no_token_means_an_anonymous_request(monkeypatch):
    seen = []
    real = httpx.Client

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"base": {}, "head": {}}) if "diff" not in request.headers["accept"] \
            else httpx.Response(200, text="")

    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    monkeypatch.setenv("GITHUB_TOKEN", "pub")
    GitHubPRSource(settings(COMPANY)).fetch()
    assert seen and all("authorization" not in r.headers for r in seen)


# --------------------------------------------------------------------------- #
# What a refusal means
# --------------------------------------------------------------------------- #
def refuse(monkeypatch, status: int, message: str, headers: dict | None = None) -> str:
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(
        *a, transport=httpx.MockTransport(lambda r: httpx.Response(status, json={"message": message}, headers=headers)), **k))
    with pytest.raises(SourceError) as err:
        GitHubPRSource(settings(PUBLIC)).fetch()
    return str(err.value)


def test_a_rejected_token_says_it_is_expired_revoked_or_from_another_server(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "github_pat_secret_value_123")
    text = refuse(monkeypatch, 401, "Bad credentials")
    assert "Bad credentials" in text and "GITHUB_TOKEN" in text
    assert "expired" in text and "revoked" in text and "different server" in text
    assert "public" in text  # a bad token blocks even public repositories
    assert "github_pat_secret_value_123" not in text


def test_single_sign_on_is_named(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    text = refuse(monkeypatch, 403, "Resource protected by organization SAML enforcement.",
                  {"x-github-sso": "required; url=https://github.com/orgs/acme/sso?authorization_request=x"})
    assert "single sign-on" in text and "Configure SSO" in text


def test_the_rate_limit_is_named(monkeypatch):
    text = refuse(monkeypatch, 403, "API rate limit exceeded", {"x-ratelimit-remaining": "0"})
    assert "request limit" in text and "60" in text


def test_not_found_without_a_token_says_which_variable_to_set(monkeypatch):
    text = refuse(monkeypatch, 404, "Not Found")
    assert "private" in text and "GITHUB_TOKEN" in text


def test_not_found_with_a_token_says_what_the_token_needs(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    text = refuse(monkeypatch, 404, "Not Found")
    assert "GITHUB_TOKEN" in text and "Pull requests" in text and "Contents" in text


def test_a_company_server_404_names_the_enterprise_variable(monkeypatch):
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(
        *a, transport=httpx.MockTransport(lambda r: httpx.Response(404, json={"message": "Not Found"})), **k))
    monkeypatch.setenv("GITHUB_TOKEN", "pub")  # set, but must not be used or suggested for this server
    with pytest.raises(SourceError) as err:
        GitHubPRSource(settings(COMPANY)).fetch()
    text = str(err.value)
    assert "GH_ENTERPRISE_TOKEN" in text and "git.corp.example" in text
    assert "GITHUB_TOKEN is set but" in text  # explains why it was not used


# --------------------------------------------------------------------------- #
# A 404 with a token: work out which of the possible causes it is
# --------------------------------------------------------------------------- #
def diagnose(monkeypatch, *, user: int, repo: int, login: str = "msaxena1") -> tuple[str, list[str]]:
    seen: list[str] = []
    real = httpx.Client

    def handler(request):
        path = request.url.path
        seen.append(path)
        if path.endswith("/user"):
            return httpx.Response(user, json={"login": login} if user == 200 else {"message": "Bad credentials"})
        if path.endswith("/repos/acme-org/payments"):
            return httpx.Response(repo, json={"full_name": "acme-org/payments"} if repo == 200 else {"message": "Not Found"})
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k))
    monkeypatch.setenv("GH_ENTERPRISE_TOKEN", "corp-token")
    s = Settings(mode="github", llm={"provider": "none"},
                 github={"api_url": COMPANY, "repo": "acme-org/payments", "pr_number": 98, "from_link": True})
    with pytest.raises(SourceError) as err:
        GitHubPRSource(s).fetch()
    return str(err.value), seen


def test_a_token_that_works_but_cannot_see_the_repository_names_the_likely_causes(monkeypatch):
    text, _ = diagnose(monkeypatch, user=200, repo=404)
    assert "belongs to msaxena1" in text and "can't see acme-org/payments" in text
    assert "Resource owner" in text and "acme-org" in text  # the organisation, not the person
    assert "Pending" in text  # waiting for the organisation to approve it
    assert "classic token" in text  # the organisation may block fine-grained tokens
    assert "corp-token" not in text


def test_a_visible_repository_means_the_pull_request_number_is_wrong(monkeypatch):
    text, _ = diagnose(monkeypatch, user=200, repo=200)
    assert "can see acme-org/payments" in text and "#98" in text and "doesn't exist" in text


def test_a_token_the_server_does_not_recognise_says_so(monkeypatch):
    text, _ = diagnose(monkeypatch, user=401, repo=404)
    assert "doesn't recognise" in text and "git.corp.example" in text


def test_the_diagnosis_only_asks_the_same_server_two_read_only_questions(monkeypatch):
    _, seen = diagnose(monkeypatch, user=200, repo=404)
    assert seen[-2:] == ["/api/v3/user", "/api/v3/repos/acme-org/payments"]


def test_a_404_without_a_token_does_not_send_extra_requests(monkeypatch):
    seen = []
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(*a, transport=httpx.MockTransport(
        lambda r: seen.append(r.url.path) or httpx.Response(404, json={"message": "Not Found"})), **k))
    with pytest.raises(SourceError):
        GitHubPRSource(settings(COMPANY)).fetch()
    assert not any(p.endswith(("/user", "/repos/a/b")) for p in seen)
