from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from conftest import REPO_ROOT, parse_json_stdout, run_skill_script, write_note, write_profile
from http_stubs import LocalServicesStub
from obsidian_common import write as write_mod


def test_write_primitives_atomic_diff_and_hashes(tmp_path):
    target = tmp_path / "sub" / "note.md"
    write_mod.atomic_write(target, "line 1\nline 2\n")
    assert target.read_text(encoding="utf-8") == "line 1\nline 2\n"
    # No leftover .tmp files
    assert list(target.parent.glob("*.tmp")) == []

    diff = write_mod.make_diff("a\nb\n", "a\nc\n", "note.md")
    assert "-b" in diff and "+c" in diff
    assert write_mod.region_hash("abc") == write_mod.region_hash("abc")
    assert len(write_mod.new_change_id()) == 12


def test_gap_search_cli_target_coverage_validate_and_render(tmp_path):
    with LocalServicesStub() as stub:
        vault = tmp_path / "vault"
        vault.mkdir()
        write_note(
            vault,
            "Hubs/HUB_RAG.md",
            "---\ntype: hub\npurpose: Learn RAG\nsummary: Route\nroute_type: learning\nterms:\n  - RAG\n  - RAPTOR\n---\n"
            "# HUB RAG\n\n## Этапы\n\n### 1. Основы\n\nИзучить базовый ретривал.\n\n### 2. Продвинутый\n\nRAPTOR и графы.\n",
        )
        write_note(
            vault,
            "Maps/MOC_RAG.md",
            "---\ntype: moc\nperspective: Architecture\nperspective_question: How do retrievers compare?\nterms:\n  - BM25\n---\n# MOC RAG\n",
        )
        write_note(
            vault,
            "notes/Source.md",
            "# Paper Notes\n\nParth Sarthi proposed RAPTOR recursive tree retrieval in 2024.\n",
        )
        prof_path = write_profile(
            vault,
            tmp_path / "profile.yaml",
            extra={"omnisearch": {"enabled": True, "host": stub.host, "port": stub.port, "timeout": 2.0}},
        )

        # read-target HUB & MOC & missing
        p_hub = run_skill_script(
            "skills/obsidian-gap-search/scripts/gap_search.py",
            ["read-target", "--hub", "Hubs/HUB_RAG.md"],
            prof_path,
        )
        assert p_hub.returncode == 0
        hub_data = parse_json_stdout(p_hub)
        assert [s["name"] for s in hub_data["stages"]] == ["1. Основы", "2. Продвинутый"]

        p_moc = run_skill_script(
            "skills/obsidian-gap-search/scripts/gap_search.py",
            ["read-target", "--moc", "Maps/MOC_RAG.md"],
            prof_path,
        )
        assert p_moc.returncode == 0
        assert parse_json_stdout(p_moc)["perspective"] == "Architecture"

        p_miss = run_skill_script(
            "skills/obsidian-gap-search/scripts/gap_search.py",
            ["read-target", "--hub", "Hubs/NoSuch.md"],
            prof_path,
        )
        assert p_miss.returncode == 1

        # check-coverage against live Omnisearch stub + vault_mismatch_warning
        terms_file = tmp_path / "terms.json"
        terms_file.write_text(json.dumps(["RAPTOR", "MissingTopic"]), encoding="utf-8")
        stub.state.omnisearch_hits = [
            {"path": "notes/Source.md", "basename": "Source", "vault": vault.name, "score": 50.0, "excerpt": "RAPTOR tree"}
        ]
        p_cov = run_skill_script(
            "skills/obsidian-gap-search/scripts/gap_search.py",
            ["check-coverage", "--terms-file", str(terms_file)],
            prof_path,
        )
        assert p_cov.returncode == 0
        cov = parse_json_stdout(p_cov)
        assert len(cov["results"]["RAPTOR"]) == 1
        assert cov["results"]["MissingTopic"] == []
        assert cov["vault_mismatch_warning"] is None

        # Foreign vault hits trigger vault_mismatch_warning
        stub.state.omnisearch_hits = [
            {"path": "notes/X.md", "basename": "X", "vault": "OtherVault", "score": 50.0, "excerpt": "RAPTOR"}
        ]
        p_cov_warn = run_skill_script(
            "skills/obsidian-gap-search/scripts/gap_search.py",
            ["check-coverage", "--terms-file", str(terms_file)],
            prof_path,
        )
        assert p_cov_warn.returncode == 0
        assert "OtherVault" in (parse_json_stdout(p_cov_warn)["vault_mismatch_warning"] or "")

        # validate-plan: valid verified author + duplicate warning
        valid_plan = [
            {
                "status": "planned",
                "priority": 1,
                "research_question": "How does RAPTOR cluster nodes?",
                "query_text": "Parth Sarthi RAPTOR clustering",
                "language": "en",
                "purpose": "Fill clustering detail",
                "expected_source_type": "paper",
                "stop_criterion": "original paper section 3 read",
                "author": "Parth Sarthi",
                "author_source_path": "notes/Source.md",
                "author_source_quote": "Parth Sarthi proposed RAPTOR recursive tree retrieval in 2024.",
            }
        ]
        plan_ok = tmp_path / "plan_ok.json"
        plan_ok.write_text(json.dumps(valid_plan), encoding="utf-8")
        p_val_ok = run_skill_script(
            "skills/obsidian-gap-search/scripts/gap_search.py",
            ["validate-plan", "--plan-file", str(plan_ok)],
            prof_path,
        )
        assert p_val_ok.returncode == 0
        assert parse_json_stdout(p_val_ok)["ok"] is True

        # Render valid plan + gaps
        gaps_file = tmp_path / "gaps.json"
        gaps_file.write_text(
            json.dumps([{"topic_or_question": "Clustering", "gap_type": "missing", "confidence": "high"}]),
            encoding="utf-8",
        )
        p_ren = run_skill_script(
            "skills/obsidian-gap-search/scripts/gap_search.py",
            ["render", "--gaps-file", str(gaps_file), "--plan-file", str(plan_ok)],
            prof_path,
        )
        assert p_ren.returncode == 0
        assert "Parth Sarthi" in p_ren.stdout and "status: planned" in p_ren.stdout

        # Invalid plan: guessed author + wrong status -> rejected by validate-plan (rc=1) and render (rc=2)
        bad_plan = [
            {
                "status": "searched",
                "research_question": "Q",
                "query_text": "Jane Doe RAPTOR",
                "language": "en",
                "purpose": "p",
                "expected_source_type": "paper",
                "stop_criterion": "s",
                "author": "Jane Doe",
                "author_source_path": "notes/Source.md",
                "author_source_quote": "Parth Sarthi proposed RAPTOR",
            }
        ]
        plan_bad = tmp_path / "plan_bad.json"
        plan_bad.write_text(json.dumps(bad_plan), encoding="utf-8")
        p_val_bad = run_skill_script(
            "skills/obsidian-gap-search/scripts/gap_search.py",
            ["validate-plan", "--plan-file", str(plan_bad)],
            prof_path,
        )
        assert p_val_bad.returncode == 1
        msgs = " ".join(i["message"] for i in parse_json_stdout(p_val_bad)["issues"])
        assert "planned" in msgs and "REQ-RET-0005" in msgs

        p_ren_bad = run_skill_script(
            "skills/obsidian-gap-search/scripts/gap_search.py",
            ["render", "--gaps-file", str(gaps_file), "--plan-file", str(plan_bad)],
            prof_path,
        )
        assert p_ren_bad.returncode == 2


