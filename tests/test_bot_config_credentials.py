"""Exchange credential storage: encrypted-at-rest and environment override."""

import json

import pytest
from cryptography.fernet import Fernet

from trading import bot_config
from trading.bot_config import BotConfig, load_config, save_config


KEY = Fernet.generate_key()


@pytest.fixture(autouse=True)
def _fixed_encryption_key(monkeypatch):
    monkeypatch.setattr(bot_config, "get_encryption_key", lambda: KEY)
    monkeypatch.delenv(bot_config.ENV_API_KEY, raising=False)
    monkeypatch.delenv(bot_config.ENV_API_SECRET, raising=False)


def _path(tmp_path):
    return str(tmp_path / "bot_config.json")


def test_keys_are_stored_encrypted_not_plaintext(tmp_path):
    path = _path(tmp_path)
    assert save_config(BotConfig(api_key="KEY-PLAIN-123", api_secret="SECRET-PLAIN-456"), path)

    raw = open(path, encoding="utf-8").read()
    assert "KEY-PLAIN-123" not in raw
    assert "SECRET-PLAIN-456" not in raw

    loaded = load_config(path)
    assert loaded.api_key == "KEY-PLAIN-123"
    assert loaded.api_secret == "SECRET-PLAIN-456"


def test_environment_credentials_override_file_on_load(tmp_path, monkeypatch):
    path = _path(tmp_path)
    save_config(BotConfig(api_key="FILE-KEY", api_secret="FILE-SECRET"), path)

    monkeypatch.setenv(bot_config.ENV_API_KEY, "ENV-KEY")
    monkeypatch.setenv(bot_config.ENV_API_SECRET, "ENV-SECRET")

    loaded = load_config(path)
    assert loaded.api_key == "ENV-KEY"
    assert loaded.api_secret == "ENV-SECRET"


def test_environment_credentials_apply_when_no_file_exists(tmp_path, monkeypatch):
    monkeypatch.setenv(bot_config.ENV_API_KEY, "ENV-KEY")
    monkeypatch.setenv(bot_config.ENV_API_SECRET, "ENV-SECRET")

    loaded = load_config(_path(tmp_path))
    assert loaded.api_key == "ENV-KEY"
    assert loaded.api_secret == "ENV-SECRET"


def test_environment_credentials_are_never_written_to_disk(tmp_path, monkeypatch):
    path = _path(tmp_path)
    monkeypatch.setenv(bot_config.ENV_API_KEY, "ENV-KEY-XYZ")
    monkeypatch.setenv(bot_config.ENV_API_SECRET, "ENV-SECRET-XYZ")

    assert save_config(load_config(path), path)

    raw = open(path, encoding="utf-8").read()
    assert "ENV-KEY-XYZ" not in raw
    assert "ENV-SECRET-XYZ" not in raw
    data = json.loads(raw)
    assert "api_key" not in data and "api_key_encrypted" not in data
    assert "api_secret" not in data and "api_secret_encrypted" not in data


def test_save_with_env_keeps_previously_stored_encrypted_keys(tmp_path, monkeypatch):
    path = _path(tmp_path)
    save_config(BotConfig(api_key="FILE-KEY", api_secret="FILE-SECRET"), path)
    stored_before = json.load(open(path, encoding="utf-8"))

    monkeypatch.setenv(bot_config.ENV_API_KEY, "ENV-KEY")
    monkeypatch.setenv(bot_config.ENV_API_SECRET, "ENV-SECRET")
    assert save_config(load_config(path), path)

    stored_after = json.load(open(path, encoding="utf-8"))
    assert stored_after["api_key_encrypted"] == stored_before["api_key_encrypted"]
    assert stored_after["api_secret_encrypted"] == stored_before["api_secret_encrypted"]

    # Once the environment is cleared, the original file-stored keys come back.
    monkeypatch.delenv(bot_config.ENV_API_KEY)
    monkeypatch.delenv(bot_config.ENV_API_SECRET)
    restored = load_config(path)
    assert restored.api_key == "FILE-KEY"
    assert restored.api_secret == "FILE-SECRET"


def test_blank_environment_values_are_ignored(tmp_path, monkeypatch):
    path = _path(tmp_path)
    save_config(BotConfig(api_key="FILE-KEY", api_secret="FILE-SECRET"), path)

    monkeypatch.setenv(bot_config.ENV_API_KEY, "   ")
    monkeypatch.setenv(bot_config.ENV_API_SECRET, "")

    loaded = load_config(path)
    assert loaded.api_key == "FILE-KEY"
    assert loaded.api_secret == "FILE-SECRET"
