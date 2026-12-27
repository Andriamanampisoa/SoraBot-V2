import pytest

from models.mcp_github import (
    McpGitHubClient,
    McpGitHubError,
    allowed_repositories,
    validate_branch_name,
    validate_owner,
    validate_repo,
)


@pytest.mark.parametrize("name", ["feature-x", "grok/fix-1", "a.b_c"])
def test_valid_branch_names(name):
    assert validate_branch_name(name) == name


@pytest.mark.parametrize(
    "name",
    ["", "../x", "a..b", "-x", "x/", "x.lock", "a//b", "a b", "a@{1}", "x" * 101, "/x", "a/.b"],
)
def test_invalid_branch_names(name):
    with pytest.raises(McpGitHubError):
        validate_branch_name(name)


def test_branch_prefix_enforced():
    assert validate_branch_name("grok/x", prefix="grok/") == "grok/x"
    with pytest.raises(McpGitHubError):
        validate_branch_name("feature-x", prefix="grok/")


@pytest.mark.parametrize("owner", ["", "a/b", "-bad", "x" * 40, "a%2f"])
def test_invalid_owner(owner):
    with pytest.raises(McpGitHubError):
        validate_owner(owner)


@pytest.mark.parametrize("repo", ["", ".", "..", "a/b", "x.git", "a%2f"])
def test_invalid_repo(repo):
    with pytest.raises(McpGitHubError):
        validate_repo(repo)


def test_allowlist_parsing_and_refusal(monkeypatch):
    monkeypatch.setenv("MCP_GITHUB_REPOS", "Octo/Demo, bad-entry ,acme/api")
    monkeypatch.setenv("MCP_GITHUB_TOKEN", "x")
    assert allowed_repositories() == {"octo/demo", "acme/api"}
    with pytest.raises(McpGitHubError, match="not allowed"):
        McpGitHubClient().list_open_pull_requests("other", "repo")


def test_disabled_without_token(monkeypatch):
    monkeypatch.setenv("MCP_GITHUB_REPOS", "octo/demo")
    monkeypatch.delenv("MCP_GITHUB_TOKEN", raising=False)
    with pytest.raises(McpGitHubError, match="disabled"):
        McpGitHubClient().create_branch("octo", "demo", "feature-x")