def test_research_note_cli_all_subcommands(tmp_vault, tmp_path):
    vault, prof_path = tmp_vault
    write_note(vault, "notes/A.md", "# A\n\n## Суть\n\nФакт А.\n")

    # fragment
    p_fr = run_skill_script(
        "skills/obsidian-research/scripts/research_note.py",
        ["fragment", "--path", "notes/A.md", "--heading", "Суть", "--format", "json"],
        prof_path,
    )
    assert p_fr.returncode == 0
    assert "Факт А." in parse_json_stdout(p_fr)["text"]

    # dedup-sources (URL confirmed + title heuristic)
    sources_file = tmp_path / "sources.json"
    sources_file.write_text(
        json.dumps([
            {"path": "notes/A.md", "source_url": "https://www.Example.org/paper/"},
            {"path": "notes/B.md", "source_url": "https://example.org/paper"},
            {"path": "notes/C.md", "title": "Same Book"},
            {"path": "notes/D.md", "title": "  same   book "},
        ]),
        encoding="utf-8",
    )
    p_dd = run_skill_script(
        "skills/obsidian-research/scripts/research_note.py",
        ["dedup-sources", "--sources", str(sources_file), "--format", "json"],
        prof_path,
    )
    assert p_dd.returncode == 0
    groups = parse_json_stdout(p_dd)["duplicate_groups"]
    assert len(groups) == 2
    assert any(g["confirmed_same_source"] is True and g["count"] == 2 for g in groups)
    assert any(g["confirmed_same_source"] is False and g["count"] == 2 for g in groups)

    # validate: grounded vs missing heading
    ev_ok = tmp_path / "ev.json"
    ev_ok.write_text(json.dumps([{"claim": "C1", "path": "notes/A.md", "heading": "Суть"}]), encoding="utf-8")
    p_vo = run_skill_script(
        "skills/obsidian-research/scripts/research_note.py",
        ["validate", "--evidence", str(ev_ok), "--format", "json"],
        prof_path,
    )
    assert p_vo.returncode == 0 and parse_json_stdout(p_vo)["all_grounded"] is True

    ev_bad = tmp_path / "ev_bad.json"
    ev_bad.write_text(json.dumps([{"claim": "C2", "path": "notes/A.md", "heading": "НетТакого"}]), encoding="utf-8")
    p_vb = run_skill_script(
        "skills/obsidian-research/scripts/research_note.py",
        ["validate", "--evidence", str(ev_bad), "--format", "json"],
        prof_path,
    )
    assert p_vb.returncode == 1 and parse_json_stdout(p_vb)["all_grounded"] is False

    # render stdout, --out write, refuse overwrite without --overwrite, allow with --overwrite
    findings = tmp_path / "findings.json"
    findings.write_text(
        json.dumps({
            "created": "2026-11-29",
            "suti": "Краткая суть.",
            "findings": ["Находка 1"],
            "claim_evidence_map": [{"claim": "C1", "source": "notes/A.md", "fragment": "Суть", "directness": "direct"}],
        }),
        encoding="utf-8",
    )
    p_out = run_skill_script(
        "skills/obsidian-research/scripts/research_note.py",
        ["render", "--findings", str(findings), "--out", "PARA/Research - Test.md"],
        prof_path,
    )
    assert p_out.returncode == 0
    assert (vault / "PARA/Research - Test.md").is_file()
    assert "index_dirty" in p_out.stdout
    assert "не реализован" not in p_out.stdout

    p_no_ow = run_skill_script(
        "skills/obsidian-research/scripts/research_note.py",
        ["render", "--findings", str(findings), "--out", "PARA/Research - Test.md"],
        prof_path,
    )
    assert p_no_ow.returncode == 2

    p_ow = run_skill_script(
        "skills/obsidian-research/scripts/research_note.py",
        ["render", "--findings", str(findings), "--out", "PARA/Research - Test.md", "--overwrite"],
        prof_path,
    )
    assert p_ow.returncode == 0


