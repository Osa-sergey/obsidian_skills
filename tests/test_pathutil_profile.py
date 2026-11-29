from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest

from obsidian_common import pathutil, profile
from conftest import write_profile


def test_normalize_basename_nfc_and_casefold():
    nfc = unicodedata.normalize("NFC", "Ёлка.md")
    nfd = unicodedata.normalize("NFD", "Ёлка.md")
    assert nfc != nfd
    assert pathutil.normalize_basename(nfc) == pathutil.normalize_basename(nfd)
    assert pathutil.normalize_basename("RAG.md") == pathutil.normalize_basename("rag.MD")


def test_is_excluded_defaults_nested_and_include():
    scope = profile.ScopeConfig(include=["notes"], exclude=[".obsidian", "files"])
    assert pathutil.is_excluded(".obsidian/app.json", scope) is True
    assert pathutil.is_excluded("notes/files/pic.png", scope) is True
    assert pathutil.is_excluded("other/note.md", scope) is True
    assert pathutil.is_excluded("notes/ok.md", scope) is False


def test_classify_navigation_name_compliant_and_legacy():
    naming = profile.NamingConfig()
    c_moc = pathutil.classify_navigation_name("MOC_RAG", naming)
    assert (c_moc.kind, c_moc.compliant, c_moc.stem_without_prefix) == ("moc", True, "RAG")

    c_hub = pathutil.classify_navigation_name("HUB_Workflow", naming)
    assert (c_hub.kind, c_hub.compliant, c_hub.stem_without_prefix) == ("hub", True, "Workflow")

    c_legacy = pathutil.classify_navigation_name("MOC Python", naming)
    assert (c_legacy.kind, c_legacy.compliant, c_legacy.legacy_pattern) == ("moc", False, "MOC ")

    c_plain = pathutil.classify_navigation_name("GraphRAG", naming)
    assert c_plain.kind is None


def test_find_basename_collisions():
    collisions = pathutil.find_basename_collisions([
        "a/Note.md", "b/note.md", "c/Unique.md",
    ])
    assert list(collisions.keys()) == ["note.md"]
    assert collisions["note.md"] == ["a/Note.md", "b/note.md"]


def test_resolve_profile_explicit_env_project_link_and_errors(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    prof_file = write_profile(vault, tmp_path / "p.yaml")

    # 1. explicit file
    loaded = profile.resolve_profile(explicit=str(prof_file))
    assert loaded.vault_id == "test-vault"
    assert loaded.vault_path == vault

    # 2. env var
    monkeypatch.setenv("OBSIDIAN_VAULT_PROFILE", str(prof_file))
    loaded_env = profile.resolve_profile()
    assert loaded_env.vault_id == "test-vault"
    monkeypatch.delenv("OBSIDIAN_VAULT_PROFILE")

    # 3. project inline .claude/obsidian-vault.yaml walking upward
    proj = tmp_path / "project"
    sub = proj / "a" / "b"
    sub.mkdir(parents=True)
    link_file = proj / ".claude" / "obsidian-vault.yaml"
    link_file.parent.mkdir()
    link_file.write_text(f"vault_id: inline-v\nvault_path: {vault}\n", encoding="utf-8")
    loaded_proj = profile.resolve_profile(cwd=sub)
    assert loaded_proj.vault_id == "inline-v"

    # 4. nonexistent vault_path raises ProfileError
    bad_prof = tmp_path / "bad.yaml"
    bad_prof.write_text(f"vault_id: x\nvault_path: {tmp_path / 'nope'}\n", encoding="utf-8")
    with pytest.raises(profile.ProfileError):
        profile.load_profile(bad_prof)
