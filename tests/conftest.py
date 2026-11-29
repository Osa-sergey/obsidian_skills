from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def write_note(vault: Path, rel_path: str, content: str) -> Path:
    full = vault / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8")
    return full


def write_profile(vault: Path, profile_path: Path, extra: dict | None = None) -> Path:
    data = {
        "vault_id": "test-vault",
        "vault_path": str(vault),
        "omnisearch": {"enabled": False, "host": "localhost", "port": 51361, "timeout": 1.0},
        "embeddings": {"enabled": False},
        "summarizer": {"enabled": False},
        "vectorstore": {"enabled": False, "mode": "local"},
        "scope": {
            "include": [],
            "exclude": [".obsidian", ".trash", ".git", ".DS_Store"],
            "traversal_exclude": ["day_notes", "daily", "archive"],
        },
        "term_variants": {
            "RAG": ["Retrieval-Augmented Generation", "РАГ"],
        },
    }
    if extra:
        data.update(extra)
    profile_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return profile_path


@pytest.fixture
def tmp_vault(tmp_path: Path):
    vault = tmp_path / "vault"
    vault.mkdir()
    profile_path = write_profile(vault, tmp_path / "profile.yaml")
    return vault, profile_path


def run_skill_script(script_rel: str, args: list[str], profile_path: Path | None = None):
    cmd = [sys.executable, str(REPO_ROOT / script_rel), *args]
    if profile_path is not None:
        cmd += ["--profile", str(profile_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return proc


def parse_json_stdout(proc: subprocess.CompletedProcess) -> dict:
    assert proc.stdout.strip(), f"empty stdout (rc={proc.returncode}, stderr={proc.stderr!r})"
    return json.loads(proc.stdout)
