from __future__ import annotations

import json

from obsidian_common import linkgraph
from obsidian_common.profile import ScopeConfig
from conftest import write_note


def test_resolve_link_target_modes_and_ambiguity(tmp_vault):
    vault, _ = tmp_vault
    write_note(vault, "a/SameDir.md", "# Same\n")
    write_note(vault, "a/Source.md", "# Source\n")
    write_note(vault, "b/Remote.md", "# Remote\n")
    write_note(vault, "b/Dup.md", "# Dup 1\n")
    write_note(vault, "c/Dup.md", "# Dup 2\n")
    write_note(vault, "hubs/Board.canvas", json.dumps({"nodes": [], "edges": []}))
    write_note(vault, "hubs/Board.md", "# Board\n")
    write_note(vault, "views/Items.base", "views: []\n")

    idx = linkgraph.build_basename_index(vault, ScopeConfig())

    # Same-file anchor
    assert linkgraph.resolve_link_target(vault, "", "a/Source.md", idx).path == "a/Source.md"
    # Same folder
    assert linkgraph.resolve_link_target(vault, "SameDir", "a/Source.md", idx).path == "a/SameDir.md"
    # Explicit path
    assert linkgraph.resolve_link_target(vault, "b/Remote", "a/Source.md", idx).path == "b/Remote.md"
    # Cross-folder .md via basename index
    assert linkgraph.resolve_link_target(vault, "Remote", "a/Source.md", idx).path == "b/Remote.md"
    # Cross-folder .canvas & .base via basename index without colliding with Board.md
    assert linkgraph.resolve_link_target(vault, "Board.canvas", "a/Source.md", idx).path == "hubs/Board.canvas"
    assert linkgraph.resolve_link_target(vault, "Board", "a/Source.md", idx).path == "hubs/Board.md"
    assert linkgraph.resolve_link_target(vault, "Items.base", "a/Source.md", idx).path == "views/Items.base"
    # Ambiguous duplicate
    amb = linkgraph.resolve_link_target(vault, "Dup", "a/Source.md", idx)
    assert amb.status == "ambiguous"
    assert sorted(amb.candidates) == ["b/Dup.md", "c/Dup.md"]
    # Missing
    assert linkgraph.resolve_link_target(vault, "NoSuchNote", "a/Source.md", idx).status == "not_found"


def test_duplicate_canvas_reports_ambiguous(tmp_vault):
    vault, _ = tmp_vault
    write_note(vault, "dir1/Shared.canvas", json.dumps({"nodes": [], "edges": []}))
    write_note(vault, "dir2/Shared.canvas", json.dumps({"nodes": [], "edges": []}))
    write_note(vault, "notes/Ref.md", "[[Shared.canvas]]\n")

    idx = linkgraph.build_basename_index(vault, ScopeConfig())
    res = linkgraph.resolve_link_target(vault, "Shared.canvas", "notes/Ref.md", idx)
    assert res.status == "ambiguous"
    assert sorted(res.candidates) == ["dir1/Shared.canvas", "dir2/Shared.canvas"]


def test_bfs_context_depth_traversal_exclude_embeds_and_broken(tmp_vault):
    vault, _ = tmp_vault
    write_note(vault, "notes/A.md", "Links [[B]], embed ![[Emb]], broken [[Ghost]], daily [[D1]].\n")
    write_note(vault, "notes/B.md", "Links [[C]].\n")
    write_note(vault, "notes/C.md", "Leaf.\n")
    write_note(vault, "notes/Emb.md", "Embedded note.\n")
    write_note(vault, "daily/D1.md", "Links [[Secret]].\n")
    write_note(vault, "notes/Secret.md", "Should not be expanded via daily/.\n")

    scope = ScopeConfig()
    res = linkgraph.bfs_context(
        vault, scope, start_paths=["notes/A.md"], direction="out",
        max_depth=2, max_notes=20, max_neighbors=10, include_embeds=False,
    )
    paths = [n.path for n in res.nodes]
    assert "notes/A.md" in paths
    assert "notes/B.md" in paths
    assert "notes/C.md" in paths
    # include_embeds=False skips Emb
    assert "notes/Emb.md" not in paths
    # daily/D1 is reached at depth 1 but not expanded (traversal_exclude) -> Secret not reached
    d1_node = next(n for n in res.nodes if n.path == "daily/D1.md")
    assert d1_node.stopped == "traversal_excluded_folder"
    assert "notes/Secret.md" not in paths
    # Broken link recorded
    assert any(b["target_raw"] == "Ghost" and b["reason"] == "not_found" for b in res.broken_links)

    # Starting directly from daily/D1 STILL expands it (C6 default)
    res_daily = linkgraph.bfs_context(
        vault, scope, start_paths=["daily/D1.md"], direction="out",
        max_depth=1, max_notes=10, max_neighbors=10,
    )
    assert "notes/Secret.md" in [n.path for n in res_daily.nodes]
