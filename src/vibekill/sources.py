"""Where a diff comes from.

Two adapters, one output type. `LocalGitSource` shells out to git and never
touches the network; `GitHubPRSource` fetches a pull request over HTTPS. Both
return a `ReviewContext`, and everything downstream is identical for the two —
that shared contract is what keeps the air-gapped and connected modes from
quietly drifting apart.

Adding a third source (GitLab, Gerrit, a patch file on disk) means implementing
one method. See docs/CONTRIBUTING.md.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Protocol
from urllib.parse import quote

from .diffparse import filter_files, parse_unified_diff, truncate_to_budget
from .models import FileDiff, RepoMeta, ReviewContext
from .settings import Settings
from .tls import verify

# Whole files are read for the AST checks and the evidence gate. They never go into model
# prompts, which use the diff only. The cap stops a huge generated file using lots of memory.
FULL_FILE_MAX_CHARS = 2_000_000
REPO_INDEX_MAX_ENTRIES = 2_000


class SourceError(RuntimeError):
    """Raised when a diff cannot be obtained. Always actionable for the user."""


class ReviewSource(Protocol):
    """The seam between "where the change lives" and "how it is reviewed"."""

    def fetch(self) -> ReviewContext: ...


# --------------------------------------------------------------------------- #
# Local git
# --------------------------------------------------------------------------- #


class LocalGitSource:
    """Reads a diff from a git working copy. The default, fully offline path."""

    def __init__(
        self,
        settings: Settings,
        repo_path: Path | str = ".",
        base: str = "HEAD~1",
        head: str = "HEAD",
        include_uncommitted: bool = False,
    ) -> None:
        self.settings = settings
        self.repo_path = Path(repo_path).resolve()
        self.base = base
        self.head = head
        self.include_uncommitted = include_uncommitted

    # -- git plumbing --------------------------------------------------- #

    def _git(self, *args: str, check: bool = True) -> str:
        try:
            proc = subprocess.run(
                ["git", *args],
                cwd=self.repo_path,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except FileNotFoundError as exc:
            raise SourceError("git is not installed or not on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise SourceError(f"git {' '.join(args)} timed out") from exc
        if check and proc.returncode != 0:
            raise SourceError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout

    def _repo_root(self) -> Path:
        root = self._git("rev-parse", "--show-toplevel").strip()
        if not root:
            raise SourceError(f"{self.repo_path} is not inside a git repository")
        return Path(root)

    def _rev(self, ref: str) -> str:
        return self._git("rev-parse", ref).strip()

    def _merge_base(self, base: str, head: str) -> str:
        """The fork point, so the review covers only this branch's work.

        Diffing base..head directly would also surface everything that landed on
        the base branch since the split, which is somebody else's code.
        """
        out = self._git("merge-base", base, head, check=False).strip()
        return out or self._rev(base)

    # -- public --------------------------------------------------------- #

    def fetch(self) -> ReviewContext:
        root = self._repo_root()
        self.repo_path = root

        if self.include_uncommitted:
            has_head = bool(self._git("rev-parse", "--verify", "HEAD", check=False).strip())
            if has_head:
                raw = self._git(
                    "--no-pager",
                    "diff",
                    f"--unified={self.settings.diff_context_lines}",
                    "HEAD",
                    "--no-color",
                )
                files = parse_unified_diff(raw)
                base_sha = self._rev("HEAD")
                base_ref = "HEAD"
                untracked, skipped = self._untracked_files(root)
                files.extend(untracked)
            else:
                files, skipped = self._unborn_files(root)
                base_sha = ""
                base_ref = "empty tree"
            head_sha = "working-tree"
            head_ref = "working tree"
        else:
            base_sha = self._merge_base(self.base, self.head)
            head_sha = self._rev(self.head)
            raw = self._git(
                "--no-pager",
                "diff",
                f"--unified={self.settings.diff_context_lines}",
                "--find-renames",
                base_sha,
                head_sha,
                "--no-color",
            )
            files = parse_unified_diff(raw)
            skipped = []
            base_ref, head_ref = self.base, self.head

        meta = RepoMeta(
            root=str(root),
            base_ref=base_ref,
            head_ref=head_ref,
            base_sha=base_sha,
            head_sha=head_sha,
            branch=self._git("symbolic-ref", "--short", "HEAD", check=False).strip(),
            title=self._latest_subject(),
            commit_subjects=self._commit_subjects(base_sha, head_sha),
        )

        context = _finalise(files, meta, self.settings, mode="airgapped")
        context.skipped_files.extend(skipped)
        _attach_file_contents(context, root)
        context.repo_file_index = self._file_index()
        return context

    def _latest_subject(self) -> str:
        return self._git("log", "-1", "--pretty=%s", check=False).strip()

    def _commit_subjects(self, base_sha: str, head_sha: str) -> list[str]:
        if head_sha == "working-tree":
            return []
        out = self._git("log", "--pretty=%s", f"{base_sha}..{head_sha}", check=False)
        return [line.strip() for line in out.splitlines() if line.strip()][:50]

    def _file_index(self) -> list[str]:
        """Tracked paths used by the complexity agent for overlap hints."""
        out = self._git("ls-files", check=False)
        paths = [line.strip() for line in out.splitlines() if line.strip()]
        return paths[:REPO_INDEX_MAX_ENTRIES]

    def _untracked_files(self, root: Path) -> tuple[list[FileDiff], list[str]]:
        paths = self._git("ls-files", "--others", "--exclude-standard", "-z", check=False)
        return self._paths_as_additions(root, filter(None, paths.split("\0")))

    def _unborn_files(self, root: Path) -> tuple[list[FileDiff], list[str]]:
        """Review the current contents when the repository has no first commit."""
        paths = self._git(
            "ls-files", "--cached", "--others", "--exclude-standard", "-z", check=False
        )
        return self._paths_as_additions(root, dict.fromkeys(filter(None, paths.split("\0"))))

    def _paths_as_additions(
        self, root: Path, paths: Iterable[str]
    ) -> tuple[list[FileDiff], list[str]]:
        """Represent bounded text paths as new-file diffs."""
        files: list[FileDiff] = []
        skipped: list[str] = []
        limit = min(self.settings.max_diff_chars, 100_000)

        for relative in paths:
            path = root / relative
            try:
                data = path.read_bytes()
            except OSError:
                skipped.append(relative)
                continue
            if len(data) > limit or b"\0" in data:
                skipped.append(relative)
                continue
            text = data.decode("utf-8", errors="replace")
            lines = text.splitlines()
            body = "\n".join(f"+{line}" for line in lines)
            raw = (
                f"diff --git a/{relative} b/{relative}\n"
                "new file mode 100644\n"
                "--- /dev/null\n"
                f"+++ b/{relative}\n"
                f"@@ -0,0 +1,{len(lines)} @@\n{body}\n"
            )
            files.extend(parse_unified_diff(raw))
        return files, skipped


# --------------------------------------------------------------------------- #
# GitHub
# --------------------------------------------------------------------------- #


class GitHubPRSource:
    """Fetches a pull request diff from the GitHub API.

    Only reachable when `mode="github"`, because the air-gap guard blocks the
    request otherwise. Note this says nothing about where the *model* runs: a
    self-hosted runner can review PRs with a local model and never send code to
    a model vendor.
    """

    def __init__(self, settings: Settings, repo: str = "", pr_number: int | None = None) -> None:
        self.settings = settings
        self.repo = repo or settings.github.repo
        self.pr_number = pr_number or settings.github.pr_number
        if not self.repo or "/" not in self.repo:
            raise SourceError("github.repo must be set as 'owner/name'")
        if not self.pr_number:
            raise SourceError("github.pr_number must be set")

    def _headers(self, accept: str) -> dict[str, str]:
        headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
        token, _ = github_token(self.settings)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def fetch(self) -> ReviewContext:
        import httpx

        base = f"{self.settings.github.api_url}/repos/{self.repo}/pulls/{self.pr_number}"
        timeout = self.settings.github.timeout_s
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True, verify=verify()) as client:
                meta_resp = client.get(base, headers=self._headers("application/vnd.github+json"))
                meta_resp.raise_for_status()
                pr = meta_resp.json()

                diff_resp = client.get(base, headers=self._headers("application/vnd.github.v3.diff"))
                diff_resp.raise_for_status()
                raw_diff = diff_resp.text
        except httpx.HTTPStatusError as exc:
            detail = _github_error_detail(exc)
            raise SourceError(
                f"GitHub API returned {exc.response.status_code} for {self.repo}#{self.pr_number}: {detail}. "
                + _explain_refusal(exc.response, self.settings, self.repo, self.pr_number)
            ) from exc
        except httpx.HTTPError as exc:
            raise SourceError(f"could not reach the GitHub API: {exc}{_tls_hint(exc)}") from exc

        files = parse_unified_diff(raw_diff)
        meta = RepoMeta(
            root=self.repo,
            base_ref=(pr.get("base") or {}).get("ref", ""),
            head_ref=(pr.get("head") or {}).get("ref", ""),
            base_sha=(pr.get("base") or {}).get("sha", ""),
            head_sha=(pr.get("head") or {}).get("sha", ""),
            title=pr.get("title") or "",
            description=pr.get("body") or "",
            author=((pr.get("user") or {}).get("login")) or "",
            branch=(pr.get("head") or {}).get("ref", ""),
            pr_number=self.pr_number,
            remote_url=pr.get("html_url") or "",
        )
        context = _finalise(files, meta, self.settings, mode="github")
        self._attach_contents(context)
        return context

    def _attach_contents(self, context: ReviewContext) -> None:
        """Download each changed file at the PR's head commit.

        The API only gives the diff, but the deterministic checks need whole files.
        A file that can't be fetched is left without contents and listed in the notes.
        """
        import httpx

        sha = context.meta.head_sha
        targets = [f for f in context.files if not f.is_binary and f.change_type != "deleted"]
        if not sha or not targets:
            return
        base = f"{self.settings.github.api_url}/repos/{self.repo}/contents"
        failed: list[str] = []
        too_large: list[str] = []
        rate_limited = False
        with httpx.Client(timeout=self.settings.github.timeout_s, follow_redirects=True, verify=verify()) as client:
            for f in targets:
                try:
                    response = client.get(
                        f"{base}/{quote(f.path)}",
                        params={"ref": sha},
                        headers=self._headers("application/vnd.github.raw+json"),
                    )
                except httpx.HTTPError:
                    failed.append(f.path)
                    continue
                if response.status_code != 200:
                    failed.append(f.path)
                    if response.status_code in (403, 429) and response.headers.get("x-ratelimit-remaining") == "0":
                        rate_limited = True
                elif len(response.text) > FULL_FILE_MAX_CHARS:
                    too_large.append(f.path)
                else:
                    f.new_content = response.text
        if failed:
            context.notes.append(
                f"Could not download {len(failed)} of {len(targets)} changed file(s) "
                f"({_names(failed)}), so checks that need the whole file skipped them."
                + (
                    " GitHub's request limit was reached: requests without a token get 60 per hour. "
                    "Set GITHUB_TOKEN to raise it to 5,000."
                    if rate_limited
                    else ""
                )
            )
        if too_large:
            context.notes.append(
                f"{len(too_large)} file(s) too large to check in full "
                f"(over {FULL_FILE_MAX_CHARS} characters): {_names(too_large)}."
            )


PUBLIC_API_HOST = "api.github.com"


def _host(url: str) -> str:
    from urllib.parse import urlparse

    return (urlparse(url).hostname or "").lower()


def github_token(settings: Settings) -> tuple[str | None, str]:
    """The token to send to settings.github.api_url, and where it came from (for messages).

    A token only works on the server that issued it, and sending it anywhere else hands it to
    that server. So the standard variables are matched to their server, the way the gh CLI does:
    GITHUB_TOKEN or GH_TOKEN go to github.com, GH_ENTERPRISE_TOKEN or GITHUB_ENTERPRISE_TOKEN
    go to any other server. GITHUB_TOKEN also goes to a server the operator configured, or the
    one GitHub Actions names in GITHUB_API_URL. A token typed into the app or set as
    github.token goes to the server in the review.
    """
    if settings.github.token:
        return settings.github.token, "the access token you entered"
    host = _host(settings.github.api_url)
    public = (os.environ.get("GH_TOKEN"), "GH_TOKEN"), (os.environ.get("GITHUB_TOKEN"), "GITHUB_TOKEN")
    if host == PUBLIC_API_HOST:
        return next(((t, n) for t, n in public if t), (None, ""))
    for name in ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
        if os.environ.get(name):
            return os.environ[name], name
    trusted = not settings.github.from_link or host == _host(os.environ.get("GITHUB_API_URL", ""))
    if trusted and os.environ.get("GITHUB_TOKEN"):
        return os.environ["GITHUB_TOKEN"], "GITHUB_TOKEN"
    return None, ""


def _explain_refusal(response, settings: Settings, repo: str = "", pr_number: int | None = None) -> str:
    """What a 401, 403 or 404 from GitHub means here, and what to do."""
    host = _host(settings.github.api_url)
    public = host == PUBLIC_API_HOST
    token, source = github_token(settings)
    wanted = "GITHUB_TOKEN" if public else "GH_ENTERPRISE_TOKEN"
    where = "github.com" if public else host.removeprefix("api.")
    status = response.status_code
    if status == 401:
        return (
            f"The server rejected the token from {source or 'the request'}: it has expired, been revoked, "
            "or was made on a different server (a token only works on the server that issued it). "
            f"Create a new one on {where}. A rejected token blocks public repositories too; unset it "
            "to read public ones without a token."
        )
    if status == 403 and response.headers.get("x-github-sso"):
        return (
            "The organisation uses single sign-on, and this token has not been authorised for it. "
            "On the token's settings page, choose Configure SSO and authorise the organisation."
        )
    if status in (403, 429) and response.headers.get("x-ratelimit-remaining") == "0":
        return f"GitHub's request limit was reached: 60 per hour without a token. Set {wanted} to raise it."
    if status in (403, 404):
        if token:
            return _diagnose_not_found(settings, token, source, repo, pr_number)
        unused = (
            " GITHUB_TOKEN is set but was not sent, because it belongs to github.com and this server "
            "can't use it."
            if not public and os.environ.get("GITHUB_TOKEN")
            else ""
        )
        return (
            f"Check the link. If the repository is private, set {wanted} to a token made on {where} "
            f"that can read it.{unused}"
        )
    return ""


def _diagnose_not_found(settings: Settings, token: str, source: str, repo: str, pr_number: int | None) -> str:
    """Ask the same server who the token belongs to and whether it can see the repository.

    GitHub answers "Not Found" both for a wrong link and for a repository the token can't
    see, so these two read-only questions are the only way to tell the causes apart.
    """
    import httpx

    api = settings.github.api_url.rstrip("/")
    host = _host(api).removeprefix("api.")
    owner = repo.split("/", 1)[0]
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "Authorization": f"Bearer {token}"}
    generic = (
        f"Either the link is wrong, or the token from {source} can't see this repository. A fine-grained "
        "token needs this repository selected, with Pull requests: Read and Contents: Read."
    )
    try:
        with httpx.Client(timeout=settings.github.timeout_s, verify=verify()) as client:
            user = client.get(f"{api}/user", headers=headers)
            if user.status_code == 401:
                return (
                    f"{host} doesn't recognise the token from {source}: it was made on a different server, "
                    "or it has expired or been revoked. Make it on this server."
                )
            visible = client.get(f"{api}/repos/{repo}", headers=headers).status_code == 200
    except httpx.HTTPError:
        return generic
    login = user.json().get("login", "") if user.status_code == 200 else ""
    if visible:
        return (
            f"The token from {source} can see {repo}, so pull request #{pr_number} doesn't exist there. "
            "Check the number in the link."
        )
    works = f"The token from {source} works and belongs to {login}" if login else f"The token from {source} works"
    return (
        f"{works}, but it can't see {repo}. The permissions can be right and this still happens. On the "
        f"token's page check: the Resource owner is the organisation {owner}, not your own account; the "
        "repository is listed under Repository access, with Contents: Read and Pull requests: Read; and "
        "the token is not marked Pending (waiting for the organisation to approve it). If "
        f"{owner} blocks fine-grained tokens, use a classic token with the repo scope instead."
    )


def _github_error_detail(exc: object) -> str:
    try:
        payload = exc.response.json()  # type: ignore[attr-defined]
        return str(payload.get("message") or payload)[:200]
    except Exception:
        return "no further detail"


# --------------------------------------------------------------------------- #
# Shared post-processing
# --------------------------------------------------------------------------- #


def _finalise(
    files: list[FileDiff],
    meta: RepoMeta,
    settings: Settings,
    *,
    mode: str,
) -> ReviewContext:
    """Apply exclusions and budget caps, then wrap in a `ReviewContext`."""
    kept, excluded = filter_files(files, exclude=settings.exclude)
    kept, skipped = truncate_to_budget(kept, settings.max_files, settings.max_diff_chars)
    context = ReviewContext(meta=meta, files=kept, mode=mode)  # type: ignore[arg-type]
    context.excluded_files = excluded
    if skipped:
        context.skipped_files = skipped
    return context


def _tls_hint(exc: object) -> str:
    if "CERTIFICATE_VERIFY_FAILED" not in str(exc):
        return ""
    return (
        ". This machine does not trust the server's certificate authority. Ask your administrator "
        "for the company certificate authority file (a .pem) and start vibekill with "
        "SSL_CERT_FILE=/path/to/ca.pem, or install it in the system certificate store."
    )


def _names(paths: list[str]) -> str:
    shown = ", ".join(paths[:3])
    return shown + (f" and {len(paths) - 3} more" if len(paths) > 3 else "")


# Files that change how an analyser behaves. A PR must not be able to configure the tools
# that review it, so these are never written to the snapshot.
_TOOL_CONFIG_NAMES = {
    "pyproject.toml", "ruff.toml", ".ruff.toml", "setup.cfg", "tox.ini", ".bandit",
    "bandit.yaml", "bandit.yml", ".semgrepignore",
}


def write_snapshot(files: Iterable[FileDiff]) -> Path:
    """Write the fetched files into a new temporary folder and return it.

    The caller deletes the folder. Paths that would land outside it are skipped.
    """
    root = Path(tempfile.mkdtemp(prefix="vibekill-snapshot-"))
    for f in files:
        rel = PurePosixPath(f.path)
        name = rel.name
        if f.new_content is None or rel.is_absolute() or ".." in rel.parts:
            continue
        if name in _TOOL_CONFIG_NAMES or name.startswith((".semgrep", "semgrep")):
            continue
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f.new_content, "utf-8")
    return root


def _attach_file_contents(context: ReviewContext, root: Path) -> None:
    """Read the changed files for local AST heuristics, up to FULL_FILE_MAX_CHARS each."""
    for file_diff in context.files:
        if file_diff.is_binary or file_diff.change_type == "deleted":
            continue
        path = root / file_diff.path
        try:
            if not path.is_file() or path.stat().st_size > FULL_FILE_MAX_CHARS:
                continue
            file_diff.new_content = path.read_text("utf-8", errors="replace")
        except OSError:
            continue


def build_source(
    settings: Settings,
    repo_path: Path | str = ".",
    base: str = "HEAD~1",
    head: str = "HEAD",
    include_uncommitted: bool = False,
) -> ReviewSource:
    """Pick the adapter implied by the configured mode."""
    if settings.mode == "github":
        return GitHubPRSource(settings)
    return LocalGitSource(
        settings,
        repo_path=repo_path,
        base=base,
        head=head,
        include_uncommitted=include_uncommitted,
    )
