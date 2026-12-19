"""Settings must fail safe and survive a corrupt file."""

from __future__ import annotations

import json

import pytest

from nexus.core.config import Config


def test_defaults_are_the_safe_side(tmp_path):
    cfg = Config(tmp_path / "nexus.json")
    assert cfg.get("offline") is True
    assert cfg.get("tools.shell_enabled") is False
    assert cfg.get("tools.confirm_dangerous") is True


def test_roundtrip_persistence(tmp_path):
    path = tmp_path / "nexus.json"
    cfg = Config(path)
    cfg.set("model.name", "qwen2.5:0.5b")
    cfg.set("agent.max_steps", 12)
    cfg.save()

    reloaded = Config(path)
    assert reloaded.get("model.name") == "qwen2.5:0.5b"
    assert reloaded.get("agent.max_steps") == 12


def test_unknown_keys_in_file_are_ignored(tmp_path):
    path = tmp_path / "nexus.json"
    path.write_text(json.dumps({"model": {"name": "m", "bogus": 1},
                                "extra": True}), encoding="utf-8")
    cfg = Config(path)
    assert cfg.get("model.name") == "m"
    assert cfg.get("extra") is None


def test_corrupt_file_falls_back_to_defaults(tmp_path):
    path = tmp_path / "nexus.json"
    path.write_text("{not json", encoding="utf-8")
    cfg = Config(path)
    assert cfg.get("offline") is True


def test_setting_rejects_unknown_key(tmp_path):
    cfg = Config(tmp_path / "nexus.json")
    with pytest.raises(KeyError):
        cfg.set("nope.nope", 1)


def test_bool_setting_rejects_non_bool(tmp_path):
    cfg = Config(tmp_path / "nexus.json")
    with pytest.raises(TypeError):
        cfg.set("offline", "yes")


# ---------------------------------------------------------------- provenance
def test_save_writes_only_what_was_chosen(tmp_path):
    """Auto-tuning must not be mistaken for a preference on the next start."""
    path = tmp_path / "nexus.json"
    cfg = Config(path)
    cfg.set("ui.language", "en")
    cfg.save()

    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored == {"ui": {"language": "en"}}


def test_a_tuned_value_is_not_explicit(tmp_path):
    cfg = Config(tmp_path / "nexus.json")
    assert cfg.is_explicit("agent.max_steps") is False
    cfg.set("agent.max_steps", 40)
    assert cfg.is_explicit("agent.max_steps") is True


def test_loaded_values_count_as_explicit(tmp_path):
    path = tmp_path / "nexus.json"
    path.write_text(json.dumps({"agent": {"max_steps": 5}}), encoding="utf-8")
    assert Config(path).is_explicit("agent.max_steps") is True