def test_workflow_cli_list_skills_and_summarize_run(tmp_path):
    p_list = run_skill_script("skills/obsidian-workflow/scripts/workflow.py", ["list-skills", "--format", "json"])
    assert p_list.returncode == 0
    ldata = parse_json_stdout(p_list)
    assert ldata["built_count"] == 17
    unbuilt = {s["name"] for s in ldata["skills"] if not s["built"]}
    assert unbuilt == {"obsidian-query", "obsidian-query-builder"}

    # All applied -> all_ok=True, index_dirty=True
    rec_ok = tmp_path / "ok.json"
    rec_ok.write_text(json.dumps([{"path": "notes/A.md", "operation": "create", "status": "applied", "detail": "ok"}]), encoding="utf-8")
    p_ok = run_skill_script(
        "skills/obsidian-workflow/scripts/workflow.py",
        ["summarize-run", "--records-file", str(rec_ok), "--format", "json"],
    )
    assert p_ok.returncode == 0
    sok = parse_json_stdout(p_ok)
    assert sok["all_ok"] is True and sok["index_dirty"] is True

    # Partial failure -> rc=1, all_ok=False, markdown warning
    rec_mix = tmp_path / "mix.json"
    rec_mix.write_text(
        json.dumps([
            {"path": "notes/A.md", "operation": "revise", "status": "applied", "detail": "ok"},
            {"path": "notes/B.md", "operation": "revise", "status": "conflict", "detail": "stale hash"},
        ]),
        encoding="utf-8",
    )
    p_mix = run_skill_script(
        "skills/obsidian-workflow/scripts/workflow.py",
        ["summarize-run", "--records-file", str(rec_mix)],
    )
    assert p_mix.returncode == 1
    assert "Пакет не полностью применён" in p_mix.stdout

    # Unchanged only -> index_dirty=False
    rec_unch = tmp_path / "unch.json"
    rec_unch.write_text(json.dumps([{"path": "notes/A.md", "operation": "revise", "status": "unchanged"}]), encoding="utf-8")
    p_unch = run_skill_script(
        "skills/obsidian-workflow/scripts/workflow.py",
        ["summarize-run", "--records-file", str(rec_unch), "--format", "json"],
    )
    assert p_unch.returncode == 0
    assert parse_json_stdout(p_unch)["index_dirty"] is False


