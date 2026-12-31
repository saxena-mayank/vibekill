"""Turn a pull request link into the pieces GitHub mode needs."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse


class PRLinkError(ValueError):
    """The link isn't a pull request link we can use. The message is safe to show."""


@dataclass(frozen=True)
class PRLink:
    api_url: str  # where the API lives, e.g. https://git.corp.example/api/v3
    host: str
    repo: str  # owner/name
    number: int


def parse_pr_url(url: str) -> PRLink:
    """Read https://HOST/OWNER/REPO/pull/NUMBER[/files|/commits/...].

    github.com uses api.github.com. Any other host is treated as GitHub Enterprise Server,
    whose API is at /api/v3 on the same host.
    """
    text = (url or "").strip()
    if not text:
        raise PRLinkError("Paste the pull request link, for example https://HOST/OWNER/REPO/pull/12")
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise PRLinkError("The link must start with http:// or https://")
    if parsed.username or parsed.password:
        raise PRLinkError("Remove the user name and password from the link; use GITHUB_TOKEN instead")

    parts = [p for p in parsed.path.split("/") if p]
    if "merge_requests" in parts:
        raise PRLinkError("This looks like a GitLab merge request. Only GitHub pull requests are supported")
    if len(parts) < 4 or parts[2] != "pull":
        raise PRLinkError("Expected a link like https://HOST/OWNER/REPO/pull/12 (the /files tab is fine)")
    if not parts[3].isdigit() or int(parts[3]) < 1:
        raise PRLinkError(f"The pull request number must be a positive number, not {parts[3]!r}")

    host = parsed.hostname
    if host in ("github.com", "www.github.com"):
        api_url = "https://api.github.com"
    else:
        api_url = f"{parsed.scheme}://{parsed.netloc}/api/v3"
    return PRLink(api_url=api_url, host=host, repo=f"{parts[0]}/{parts[1]}", number=int(parts[3]))
