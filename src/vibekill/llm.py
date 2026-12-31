"""Local model client.

Deliberately small: about two HTTP calls and a JSON extractor. LangGraph handles
orchestration, so this layer does not need a framework of its own, and a
contributor can read it in one sitting.

Providers:

* ``ollama``    - native ``/api/chat``
* ``openai``    - any OpenAI-compatible ``chat/completions``: llama.cpp, vLLM, LM Studio,
  a gateway, or a hosted API (OpenAI, Azure OpenAI v1, Gemini's compatibility endpoint)
* ``anthropic`` - the Anthropic Messages API
* ``bedrock``   - Amazon Bedrock Converse, using a Bedrock API key as a bearer token
* ``none``      - no model at all; agents fall back to reporting deterministic
  evidence only

A host that is not on this machine is "external". It only works if the operator put it
in ``allow_hosts``, and every report says the diff was sent there.

``auto`` probes the first two and settles on ``none`` if neither answers, so a
review never fails just because the model host is down.

Concurrency is capped by a semaphore. One local runtime serving four agents does
not get faster past two in-flight requests: the weights have to cross the memory
bus for every token regardless of how many callers are waiting.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlparse

from .airgap import EgressBlocked, current_guard, is_engaged
from .settings import LLMSettings
from .tls import verify

logger = logging.getLogger("vibekill.llm")

# Models that want max_completion_tokens think before they answer, and that thinking counts
# against the limit. A small limit leaves nothing for the answer, so use at least this much.
REASONING_MIN_OUTPUT_TOKENS = 16_000


class LLMError(RuntimeError):
    """Model call failed. Agents catch this and degrade rather than abort."""


@dataclass
class LLMUsage:
    calls: int = 0
    prompt_chars: int = 0
    completion_chars: int = 0
    failures: int = 0

    def record(self, prompt: str, completion: str) -> None:
        self.calls += 1
        self.prompt_chars += len(prompt)
        self.completion_chars += len(completion)


@dataclass
class LLMClient:
    """Thread-safe chat client for a single local model."""

    settings: LLMSettings
    provider: str = "none"
    usage: LLMUsage = field(default_factory=LLMUsage)
    # Why there is no model, when one was asked for. Shown in the report.
    reason: str = ""
    _semaphore: threading.Semaphore = field(init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Parameters this server refused, so later calls don't repeat the failed request.
    _quirks: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self._semaphore = threading.Semaphore(self.settings.max_concurrency)

    # ------------------------------------------------------------------ #

    @property
    def available(self) -> bool:
        return self.provider != "none"

    @property
    def model(self) -> str:
        return self.settings.model if self.available else "none"

    def describe(self) -> str:
        if not self.available:
            return "no model (deterministic analysis only)"
        return f"{self.provider}:{self.settings.model} at {self.settings.base_url}"

    def _host(self) -> str:
        return urlparse(self.settings.base_url).hostname or ""

    def disclosure(self) -> dict[str, str]:
        """Which model ran and whether the diff left this machine. Shown in every report."""
        if not self.available:
            line = "Model: none, no data left this machine"
            if self.reason and self.settings.provider not in ("none", "auto"):
                line = (
                    f"Model: none ({self.settings.model} at {self._host()} did not answer), "
                    "no data left this machine"
                )
            return {"mode": "none", "host": "", "model": "", "line": line, "reason": self.reason}
        host = self._host()
        if _is_local(host):
            line = f"Model: local ({self.model}), no data left this machine"
            return {"mode": "local", "host": host, "model": self.model, "line": line}
        line = f"Model: external ({host}, {self.model}), diff sent"
        return {"mode": "external", "host": host, "model": self.model, "line": line}

    def _check_host(self) -> None:
        """Refuse to contact a host the network policy doesn't allow."""
        guard = current_guard() if is_engaged() else None
        if guard is not None and not guard.host_allowed(self._host()):
            raise LLMError(f"host {self._host()!r} is not allowed by the network policy (allow_hosts)")

    def _scrub(self, text: object) -> str:
        """Error text with the API key removed, so it can't leak into a report or log."""
        out = str(text)
        key = self.settings.api_key
        return out.replace(key, "***") if key else out

    # ------------------------------------------------------------------ #

    def chat(self, system: str, user: str, *, json_mode: bool = True) -> str:
        """One chat completion. Returns raw text; raises `LLMError` on failure."""
        if not self.available:
            raise LLMError("no model configured")
        import httpx

        self._check_host()
        with self._semaphore:
            attempts = 2
            last_error: Exception | None = None
            for attempt in range(attempts):
                try:
                    if self.provider == "ollama":
                        text = self._chat_ollama(system, user, json_mode)
                    elif self.provider == "anthropic":
                        text = self._chat_anthropic(system, user, json_mode)
                    elif self.provider == "bedrock":
                        text = self._chat_bedrock(system, user)
                    else:
                        text = self._chat_openai(system, user, json_mode)
                    with self._lock:
                        self.usage.record(system + user, text)
                    return text
                except EgressBlocked as exc:
                    raise LLMError(f"host {self._host()!r} is not allowed by the network policy") from exc
                except (httpx.HTTPError, LLMError, KeyError, ValueError) as exc:
                    last_error = exc
                    logger.debug("model call failed (attempt %d/%d): %s", attempt + 1, attempts, self._scrub(exc))
            with self._lock:
                self.usage.failures += 1
            raise LLMError(f"model call failed: {self._scrub(last_error)}") from None

    def _chat_ollama(self, system: str, user: str, json_mode: bool) -> str:
        import httpx

        payload: dict[str, Any] = {
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "options": {
                "temperature": self.settings.temperature,
                "num_predict": self.settings.max_output_tokens,
            },
        }
        if self.settings.seed is not None:
            payload["options"]["seed"] = self.settings.seed
        if json_mode:
            payload["format"] = "json"

        with httpx.Client(timeout=self.settings.timeout_s, verify=verify()) as client:
            response = client.post(f"{self.settings.base_url.rstrip('/')}/api/chat", json=payload)
            response.raise_for_status()
            data = response.json()
        return (data.get("message") or {}).get("content", "") or ""

    def _chat_openai(self, system: str, user: str, json_mode: bool) -> str:
        import httpx

        payload: dict[str, Any] = {
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.settings.temperature,
            "max_tokens": self.settings.max_output_tokens,
            "stream": False,
        }
        if self.settings.seed is not None:
            payload["seed"] = self.settings.seed
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if self.settings.api_key:
            headers["Authorization"] = f"Bearer {self.settings.api_key}"
        url = _api_url(self.settings.base_url, "chat/completions")
        self._apply_quirks(payload)
        with httpx.Client(timeout=self.settings.timeout_s, verify=verify()) as client:
            for _ in range(4):  # one retry per parameter the server may refuse
                response = client.post(url, json=payload, headers=headers)
                if response.status_code == 400 and self._adapt_openai(payload, response):
                    continue
                self._check(response)
                data = response.json()
                break
        choices = data.get("choices") or []
        if not choices:
            raise LLMError("response contained no choices")
        text = (choices[0].get("message") or {}).get("content", "") or ""
        if not text and choices[0].get("finish_reason") == "length":
            raise LLMError(
                "the model used all its output tokens before answering; raise llm.max_output_tokens "
                "(models that think first count that against the limit)"
            )
        return text

    def _apply_quirks(self, payload: dict[str, Any]) -> None:
        if "max_completion_tokens" in self._quirks and "max_tokens" in payload:
            payload["max_completion_tokens"] = max(payload.pop("max_tokens"), REASONING_MIN_OUTPUT_TOKENS)
        for name in ("temperature", "seed"):
            if f"no_{name}" in self._quirks:
                payload.pop(name, None)

    def _adapt_openai(self, payload: dict[str, Any], response: Any) -> bool:
        """Fix the request when the server says it doesn't accept one of our parameters.

        Newer models reject `max_tokens` (they want `max_completion_tokens`) and any
        `temperature` or `seed` other than their default. Returns True if the payload
        was changed and the request is worth sending again.
        """
        try:
            error = response.json().get("error") or {}
        except ValueError:
            return False
        param = error.get("param") if isinstance(error, dict) else None
        message = str(error.get("message", "") if isinstance(error, dict) else error)
        if "max_tokens" in payload and (param == "max_tokens" or "max_completion_tokens" in message):
            payload["max_completion_tokens"] = max(payload.pop("max_tokens"), REASONING_MIN_OUTPUT_TOKENS)
            self._quirks.add("max_completion_tokens")
            return True
        if param in ("temperature", "seed") and param in payload:
            payload.pop(param)
            self._quirks.add(f"no_{param}")
            return True
        return False

    def _check(self, response: Any) -> None:
        """Raise with the server's own explanation, not just the status line."""
        if not response.is_error:
            return
        try:
            error = response.json().get("error")
            detail = error.get("message") if isinstance(error, dict) else error
        except (ValueError, AttributeError):
            detail = None
        text = " ".join(str(detail or response.text).split())[:300]
        raise LLMError(f"HTTP {response.status_code}: {self._scrub(text)}")

    def _chat_anthropic(self, system: str, user: str, json_mode: bool) -> str:
        import httpx

        if json_mode:
            system += "\n\nReply with a single JSON object and nothing else."
        payload: dict[str, Any] = {
            "model": self.settings.model,
            "max_tokens": self.settings.max_output_tokens,
            "temperature": self.settings.temperature,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        headers = {
            "content-type": "application/json",
            "anthropic-version": self.settings.api_version,
            "x-api-key": self.settings.api_key or "",
        }
        url = _api_url(self.settings.base_url, "messages")
        with httpx.Client(timeout=self.settings.timeout_s, verify=verify()) as client:
            response = client.post(url, json=payload, headers=headers)
            self._check(response)
            data = response.json()
        parts = [b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text"]
        if not parts:
            raise LLMError("response contained no text")
        return "".join(parts)

    def _chat_bedrock(self, system: str, user: str) -> str:
        import httpx

        payload: dict[str, Any] = {
            "system": [{"text": system}],
            "messages": [{"role": "user", "content": [{"text": user}]}],
            "inferenceConfig": {
                "maxTokens": self.settings.max_output_tokens,
                "temperature": self.settings.temperature,
            },
        }
        headers = {"content-type": "application/json", "authorization": f"Bearer {self.settings.api_key or ''}"}
        url = f"{self.settings.base_url.rstrip('/')}/model/{quote(self.settings.model, safe='')}/converse"
        with httpx.Client(timeout=self.settings.timeout_s, verify=verify()) as client:
            response = client.post(url, json=payload, headers=headers)
            self._check(response)
            data = response.json()
        content = ((data.get("output") or {}).get("message") or {}).get("content") or []
        parts = [c["text"] for c in content if "text" in c]
        if not parts:
            raise LLMError("response contained no text")
        return "".join(parts)


# --------------------------------------------------------------------------- #
# Construction and probing
# --------------------------------------------------------------------------- #


def build_client(settings: LLMSettings, *, probe: bool = True) -> LLMClient:
    """Resolve `provider="auto"` into a concrete provider.

    Probing is a short request to each candidate. If nothing answers, the client
    reports itself unavailable and the review proceeds on deterministic analysis
    alone rather than failing.
    """
    host = urlparse(settings.base_url).hostname or ""
    if settings.provider != "none" and not _host_permitted(settings):
        # Never fall back to a different host: no model is better than a surprise one.
        reason = f"{host} is not in allow_hosts, so it was not contacted"
        logger.warning("no model will be used: %s", reason)
        return LLMClient(settings=settings, provider="none", reason=reason)
    if settings.provider != "auto":
        client = LLMClient(settings=settings, provider=settings.provider)
        if settings.provider != "none" and probe:
            problem = _probe_problem(settings, settings.provider)
            if problem:
                reason = f"no answer from {host} ({problem})"
                logger.warning("no model will be used: %s", reason)
                return LLMClient(settings=settings, provider="none", reason=reason)
        return client

    if not probe:
        return LLMClient(settings=settings, provider="none")

    for candidate in ("ollama", "openai"):
        if _reachable(settings, candidate):
            logger.info("using %s provider at %s", candidate, settings.base_url)
            return LLMClient(settings=settings, provider=candidate)

    logger.info("no local model reachable at %s; deterministic analysis only", settings.base_url)
    return LLMClient(settings=settings, provider="none")


def _host_permitted(settings: LLMSettings) -> bool:
    guard = current_guard() if is_engaged() else None
    return guard is None or guard.host_allowed(urlparse(settings.base_url).hostname or "")


def _api_url(base_url: str, suffix: str) -> str:
    """Join an API path onto a base URL.

    A bare host gets "/v1" (llama.cpp, vLLM, Ollama's OpenAI mode). A base that already
    has a path is used as given, which is how Azure ("/openai/v1") and Gemini
    ("/v1beta/openai") publish theirs.
    """
    base = base_url.rstrip("/")
    has_path = bool(urlparse(base).path.strip("/"))
    return f"{base}/{suffix}" if has_path else f"{base}/v1/{suffix}"


def _is_local(host: str) -> bool:
    """True for this machine only. A LAN address is another machine, so it is external."""
    if host in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# Long enough for a gateway on another continent, or one that wakes up on first use.
PROBE_TIMEOUT_S = 15.0


def _reachable(settings: LLMSettings, provider: str) -> bool:
    """Cheap liveness check against a model host."""
    return not _probe_problem(settings, provider)


def _probe_problem(settings: LLMSettings, provider: str) -> str:
    """Why the model host did not answer, in a few words, or "" if it did.

    Any answer below 500 counts, including 401: the check sends no key, so a refusal still
    proves the endpoint is there. A bad key shows up later, on the first real call.
    """
    import httpx

    if provider in ("anthropic", "bedrock"):
        return ""  # no free, unauthenticated check; a bad key shows up on the first call
    base = settings.base_url.rstrip("/")
    url = f"{base}/api/tags" if provider == "ollama" else _api_url(settings.base_url, "models")
    try:
        with httpx.Client(timeout=PROBE_TIMEOUT_S, verify=verify()) as client:
            status = client.get(url).status_code
    except EgressBlocked:
        return "blocked by the network policy"
    except httpx.TimeoutException:
        return f"timed out after {PROBE_TIMEOUT_S:.0f}s"
    except httpx.ConnectError as exc:
        text = str(exc)
        return "certificate not trusted; see SSL_CERT_FILE" if "CERTIFICATE_VERIFY_FAILED" in text else f"could not connect: {text[:120]}"
    except Exception as exc:  # noqa: BLE001 - any failure means "no model", with the reason kept
        return f"{type(exc).__name__}: {str(exc)[:120]}"
    return f"HTTP {status}" if status >= 500 else ""


# --------------------------------------------------------------------------- #
# Output parsing
# --------------------------------------------------------------------------- #

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> Any:
    """Pull a JSON value out of a model response.

    Small models wrap JSON in prose, in code fences, or emit a trailing comma.
    Rather than demanding perfect output, recover what we can: a dropped finding
    is invisible to the user, so leniency here directly improves recall.
    """
    if not text or not text.strip():
        raise ValueError("empty response")

    candidates: list[str] = []
    stripped = text.strip()
    candidates.append(stripped)
    candidates.extend(match.strip() for match in _FENCE_RE.findall(text))

    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = text.find(opener), text.rfind(closer)
        if start != -1 and end > start:
            candidates.append(text[start : end + 1])

    for candidate in candidates:
        if not candidate:
            continue
        for attempt in (candidate, _repair_json(candidate)):
            try:
                return json.loads(attempt)
            except json.JSONDecodeError:
                continue
    raise ValueError(f"no parsable JSON in response: {text[:200]!r}")


def _repair_json(text: str) -> str:
    repaired = re.sub(r",\s*([}\]])", r"\1", text)
    repaired = re.sub(r"(?<=[{,])\s*'([^']+)'\s*:", r' "\1":', repaired)
    return repaired


def coerce_finding_list(payload: Any) -> list[dict[str, Any]]:
    """Normalise the several shapes a model returns into a list of dicts.

    Accepts a bare list, or an object wrapping one under any of the obvious keys.
    Asking for `{"findings": [...]}` and getting `{"issues": [...]}` is routine.
    """
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("findings", "issues", "results", "comments", "items", "observations"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        # A single finding returned unwrapped.
        if any(k in payload for k in ("title", "message", "description")):
            return [payload]
    return []