def test_write_skills_apply_flows_and_clean_index_dirty_messages(tmp_vault, tmp_path):
    vault, prof_path = tmp_vault
    write_note(vault, "notes/Base.md", "---\ntype: concept\nstatus: draft\ntags:\n  - ai\n---\n\n## Суть\n\nБаза.\n")

    # author.py new --apply
    p_auth = run_skill_script(
        "skills/obsidian-author/scripts/author.py",
        ["new", "--title", "Fresh Note", "--folder", "notes", "--type", "concept", "--suti", "Новая заметка.", "--apply"],
        prof_path,
    )
    assert p_auth.returncode == 0, p_auth.stderr
    assert (vault / "notes/Fresh Note.md").is_file()
    assert "index_dirty: run obsidian-index-sync" in p_auth.stderr
    assert "not built" not in p_auth.stderr

    # link.py propose + apply
    link_prop = tmp_path / "link_prop.json"
    p_lp = run_skill_script(
        "skills/obsidian-link/scripts/link.py",
        [
            "propose", "--source", "notes/Base.md", "--target", "notes/Fresh Note.md",
            "--relation", "clarifies", "--reason", "Fresh Note expands on Base", "--out", str(link_prop),
        ],
        prof_path,
    )
    assert p_lp.returncode == 0, p_lp.stderr
    p_la = run_skill_script(
        "skills/obsidian-link/scripts/link.py",
        ["apply", "--proposal", str(link_prop)],
        prof_path,
    )
    assert p_la.returncode == 0, p_la.stderr
    assert "[[notes/Fresh Note]]" in (vault / "notes/Base.md").read_text(encoding="utf-8")
    assert "index_dirty: run obsidian-index-sync" in p_la.stderr
    assert "not built" not in p_la.stderr

    # metadata.py propose + apply
    meta_updates = tmp_path / "meta_updates.json"
    meta_updates.write_text(json.dumps({"status": "active", "tags": ["ai", "rag"]}), encoding="utf-8")
    meta_prop = tmp_path / "meta_prop.json"
    p_mp = run_skill_script(
        "skills/obsidian-metadata/scripts/metadata.py",
        ["propose", "--path", "notes/Base.md", "--updates-file", str(meta_updates), "--out", str(meta_prop)],
        prof_path,
    )
    assert p_mp.returncode == 0, p_mp.stderr
    p_ma = run_skill_script(
        "skills/obsidian-metadata/scripts/metadata.py",
        ["apply", "--proposal", str(meta_prop)],
        prof_path,
    )
    assert p_ma.returncode == 0, p_ma.stderr
    assert "status: active" in (vault / "notes/Base.md").read_text(encoding="utf-8")
    assert "index_dirty: run obsidian-index-sync" in p_ma.stderr
    assert "not built" not in p_ma.stderr

    # moc.py new --apply + add-article --apply + list-hierarchy
    p_mn = run_skill_script(
        "skills/obsidian-moc/scripts/moc.py",
        [
            "new", "--title", "AI Systems", "--folder", "Maps",
            "--perspective", "architecture",
            "--perspective-question", "How are AI systems structured?",
            "--summary", "Architecture map for AI systems",
            "--apply",
        ],
        prof_path,
    )
    assert p_mn.returncode == 0, p_mn.stderr
    assert (vault / "Maps/MOC_AI Systems.md").is_file()
    assert "index_dirty: run obsidian-index-sync" in p_mn.stderr
    assert "not built" not in p_mn.stderr

    p_madd = run_skill_script(
        "skills/obsidian-moc/scripts/moc.py",
        ["add-article", "--moc", "Maps/MOC_AI Systems.md", "--article", "notes/Base.md", "--annotation", "core", "--apply"],
        prof_path,
    )
    assert p_madd.returncode == 0, p_madd.stderr
    assert "[[notes/Base]]" in (vault / "Maps/MOC_AI Systems.md").read_text(encoding="utf-8")
    assert "index_dirty: run obsidian-index-sync" in p_madd.stderr
    assert "not built" not in p_madd.stderr

    p_mh = run_skill_script(
        "skills/obsidian-moc/scripts/moc.py",
        ["list-hierarchy"],
        prof_path,
    )
    assert p_mh.returncode == 0, p_mh.stderr
    assert "Maps/MOC_AI Systems.md" in p_mh.stdout


