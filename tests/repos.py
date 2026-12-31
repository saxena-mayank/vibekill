"""Small real git repositories for end-to-end scope tests."""
from __future__ import annotations

import subprocess
from pathlib import Path

from vibekill.pipeline import run_review
from vibekill.settings import Settings


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   cwd=repo, check=True, capture_output=True)


def over_reach_repo(tmp_path: Path) -> Path:
    """A one-endpoint change that also touches a factory, a util, config and formatting."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    files = {
        "app/__init__.py": "",
        "utils/date.py": "def today():\n    return 1\n",
        "config/legacy.py": "a=1\n",
    }
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    changes = {
        "app/api/users.py": "from app.factory import UserRepositoryFactory\n\n\n"
        "def list_users():\n    return UserRepositoryFactory().create().all()\n",
        "app/factory.py": "class Repo:\n    def all(self):\n        return []\n\n\n"
        "class UserRepositoryFactory:\n    def create(self):\n        return Repo()\n",
        "tests/test_users.py": "def test_list_users():\n    assert True\n",
        "utils/date.py": "def today():\n  return 1\n",
        "config/legacy.py": "a = 1\n",
        "pyproject.toml": "[tool.x]\nv = 2\n",
    }
    for name, text in changes.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "wip")
    return repo


def over_reach_result(tmp_path: Path, title="Add GET /users endpoint", body="Adds the users endpoint.", **scope):
    settings = Settings.load(llm={"provider": "none"}, tools={"enabled": False}, scope=scope)
    run = run_review(settings, repo_path=over_reach_repo(tmp_path), base="HEAD~1", write=False,
                     pr_title=title, pr_body=body)
    return run.result
