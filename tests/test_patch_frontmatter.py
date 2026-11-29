from __future__ import annotations

import pytest

from obsidian_common import frontmatter_ops as fm, markdown as md, patch as p
from conftest import write_note


def test_merge_serialize_and_validate_frontmatter():
    existing = {
        "type": "concept",
        "status": "draft",
        "tags": ["rag", "llm"],
        "custom_field": "keep-me",
    }
    merged = fm.merge_frontmatter(existing, {"status": "active", "tags": ["llm", "graph"]})
    assert merged["status"] == "active"
    assert merged["tags"] == ["rag", "llm", "graph"]
    assert merged["custom_field"] == "keep-me"

    serialized = fm.serialize_frontmatter(merged)
    assert "  - rag" in serialized  # indented list format
    reparsed = md.parse_frontmatter(serialized + "\n# Body\n")
    assert reparsed.meta == merged

    issues = fm.validate_frontmatter({"type": "weird", "status": "active", "tags": "not-a-list"})
    fields = {i.field for i in issues}
    assert {"type", "tags", "created", "updated"}.issubset(fields)
    assert all(i.severity == "warning" for i in issues)

    assert fm.suggest_tag_canonicalization("RAG-Graph", ["rag/graph", "python"]) == "rag/graph"
    assert fm.suggest_tag_canonicalization("brand-new", ["rag/graph"]) is None


def test_patch_create_replace_append_conflict_and_idempotency(tmp_vault):
    vault, _ = tmp_vault

    # create_file
    create_patch = p.propose_create_file(
        vault, "notes/New.md",
        "---\ntype: concept\nstatus: draft\ntags:\n  - ai\ncreated: 2026-11-29\nupdated: 2026-11-29\n---\n\n"
        "## Intro\n\nInitial intro.\n\n## Details\n\nInitial details.\n",
    )
    rec = p.apply_patch(vault, create_patch)
    assert rec.status == "applied"
    # Second apply on existing file -> conflict
    assert p.apply_patch(vault, create_patch).status == "conflict"

    # Region-scoped freshness: edit Details while a patch for Intro is pending -> Intro still applies!
    p_intro = p.propose_replace_section(vault, "notes/New.md", "Intro", "## Intro\n\nUpdated intro.\n")
    p_details = p.propose_append_section(vault, "notes/New.md", "Details", "Extra detail.")
    assert p.apply_patch(vault, p_details).status == "applied"
    assert p.apply_patch(vault, p_intro).status == "applied"

    # Re-applying stale p_intro after another edit to Intro -> conflict
    p_intro2 = p.propose_replace_section(vault, "notes/New.md", "Intro", "## Intro\n\nThird intro.\n")
    assert p.apply_patch(vault, p_intro2).status == "applied"
    assert p.apply_patch(vault, p_intro).status == "conflict"

    # append_subsection lands after existing child subsections
    p_sub_setup = p.propose_append_section(vault, "notes/New.md", "Stages", "### 1. One\n\nFirst.")
    assert p.apply_patch(vault, p_sub_setup).status == "applied"
    p_sub = p.propose_append_subsection(vault, "notes/New.md", "Stages", "### 2. Two\n\nSecond.")
    assert p.apply_patch(vault, p_sub).status == "applied"
    text = (vault / "notes/New.md").read_text(encoding="utf-8")
    assert text.index("### 1. One") < text.index("### 2. Two")


def test_patch_managed_block_yaml_merge_and_block_id(tmp_vault):
    vault, _ = tmp_vault
    write_note(
        vault,
        "notes/Doc.md",
        "---\ntype: concept\nstatus: draft\ntags:\n  - a\n---\n\n"
        "## Body\n\nA concrete paragraph to anchor.\n",
    )

    # managed block create -> update -> idempotent unchanged
    mb1 = p.propose_managed_block(vault, "notes/Doc.md", "toc", "- item 1", "test-skill", anchor_heading="Body")
    assert p.apply_patch(vault, mb1).status == "applied"
    mb2 = p.propose_managed_block(vault, "notes/Doc.md", "toc", "- item 1\n- item 2", "test-skill")
    assert p.apply_patch(vault, mb2).status == "applied"
    mb_same = p.propose_managed_block(vault, "notes/Doc.md", "toc", "- item 1\n- item 2", "test-skill")
    assert p.apply_patch(vault, mb_same).status == "unchanged"

    # yaml_merge preserves unknown/existing and unions tags
    ym = p.propose_yaml_merge(vault, "notes/Doc.md", {"status": "active", "tags": ["a", "b"]})
    assert p.apply_patch(vault, ym).status == "applied"
    meta = md.parse_frontmatter((vault / "notes/Doc.md").read_text(encoding="utf-8")).meta
    assert meta["status"] == "active"
    assert meta["tags"] == ["a", "b"]

    # ensure_block_id assigns once, second propose is a no-op with existing_id
    bid1 = p.propose_ensure_block_id(vault, "notes/Doc.md", "Body", "concrete paragraph")
    assert p.apply_patch(vault, bid1).status == "applied"
    assigned = bid1.params["new_id"]
    bid2 = p.propose_ensure_block_id(vault, "notes/Doc.md", "Body", "concrete paragraph")
    assert bid2.based_on is None
    assert bid2.params["existing_id"] == assigned
    assert p.apply_patch(vault, bid2).status == "unchanged"

    # serialization round-trip of Patch JSON
    rt = p.Patch.from_json(ym.to_json())
    assert rt.change_id == ym.change_id and rt.op == "yaml_merge"