def test_search_cli_with_live_omnisearch_stub_and_vault_mismatch(tmp_path):
    with LocalServicesStub() as stub:
        vault = tmp_path / "RealVaultName"
        vault.mkdir()
        write_note(vault, "notes/Hit.md", "# Hit\n\nBody text.\n")
        prof_path = write_profile(
            vault,
            tmp_path / "profile.yaml",
            extra={
                "vault_id": "nickname-different-from-folder",
                "omnisearch": {"enabled": True, "host": stub.host, "port": stub.port, "timeout": 2.0},
            },
        )
        # Omnisearch reports folder basename ("RealVaultName"), not vault_id nickname
        stub.state.omnisearch_hits = [
            {"path": "notes/Hit.md", "basename": "Hit", "vault": "RealVaultName", "score": 77.0, "excerpt": "<b>Hit</b> body"}
        ]
        p = run_skill_script(
            "skills/obsidian-search/scripts/search.py",
            ["--query", "Hit", "--format", "json"],
            prof_path,
        )
        assert p.returncode == 0, p.stderr
        data = parse_json_stdout(p)
        assert data["omnisearch_unavailable"] is False
        assert data["used_fallback"] is False
        assert data["results"][0]["path"] == "notes/Hit.md"
        assert data["results"][0]["match_type"] == "exact_filename"

        # Foreign vault only -> vault_mismatch_warning surfaced
        stub.state.omnisearch_hits = [
            {"path": "notes/Foreign.md", "basename": "Foreign", "vault": "WrongVault", "score": 80.0, "excerpt": "Foreign"}
        ]
        p2 = run_skill_script(
            "skills/obsidian-search/scripts/search.py",
            ["--query", "Foreign", "--format", "json"],
            prof_path,
        )
        assert p2.returncode == 0, p2.stderr
        data2 = parse_json_stdout(p2)
        assert "WrongVault" in (data2.get("vault_mismatch_warning") or "")


