from __future__ import annotations

import json

from obsidian_common import canvas as cv
from conftest import parse_json_stdout, run_skill_script, write_note


def test_parse_serialize_and_validate_canvas(tmp_vault):
    vault, _ = tmp_vault
    write_note(vault, "notes/Real.md", "# Real\n")

    assert cv.parse_canvas("").nodes == []
    assert cv.parse_canvas("not json").error is not None
    assert cv.parse_canvas("[1,2]").error is not None
    assert cv.parse_canvas('{"nodes": "bad", "edges": []}').error is not None

    nodes = [
        {"id": "n1", "type": "file", "file": "notes/Real.md", "x": 0, "y": 0, "width": 300, "height": 120},
        {"id": "n2", "type": "text", "text": "[[Real]]", "x": 400, "y": 0, "width": 300, "height": 120},
    ]
    edges = [{"id": "e1", "fromNode": "n1", "fromSide": "right", "toNode": "n2", "toSide": "left"}]
    raw = cv.serialize_canvas(nodes, edges)
    parsed = cv.parse_canvas(raw)
    assert parsed.error is None
    assert parsed.nodes == nodes
    assert parsed.edges == edges

    issues = cv.validate_canvas(vault, nodes, edges)
    assert not [i for i in issues if i.severity == "error"]

    # Broken edge + missing file + duplicate id caught
    bad_nodes = [
        {"id": "dup", "type": "file", "file": "notes/Missing.md", "x": 0, "y": 0, "width": 200, "height": 100},
        {"id": "dup", "type": "unknown_kind", "x": 0, "y": 0, "width": 200, "height": 100},
    ]
    bad_edges = [{"id": "e1", "fromNode": "dup", "toNode": "ghost"}]
    bad_issues = cv.validate_canvas(vault, bad_nodes, bad_edges)
    msgs = " | ".join(i.message for i in bad_issues)
    assert "duplicate node id" in msgs
    assert "does not exist" in msgs
    assert "unknown type" in msgs


def test_build_hub_layout_add_card_preserves_existing_and_renders_svg(tmp_vault):
    vault, _ = tmp_vault
    write_note(vault, "notes/Step1.md", "# Step 1\n")
    write_note(vault, "notes/Step2.md", "# Step 2\n")
    spec = {
        "stages": [
            {
                "id": "s1",
                "name": "Stage 1",
                "goal": "Prepare data",
                "cards": [{"note": "notes/Step1.md", "desc": "Base ingestion"}],
            },
            {
                "id": "s2",
                "name": "Stage 2",
                "goal": "Evaluate",
                "cards": [{"note": "notes/Step2.md", "desc": "Metrics"}],
            },
        ]
    }
    nodes, edges = cv.build_hub_layout(spec)
    assert len(nodes) > 0
    assert len(edges) >= 1

    # H9: add_card_near_group must not mutate existing node coordinates
    snapshot = [(n["id"], n["x"], n["y"], n["width"], n["height"]) for n in nodes]
    group = cv.find_group_by_label(nodes, "Stage 1")
    assert group is not None
    new_node = cv.add_card_near_group(nodes, group, {"text": "Extra note"})
    assert [(n["id"], n["x"], n["y"], n["width"], n["height"]) for n in nodes] == snapshot
    assert new_node["y"] >= group["y"] + group["height"]

    svg = cv.render_svg(nodes + [new_node], edges)
    assert svg.startswith("<svg") and "</svg>" in svg


def test_hub_cli_check_name_new_validate_and_preview(tmp_vault, tmp_path):
    vault, profile_path = tmp_vault
    write_note(vault, "notes/One.md", "# One\n")
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(
        json.dumps({
            "stages": [
                {
                    "name": "Start",
                    "goal": "Begin route",
                    "cards": [{"note": "notes/One.md", "desc": "First step"}],
                }
            ]
        }),
        encoding="utf-8",
    )

    # check-name unique
    p_chk = run_skill_script("skills/obsidian-hub/scripts/hub.py", ["check-name", "--title", "Pipeline"], profile_path)
    assert p_chk.returncode == 0
    assert parse_json_stdout(p_chk)["unique"] is True

    # new --apply creates both .md and .canvas
    p_new = run_skill_script(
        "skills/obsidian-hub/scripts/hub.py",
        [
            "new", "--title", "Pipeline", "--purpose", "Test route",
            "--summary", "Short summary", "--spec-file", str(spec_file), "--apply",
        ],
        profile_path,
    )
    assert p_new.returncode == 0, p_new.stderr
    assert (vault / "Hubs/HUB_Pipeline.md").is_file()
    assert (vault / "Hubs/HUB_Pipeline.canvas").is_file()

    # validate .canvas succeeds
    p_val = run_skill_script(
        "skills/obsidian-hub/scripts/hub.py",
        ["validate", "--path", "Hubs/HUB_Pipeline.canvas"],
        profile_path,
    )
    assert p_val.returncode == 0, p_val.stdout
    assert parse_json_stdout(p_val)["ok"] is True

    # validate .md without paired .canvas gives clean error without suggested_path
    write_note(vault, "Hubs/Solo.md", "# Solo\n")
    p_solo = run_skill_script(
        "skills/obsidian-hub/scripts/hub.py",
        ["validate", "--path", "Hubs/Solo.md"],
        profile_path,
    )
    assert p_solo.returncode == 1
    solo_payload = parse_json_stdout(p_solo)
    assert ".canvas" in solo_payload["error"]
    assert "suggested_path" not in solo_payload

    # preview renders SVG
    svg_out = tmp_path / "hub.svg"
    p_prev = run_skill_script(
        "skills/obsidian-hub/scripts/hub.py",
        ["preview", "--path", "Hubs/HUB_Pipeline.canvas", "--out", str(svg_out)],
        profile_path,
    )
    assert p_prev.returncode == 0
    assert svg_out.is_file() and "<svg" in svg_out.read_text(encoding="utf-8")
