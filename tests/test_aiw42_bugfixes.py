"""Regression tests for AIW-42: 3 bugs found during the evergrove_vault run."""
from __future__ import annotations

import json
from pathlib import Path

from obsidian_common import linkgraph
from obsidian_common.profile import ScopeConfig

from conftest import REPO_ROOT, parse_json_stdout, run_skill_script, write_note


def test_cross_folder_canvas_wikilink_resolves_and_is_not_broken(tmp_vault):
    """Bug 1 (linkgraph.py:54): [[HUB RAG.canvas]] from another folder must resolve."""
    vault, profile_path = tmp_vault
    write_note(vault, "hubs/HUB RAG.canvas", json.dumps({"nodes": [], "edges": []}))
    write_note(vault, "hubs/HUB RAG.md", "# HUB RAG\n\nPaired markdown.\n")
    write_note(
        vault,
        "notes/Article.md",
        "See [[HUB RAG.canvas]], embed ![[HUB RAG.canvas]], and note [[HUB RAG]].\n",
    )

    scope = ScopeConfig()
    idx = linkgraph.build_basename_index(vault, scope)

    # Cross-folder .canvas link resolves uniquely
    res_canvas = linkgraph.resolve_link_target(vault, "HUB RAG.canvas", "notes/Article.md", idx)
    assert res_canvas.status == "resolved"
    assert res_canvas.path == "hubs/HUB RAG.canvas"

    # Bare [[HUB RAG]] still resolves uniquely to the .md file (no false ambiguity with .canvas)
    res_md = linkgraph.resolve_link_target(vault, "HUB RAG", "notes/Article.md", idx)
    assert res_md.status == "resolved"
    assert res_md.path == "hubs/HUB RAG.md"

    # find-broken CLI reports 0 broken links
    proc = run_skill_script("skills/obsidian-link/scripts/link.py", ["find-broken"], profile_path)
    assert proc.returncode == 0
    payload = parse_json_stdout(proc)
    assert payload["count"] == 0, payload["broken"]


def test_hub_validate_on_markdown_explains_to_pass_canvas(tmp_vault):
    """Bug 2 (hub.py validate): passing .md must give a clear error instead of 'invalid JSON'."""
    vault, profile_path = tmp_vault
    write_note(vault, "Hubs/HUB_Demo.md", "---\ntype: hub\n---\n# HUB — Demo\n")
    write_note(vault, "Hubs/HUB_Demo.canvas", json.dumps({"nodes": [], "edges": []}))

    proc = run_skill_script(
        "skills/obsidian-hub/scripts/hub.py",
        ["validate", "--path", "Hubs/HUB_Demo.md"],
        profile_path,
    )
    assert proc.returncode == 1
    payload = parse_json_stdout(proc)
    assert "invalid JSON" not in payload["error"]
    assert ".canvas" in payload["error"]
    assert payload.get("suggested_path") == "Hubs/HUB_Demo.canvas"


def test_qa_docstring_and_skill_do_not_claim_14_16_not_built():
    """Bug 3 (qa.py & SKILL.md): skills 14 (obsidian-retrieve) and 16 (obsidian-evidence) exist."""
    assert (REPO_ROOT / "skills/obsidian-retrieve/SKILL.md").is_file()
    assert (REPO_ROOT / "skills/obsidian-evidence/SKILL.md").is_file()

    qa_py = (REPO_ROOT / "skills/obsidian-qa/scripts/qa.py").read_text(encoding="utf-8")
    qa_skill = (REPO_ROOT / "skills/obsidian-qa/SKILL.md").read_text(encoding="utf-8")

    assert "not built in this project yet" not in qa_py
    assert "aren't built in this project yet" not in qa_skill