def test_obsidian_vault_bin_cli_isolated_home(tmp_path):
    """Exercise every subcommand of bin/obsidian-vault with HOME redirected
    to tmp_path so the user's real ~/.claude directory is never touched."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    vault = tmp_path / "MyVault"
    (vault / ".obsidian" / "plugins" / "omnisearch").mkdir(parents=True)
    (vault / ".obsidian" / "community-plugins.json").write_text(json.dumps(["omnisearch"]), encoding="utf-8")
    project = tmp_path / "my-project"
    project.mkdir()

    env = {**os.environ, "HOME": str(fake_home)}

    def run_bin(*args: str):
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "bin/obsidian-vault"), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    with LocalServicesStub() as stub:
        # 1. register
        p_reg = run_bin("register", "work", "--path", str(vault), "--port", str(stub.port))
        assert p_reg.returncode == 0, p_reg.stderr
        assert (fake_home / ".claude/obsidian/vaults/work.yaml").is_file()

        # Re-register without --force refuses
        assert run_bin("register", "work", "--path", str(vault)).returncode == 2
        assert run_bin("register", "work", "--path", str(vault), "--port", str(stub.port), "--force").returncode == 0

        # 2. list (Omnisearch stub reachable)
        p_list = run_bin("list")
        assert p_list.returncode == 0
        assert "omnisearch OK" in p_list.stdout

        # 3. connect
        p_conn = run_bin("connect", "work", "--project", str(project))
        assert p_conn.returncode == 0, p_conn.stderr
        assert (project / ".claude/obsidian-vault.yaml").read_text(encoding="utf-8").strip() == "vault: work"
        assert run_bin("connect", "work", "--project", str(project)).returncode == 2
        assert run_bin("connect", "missing", "--project", str(project)).returncode == 2

        # 4. doctor (all OK while stub is running)
        p_doc = run_bin("doctor", "work")
        assert p_doc.returncode == 0, p_doc.stdout
        assert "filesystem: OK" in p_doc.stdout
        assert "reachable" in p_doc.stdout
        assert "plugin omnisearch enabled: True" in p_doc.stdout

        # 5. install-skills into isolated fake_home/.claude/skills
        p_inst = run_bin("install-skills")
        assert p_inst.returncode == 0, p_inst.stderr
        linked = list((fake_home / ".claude/skills").iterdir())
        assert len(linked) == 17
        assert all(p.is_symlink() for p in linked)
        # Idempotent second run
        p_inst2 = run_bin("install-skills")
        assert p_inst2.returncode == 0 and "already linked" in p_inst2.stdout

    # After stub closes, doctor reports UNREACHABLE and returns rc=1
    p_doc_down = run_bin("doctor", "work")
    assert p_doc_down.returncode == 1
    assert "UNREACHABLE" in p_doc_down.stdout


def test_no_stale_not_built_claims_for_implemented_skills():
    """Regression guard: none of the 17 built skills should be described as
    'not built' / 'не реализован' in scripts or SKILL.md files."""
    built_skills = [
        p.name for p in (REPO_ROOT / "skills").iterdir()
        if p.is_dir() and (p / "SKILL.md").is_file()
    ]
    assert len(built_skills) == 17

    stale_patterns = [
        re.compile(r"skill\s+18[^\n]*(not built|doesn't exist|не реализован)", re.IGNORECASE),
        re.compile(r"obsidian-index-sync[^\n]*(not built|doesn't exist|не реализован)", re.IGNORECASE),
        re.compile(r"obsidian-(retrieve|evidence|qa|semantic-search|gap-search)[^\n]*(not built|aren't built|isn't built)", re.IGNORECASE),
        re.compile(r"skill\s+1[34678][^\n]*(not built|aren't built|isn't built|does not exist yet)", re.IGNORECASE),
    ]
    offenders = []
    for path in list((REPO_ROOT / "skills").rglob("*.py")) + list((REPO_ROOT / "skills").rglob("SKILL.md")) + list((REPO_ROOT / "lib").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for pat in stale_patterns:
            m = pat.search(text)
            if m:
                offenders.append(f"{path.relative_to(REPO_ROOT)}: {m.group(0)!r}")
    assert offenders == [], f"Stale 'not built' notices found:\n" + "\n".join(offenders)
