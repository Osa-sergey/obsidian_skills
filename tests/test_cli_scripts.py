from __future__ import annotations

import json

from conftest import parse_json_stdout, run_skill_script, write_note


def test_search_offline_fallback_and_folder_listing(tmp_vault):
    vault, profile_path = tmp_vault
    write_note(
        vault,
        "notes/GraphRAG.md",
        "---\ntype: concept\ntitle: GraphRAG Overview\naliases:\n  - РАГ\ntags:\n  - rag\n---\n# GraphRAG\n",
    )
    write_note(vault, "notes/Other.md", "# Other\n")

    # Query via offline fallback (omnisearch.enabled = false in fixture)
    p_q = run_skill_script(
        "skills/obsidian-search/scripts/search.py",
        ["--query", "RAG", "--format", "json"],
        profile_path,
    )
    assert p_q.returncode == 0, p_q.stderr
    data = parse_json_stdout(p_q)
    assert any(r["path"] == "notes/GraphRAG.md" for r in data["results"])

    # Folder listing mode (REQ-RET-0003)
    p_f = run_skill_script(
        "skills/obsidian-search/scripts/search.py",
        ["--folder", "notes", "--format", "json"],
        profile_path,
    )
    assert p_f.returncode == 0, p_f.stderr
    fdata = parse_json_stdout(p_f)
    paths = {item["path"] for item in fdata["files"]}
    assert paths == {"notes/GraphRAG.md", "notes/Other.md"}


def test_fragment_reader_cli_read_preview_and_out_of_scope(tmp_vault):
    vault, profile_path = tmp_vault
    write_note(
        vault,
        "notes/Art.md",
        "---\ntype: concept\n---\n## Суть\n\nГлавная идея. Деталь.\n\n## Раздел\n\nСодержимое.\n",
    )
    write_note(vault, ".obsidian/cfg.md", "secret\n")

    p_read = run_skill_script(
        "skills/obsidian-fragment-reader/scripts/fragment_reader.py",
        ["read", "--path", "notes/Art.md", "--heading", "Раздел", "--format", "json"],
        profile_path,
    )
    assert p_read.returncode == 0
    assert "Содержимое." in parse_json_stdout(p_read)["text"]

    p_prev = run_skill_script(
        "skills/obsidian-fragment-reader/scripts/fragment_reader.py",
        ["preview", "--path", "notes/Art.md"],
        profile_path,
    )
    assert p_prev.returncode == 0
    assert "Главная идея." in p_prev.stdout

    p_oos = run_skill_script(
        "skills/obsidian-fragment-reader/scripts/fragment_reader.py",
        ["read", "--path", ".obsidian/cfg.md", "--line-range", "1-5", "--format", "json"],
        profile_path,
    )
    assert p_oos.returncode == 1
    assert parse_json_stdout(p_oos)["status"] == "out_of_scope"


