import json
import os
import stat

import pytest
from cryptography.fernet import Fernet

from models.grok_agent_registry import GrokAgentRegistry, GrokRegistryError
from models.json_storage import atomic_write_json


@pytest.fixture
def registry(tmp_path):
    reg = GrokAgentRegistry(path=tmp_path / "grok_agents.json")
    reg.set_alias("engineering", "aaaa1111-eng", name="Engineering")
    reg.set_alias("engineering-backup", "bbbb2222-bak", name="Backup")
    reg.set_alias("design", "cccc3333-des", name="Design team")
    return reg


def test_exact_alias_wins_over_partial(registry):
    assert registry.resolve("engineering") == "aaaa1111-eng"


def test_unique_partial_match(registry):
    assert registry.resolve("desig") == "cccc3333-des"


def test_ambiguous_partial_match_is_refused(registry):
    assert registry.resolve("eng") is None


def test_exact_display_name_and_registered_id(registry):
    assert registry.resolve("design team") == "cccc3333-des"
    assert registry.resolve("bbbb2222-bak") == "bbbb2222-bak"


def test_unregistered_uuid_is_not_resolved(registry):
    assert registry.resolve("0123456789abcdef0123456789abcdef") is None


def test_invalid_agent_id_rejected(registry):
    with pytest.raises(ValueError):
        registry.set_alias("x", "bad id with spaces")


def test_corrupted_registry_raises_and_is_not_overwritten(tmp_path):
    path = tmp_path / "grok_agents.json"
    path.write_text("{not json", encoding="utf-8")
    reg = GrokAgentRegistry(path=path)
    with pytest.raises(GrokRegistryError):
        reg.list_aliases()
    with pytest.raises(GrokRegistryError):
        reg.set_alias("eng", "aaaa1111-eng")
    assert path.read_text(encoding="utf-8") == "{not json"


def test_atomic_write_permissions_and_no_temp_left(tmp_path):
    path = tmp_path / "data.json"
    atomic_write_json(path, {"a": 1})
    assert json.loads(path.read_text()) == {"a": 1}
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["data.json"]


def test_token_store_corrupted_file_is_preserved(tmp_path, monkeypatch):
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    from models.token_store import TokenStore

    store = TokenStore(store_dir=tmp_path)
    user_file = tmp_path / "42.json"
    user_file.write_text("{broken", encoding="utf-8")
    assert store.save_token("42", "github", "ghp_x") is False
    assert store.get_token("42", "github") is None
    assert user_file.read_text(encoding="utf-8") == "{broken"


def test_token_store_roundtrip_is_atomic(tmp_path, monkeypatch):
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    from models.token_store import TokenStore

    store = TokenStore(store_dir=tmp_path)
    assert store.save_token("42", "github", "ghp_secret")
    assert store.get_token("42", "github") == "ghp_secret"
    assert stat.S_IMODE(os.stat(tmp_path / "42.json").st_mode) == 0o600
    assert "ghp_secret" not in (tmp_path / "42.json").read_text()
