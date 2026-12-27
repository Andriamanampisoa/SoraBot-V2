##
## SORABOT, 2026
## mcp_github.py
## File description:
## Restricted GitHub access for MCP tools: dedicated token, repository allowlist,
## strict name validation, and branch creation through the GitHub API.
##

from __future__ import annotations

import os
import re
from typing import Any

OWNER_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
REPO_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,100}")
BRANCH_CHARS = re.compile(r"[A-Za-z0-9._/-]{1,100}")
MAX_PR_LIMIT = 50


class McpGitHubError(RuntimeError):
    """Raised for refused or failed MCP GitHub operations (safe to return to the client)."""


def validate_owner(owner: str) -> str:
    owner = (owner or "").strip()
    if not OWNER_PATTERN.fullmatch(owner):
        raise McpGitHubError("Invalid repository owner.")
    return owner


def validate_repo(repo: str) -> str:
    repo = (repo or "").strip()
    if not REPO_PATTERN.fullmatch(repo) or repo in {".", ".."} or repo.endswith(".git"):
        raise McpGitHubError("Invalid repository name.")
    return repo


def validate_branch_name(branch: str, *, prefix: str = "") -> str:
    """Validate a branch name against a conservative subset of git ref rules."""
    branch = (branch or "").strip()
    if (
        not BRANCH_CHARS.fullmatch(branch)
        or branch.startswith(("/", ".", "-"))
        or branch.endswith(("/", ".", ".lock"))
        or ".." in branch
        or "//" in branch
        or "/." in branch
    ):
        raise McpGitHubError("Invalid branch name.")
    if prefix and not branch.startswith(prefix):
        raise McpGitHubError(f"Branch name must start with `{prefix}`.")
    return branch


def allowed_repositories() -> set[str]:
    """Lower-cased ``owner/repo`` entries from ``MCP_GITHUB_REPOS`` (comma-separated)."""
    raw = os.getenv("MCP_GITHUB_REPOS") or ""
    result = set()
    for item in raw.replace(";", ",").split(","):
        item = item.strip().lower()
        if item.count("/") == 1:
            result.add(item)
    return result


class McpGitHubClient:
    """GitHub operations available to MCP clients, limited to allowlisted repositories."""

    def __init__(self, token: str | None = None):
        self.token = (token if token is not None else os.getenv("MCP_GITHUB_TOKEN") or "").strip()
        self.branch_prefix = (os.getenv("MCP_GITHUB_BRANCH_PREFIX") or "").strip()
        self.allowed = allowed_repositories()

    def is_configured(self) -> bool:
        return bool(self.token and self.allowed)

    def _repository(self, owner: str, repo: str):
        if not self.is_configured():
            raise McpGitHubError(
                "GitHub tools are disabled (set MCP_GITHUB_TOKEN and MCP_GITHUB_REPOS)."
            )
        owner = validate_owner(owner)
        repo = validate_repo(repo)
        if f"{owner}/{repo}".lower() not in self.allowed:
            raise McpGitHubError(f"Repository `{owner}/{repo}` is not allowed.")

        from github import Auth, Github, GithubException

        try:
            client = Github(auth=Auth.Token(self.token), timeout=20)
            return client.get_repo(f"{owner}/{repo}")
        except GithubException as exc:
            raise McpGitHubError(f"GitHub error ({exc.status}) accessing `{owner}/{repo}`.") from exc

    def list_open_pull_requests(self, owner: str, repo: str, *, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), MAX_PR_LIMIT))
        repository = self._repository(owner, repo)

        from github import GithubException

        try:
            pulls = repository.get_pulls(state="open", sort="updated", direction="desc")
            result = []
            for pull in pulls[:limit]:
                result.append(
                    {
                        "number": pull.number,
                        "title": (pull.title or "")[:200],
                        "author": pull.user.login if pull.user else None,
                        "draft": bool(getattr(pull, "draft", False)),
                        "head": pull.head.ref,
                        "base": pull.base.ref,
                        "url": pull.html_url,
                        "updated_at": pull.updated_at.isoformat() if pull.updated_at else None,
                    }
                )
            return result
        except GithubException as exc:
            raise McpGitHubError(f"GitHub error ({exc.status}) listing pull requests.") from exc

    def create_branch(self, owner: str, repo: str, branch: str) -> dict[str, Any]:
        branch = validate_branch_name(branch, prefix=self.branch_prefix)
        repository = self._repository(owner, repo)

        from github import GithubException

        try:
            base = repository.default_branch
            sha = repository.get_branch(base).commit.sha
            repository.create_git_ref(ref=f"refs/heads/{branch}", sha=sha)
        except GithubException as exc:
            if exc.status == 422:
                raise McpGitHubError(f"Branch `{branch}` already exists or is invalid.") from exc
            raise McpGitHubError(f"GitHub error ({exc.status}) creating branch.") from exc
        return {"success": True, "repository": f"{owner}/{repo}", "branch": branch, "base": base, "sha": sha}