def test_link_metadata_moc_context_and_qa_cli_end_to_end(tmp_vault, tmp_path):
    vault, profile_path = tmp_vault
    write_note(
        vault,
        "Maps/MOC_Root.md",
        "---\ntype: moc\nstatus: active\ntags:\n  - rag\ncreated: 2026-11-29\nupdated: 2026-11-29\n---\n# MOC Root\n",
    )
    write_note(
        vault,
        "notes/A.md",
        "---\ntype: concept\nstatus: active\ntags:\n  - rag\ncreated: 2026-11-29\nupdated: 2026-11-29\n---\n"
        "## Суть\n\nA ссылается на [[B]] и на [[Missing]].\n",
    )
    write_note(
        vault,
        "notes/B.md",
        "---\ntype: concept\nstatus: active\ntags:\n  - rag/graph\ncreated: 2026-11-29\nupdated: 2026-11-29\n---\n"
        "## Детали\n\nТочный факт из B.\n",
    )

    # link.py find-broken catches [[Missing]]
    p_fb = run_skill_script("skills/obsidian-link/scripts/link.py", ["find-broken"], profile_path)
    assert p_fb.returncode == 0
    fb = parse_json_stdout(p_fb)
    assert fb["count"] == 1 and fb["broken"][0]["target_raw"] == "Missing"

    # link.py check-existing
    p_ce = run_skill_script(
        "skills/obsidian-link/scripts/link.py",
        ["check-existing", "--source", "notes/A.md", "--target", "notes/B.md"],
        profile_path,
    )
    assert p_ce.returncode == 0
    assert parse_json_stdout(p_ce)["already_linked"] is True

    # metadata.py validate & check-tag
    p_mv = run_skill_script(
        "skills/obsidian-metadata/scripts/metadata.py",
        ["validate", "--path", "notes/B.md"],
        profile_path,
    )
    assert p_mv.returncode == 0
    assert parse_json_stdout(p_mv)["ok"] is True

    p_mt = run_skill_script(
        "skills/obsidian-metadata/scripts/metadata.py",
        ["check-tag", "--tag", "RAG-Graph"],
        profile_path,
    )
    assert p_mt.returncode == 0
    assert parse_json_stdout(p_mt)["existing_close_match"] == "rag/graph"

    # moc.py check-name
    p_moc = run_skill_script(
        "skills/obsidian-moc/scripts/moc.py",
        ["check-name", "--title", "Root"],
        profile_path,
    )
    assert p_moc.returncode == 1  # collides with Maps/MOC_Root.md
    assert parse_json_stdout(p_moc)["unique"] is False

    # context.py BFS JSON
    p_ctx = run_skill_script(
        "skills/obsidian-context/scripts/context.py",
        ["--start", "notes/A.md", "--direction", "out", "--depth", "1", "--format", "json"],
        profile_path,
    )
    assert p_ctx.returncode == 0, p_ctx.stderr
    ctx = parse_json_stdout(p_ctx)
    assert any(n["path"] == "notes/B.md" for n in ctx["nodes"])

    # qa.py budget + validate-evidence (valid & fabricated) + render
    p_bud = run_skill_script("skills/obsidian-qa/scripts/qa.py", ["budget"], profile_path)
    assert p_bud.returncode == 0
    assert parse_json_stdout(p_bud)["mode"] == "narrow"

    ev_ok = tmp_path / "ev_ok.json"
    ev_ok.write_text(
        json.dumps([
            {
                "question_part": "Факт B",
                "path": "notes/B.md",
                "heading": "Детали",
                "quote": "Точный факт из B.",
                "directness": "direct",
                "confidence": "high",
                "retrieval_method": "search",
            }
        ]),
        encoding="utf-8",
    )
    ans = tmp_path / "ans.json"
    ans.write_text(json.dumps({"question": "Что в B?", "answer": "Точный факт."}), encoding="utf-8")

    p_qval = run_skill_script(
        "skills/obsidian-qa/scripts/qa.py",
        ["validate-evidence", "--evidence-file", str(ev_ok)],
        profile_path,
    )
    assert p_qval.returncode == 0
    assert parse_json_stdout(p_qval)["ok"] is True

    p_qren = run_skill_script(
        "skills/obsidian-qa/scripts/qa.py",
        ["render", "--evidence-file", str(ev_ok), "--answer-file", str(ans)],
        profile_path,
    )
    assert p_qren.returncode == 0
    assert "### Основания" in p_qren.stdout

    ev_bad = tmp_path / "ev_bad.json"
    ev_bad.write_text(
        json.dumps([
            {
                "question_part": "Факт B",
                "path": "notes/B.md",
                "heading": "Детали",
                "quote": "Выдуманная цитата",
                "directness": "direct",
                "confidence": "high",
            }
        ]),
        encoding="utf-8",
    )
    p_qbad = run_skill_script(
        "skills/obsidian-qa/scripts/qa.py",
        ["render", "--evidence-file", str(ev_bad), "--answer-file", str(ans)],
        profile_path,
    )
    assert p_qbad.returncode == 2


def test_revise_and_author_cli_offline(tmp_vault, tmp_path):
    vault, profile_path = tmp_vault
    write_note(
        vault,
        "notes/Target.md",
        "---\ntype: concept\nstatus: draft\ntags:\n  - ai\ncreated: 2026-11-29\nupdated: 2026-11-29\n---\n\n"
        "## Overview\n\nOld text.\n",
    )
    write_note(vault, "notes/Referrer.md", "Points to [[Target]].\n")

    # author check-name catches collision with Target.md
    p_an = run_skill_script(
        "skills/obsidian-author/scripts/author.py",
        ["check-name", "--title", "Target"],
        profile_path,
    )
    assert p_an.returncode == 1
    assert parse_json_stdout(p_an)["unique"] is False

    # revise propose-rename finds Referrer.md
    p_ren = run_skill_script(
        "skills/obsidian-revise/scripts/revise.py",
        ["propose-rename", "--path", "notes/Target.md", "--new-name", "RenamedTarget"],
        profile_path,
    )
    assert p_ren.returncode == 0
    ren = parse_json_stdout(p_ren)
    assert ren["unique"] is True
    assert ren["files_referencing_old_path"] == ["notes/Referrer.md"]

    # revise propose + apply replace-section
    new_sec = tmp_path / "sec.md"
    new_sec.write_text("## Overview\n\nNew text.\n", encoding="utf-8")
    prop_file = tmp_path / "prop.json"
    p_pr = run_skill_script(
        "skills/obsidian-revise/scripts/revise.py",
        [
            "propose", "--path", "notes/Target.md", "--op", "replace-section",
            "--heading", "Overview", "--new-content-file", str(new_sec),
            "--out", str(prop_file),
        ],
        profile_path,
    )
    assert p_pr.returncode == 0, p_pr.stderr
    p_ap = run_skill_script(
        "skills/obsidian-revise/scripts/revise.py",
        ["apply", "--proposal", str(prop_file)],
        profile_path,
    )
    assert p_ap.returncode == 0, p_ap.stderr
    assert parse_json_stdout(p_ap)["status"] == "applied"
    assert "New text." in (vault / "notes/Target.md").read_text(encoding="utf-8")
