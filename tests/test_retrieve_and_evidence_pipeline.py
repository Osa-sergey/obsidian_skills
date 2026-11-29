from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import parse_json_stdout, run_skill_script, write_note, write_profile
from http_stubs import LocalServicesStub
from obsidian_common import indexing, retrieve
from obsidian_common.profile import load_profile


def _setup_pipeline_vault(tmp_path: Path, stub: LocalServicesStub, extra_override: dict | None = None):
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    write_note(
        vault,
        "notes/GraphRAG.md",
        "---\ntype: concept\ntitle: Microsoft GraphRAG\naliases:\n  - Graph RAG\n---\n"
        "# GraphRAG\n\n"
        "## Architecture\n\n"
        "GraphRAG builds hierarchical community summaries and links to [[HybridSearch]].\n",
    )
    write_note(
        vault,
        "notes/HybridSearch.md",
        "---\ntype: concept\ntitle: Hybrid Search\n---\n"
        "# HybridSearch\n\n"
        "## Overview\n\n"
        "Hybrid search combines lexical BM25 with dense embeddings.\n",
    )
    write_note(
        vault,
        "notes/Cooking.md",
        "---\ntype: concept\ntitle: Pasta Guide\n---\n"
        "# Cooking\n\n"
        "## Recipe\n\n"
        "Boil salted water for ten minutes and serve pasta hot.\n",
    )
    # Also a .canvas file so `sync.py full` exercises non-.md skipping
    write_note(vault, "maps/Board.canvas", json.dumps({"nodes": [], "edges": []}))

    qdir = tmp_path / "qdrant"
    extra = {
        "omnisearch": {"enabled": True, "host": stub.host, "port": stub.port, "timeout": 2.0},
        "vectorstore": {"enabled": True, "mode": "local", "path": str(qdir)},
        "embeddings": {"enabled": True, "host": stub.host, "port": stub.port, "model": "stub-emb"},
        "summarizer": {"enabled": True, "host": stub.host, "port": stub.port, "model": "stub-llm", "max_tokens": 512},
    }
    if extra_override:
        extra.update(extra_override)
    prof_path = write_profile(vault, tmp_path / "profile.yaml", extra=extra)
    return vault, prof_path, load_profile(prof_path)


def test_retrieve_library_narrow_deep_budget_and_skip_semantics(tmp_path):
    with LocalServicesStub(dim=16) as stub:
        vault, prof_path, profile = _setup_pipeline_vault(tmp_path, stub)
        # Index only GraphRAG.md and Cooking.md (leave HybridSearch.md discovered via graph neighbor in deep mode!)
        indexing.index_file(profile, "notes/GraphRAG.md", (vault / "notes/GraphRAG.md").read_text(encoding="utf-8"))
        indexing.index_file(profile, "notes/Cooking.md", (vault / "notes/Cooking.md").read_text(encoding="utf-8"))

        stub.state.omnisearch_hits = [
            {
                "path": "notes/GraphRAG.md",
                "basename": "GraphRAG",
                "vault": vault.name,
                "score": 85.0,
                "excerpt": "<b>GraphRAG</b> builds hierarchical community summaries",
            },
            {
                "path": "notes/OtherVaultNote.md",
                "basename": "OtherVaultNote",
                "vault": "CompletelyDifferentVault",
                "score": 99.0,
                "excerpt": "GraphRAG in another vault",
            },
        ]

        # Narrow mode: uses omnisearch + semantic, NO graph expansion
        res_narrow = retrieve.build_candidate_set(profile, ["GraphRAG community summaries"], mode="narrow", top_k=5)
        assert set(res_narrow.retrievers_used) == {"omnisearch", "semantic"}
        assert res_narrow.retrievers_skipped == {}
        assert res_narrow.candidates[0].source_path == "notes/GraphRAG.md"
        assert set(res_narrow.candidates[0].reasons) == {"omnisearch", "semantic"}
        assert all(c.source_path != "notes/HybridSearch.md" for c in res_narrow.candidates)

        # Deep mode: adds graph BFS neighbor HybridSearch.md linked from GraphRAG.md
        res_deep = retrieve.build_candidate_set(profile, ["GraphRAG community summaries"], mode="deep", top_k=5)
        assert set(res_deep.retrievers_used) == {"omnisearch", "semantic", "graph"}
        by_path = {c.source_path: c for c in res_deep.candidates}
        assert "notes/HybridSearch.md" in by_path
        hs = by_path["notes/HybridSearch.md"]
        assert hs.graph_distance == 1
        assert hs.graph_direction == "outlink"
        assert hs.reasons == ["graph:outlink"]

        # Vault mismatch warning when ALL Omnisearch hits belong to another vault
        stub.state.omnisearch_hits = [
            {
                "path": "notes/OnlyForeign.md",
                "basename": "OnlyForeign",
                "vault": "ForeignVault",
                "score": 99.0,
                "excerpt": "GraphRAG foreign hit",
            }
        ]
        res_warn = retrieve.build_candidate_set(profile, ["GraphRAG"], mode="narrow")
        assert res_warn.vault_mismatch_warning is not None
        assert "ForeignVault" in res_warn.vault_mismatch_warning

        # Tight budget truncation
        tight_prof = load_profile(
            write_profile(
                vault,
                tmp_path / "tight.yaml",
                extra={
                    "omnisearch": {"enabled": False},
                    "vectorstore": {"enabled": True, "mode": "local", "path": str(tmp_path / "qdrant")},
                    "embeddings": {"enabled": True, "host": stub.host, "port": stub.port},
                    "limits": {
                        "narrow": {"graph_depth": 1, "max_notes": 1, "max_neighbors": 2, "max_tokens": 50},
                        "deep": {"graph_depth": 2, "max_notes": 10, "max_neighbors": 5, "max_tokens": 5000},
                    },
                },
            )
        )
        res_tight = retrieve.build_candidate_set(tight_prof, ["GraphRAG"], mode="narrow", top_k=5)
        assert len(res_tight.candidates) == 1
        assert res_tight.budget_truncated is True
        assert any("cut by the narrow budget" in r for r in res_tight.recommendations)

        # vectorstore disabled + embeddings enabled -> skips semantic WITHOUT calling embeddings
        no_vs_prof = load_profile(
            write_profile(
                vault,
                tmp_path / "no_vs.yaml",
                extra={
                    "omnisearch": {"enabled": False},
                    "embeddings": {"enabled": True, "host": stub.host, "port": stub.port},
                    "vectorstore": {"enabled": False, "mode": "local"},
                },
            )
        )
        emb_before = len(stub.state.embed_requests)
        res_skip = retrieve.build_candidate_set(no_vs_prof, ["GraphRAG"], mode="narrow")
        assert res_skip.retrievers_used == []
        assert "vectorstore disabled" in res_skip.retrievers_skipped["semantic"]
        assert len(stub.state.embed_requests) == emb_before

        with pytest.raises(ValueError, match="narrow"):
            retrieve.build_candidate_set(profile, ["q"], mode="invalid")


def test_full_cli_pipeline_sync_semantic_retrieve_and_evidence(tmp_path):
    with LocalServicesStub(dim=16) as stub:
        vault, prof_path, _ = _setup_pipeline_vault(tmp_path, stub)
        stub.state.omnisearch_hits = [
            {
                "path": "notes/GraphRAG.md",
                "basename": "GraphRAG",
                "vault": vault.name,
                "score": 90.0,
                "excerpt": "GraphRAG builds hierarchical community summaries",
            }
        ]

        # 1. obsidian-index-sync full (indexes 3 .md files, skips Board.canvas)
        p_full = run_skill_script(
            "skills/obsidian-index-sync/scripts/sync.py",
            ["full", "--format", "json"],
            prof_path,
        )
        assert p_full.returncode == 0, p_full.stderr
        full_data = parse_json_stdout(p_full)
        assert full_data["index_dirty"] is False
        indexed_paths = {r["source_path"] for r in full_data["results"] if r["status"] == "indexed"}
        assert indexed_paths == {"notes/GraphRAG.md", "notes/HybridSearch.md", "notes/Cooking.md"}

        # 2. sync.py status confirms vectors exist
        p_st = run_skill_script(
            "skills/obsidian-index-sync/scripts/sync.py",
            ["status", "--paths", "notes/GraphRAG.md", "notes/Missing.md", "--format", "json"],
            prof_path,
        )
        assert p_st.returncode == 0, p_st.stderr
        st_rows = {r["source_path"]: r["vectors"] for r in parse_json_stdout(p_st)}
        assert st_rows["notes/GraphRAG.md"] >= 3
        assert st_rows["notes/Missing.md"] == 0

        # 3. sync.py resync (missing + non-.md) & resync-titles (alias + missing + ambiguous)
        p_res = run_skill_script(
            "skills/obsidian-index-sync/scripts/sync.py",
            ["resync", "--paths", "notes/GraphRAG.md", "maps/Board.canvas", "notes/Nope.md", "--format", "json"],
            prof_path,
        )
        assert p_res.returncode == 0, p_res.stderr
        res_by_path = {r["source_path"]: r["status"] for r in parse_json_stdout(p_res)["results"]}
        assert res_by_path == {
            "notes/GraphRAG.md": "indexed",
            "maps/Board.canvas": "not_indexable",
            "notes/Nope.md": "not_indexable",
        }

        write_note(vault, "dup/A.md", "---\ntitle: Shared Title\n---\n# A\n")
        write_note(vault, "dup/B.md", "---\ntitle: Shared Title\n---\n# B\n")
        p_tit = run_skill_script(
            "skills/obsidian-index-sync/scripts/sync.py",
            ["resync-titles", "--titles", "Graph RAG", "Shared Title", "NoSuchArticle", "--format", "json"],
            prof_path,
        )
        assert p_tit.returncode == 0, p_tit.stderr
        tit_results = parse_json_stdout(p_tit)["results"]
        assert tit_results[0]["source_path"] == "notes/GraphRAG.md" and tit_results[0]["status"] == "indexed"
        assert "ambiguous" in (tit_results[1]["error"] or "")
        assert "no matching file" in (tit_results[2]["error"] or "")

        # 4. obsidian-semantic-search search + expand
        p_sem = run_skill_script(
            "skills/obsidian-semantic-search/scripts/semantic_search.py",
            ["search", "--query", "GraphRAG hierarchical community summaries", "--top-k", "5", "--format", "json"],
            prof_path,
        )
        assert p_sem.returncode == 0, p_sem.stderr
        sem_data = parse_json_stdout(p_sem)
        assert sem_data["degraded"] is None
        assert sem_data["matches"][0]["source_path"] == "notes/GraphRAG.md"

        p_sem_art = run_skill_script(
            "skills/obsidian-semantic-search/scripts/semantic_search.py",
            ["search", "--query", "GraphRAG", "--node-levels", "article", "--using", "raw", "--format", "json"],
            prof_path,
        )
        assert p_sem_art.returncode == 0, p_sem_art.stderr
        art_matches = parse_json_stdout(p_sem_art)["matches"]
        assert art_matches and art_matches[0]["vector_used"] == "raw"
        child_ids = art_matches[0]["child_ids"]
        assert child_ids

        p_exp = run_skill_script(
            "skills/obsidian-semantic-search/scripts/semantic_search.py",
            ["expand", "--node-ids", *child_ids, "--format", "json"],
            prof_path,
        )
        assert p_exp.returncode == 0, p_exp.stderr
        exp_matches = parse_json_stdout(p_exp)["matches"]
        assert len(exp_matches) == len(child_ids)
        assert all(m["score"] == 1.0 for m in exp_matches)

        # 5. obsidian-retrieve search -> JSON -> obsidian-evidence fetch-from-candidates -> validate -> render
        p_ret = run_skill_script(
            "skills/obsidian-retrieve/scripts/retrieve.py",
            ["search", "--query", "GraphRAG community summaries", "--mode", "deep", "--format", "json"],
            prof_path,
        )
        assert p_ret.returncode == 0, p_ret.stderr
        cand_file = tmp_path / "candidates.json"
        cand_file.write_text(p_ret.stdout, encoding="utf-8")
        ret_data = json.loads(p_ret.stdout)
        assert "semantic" in ret_data["retrievers_used"]
        assert "omnisearch" in ret_data["retrievers_used"]
        assert "graph" in ret_data["retrievers_used"]

        p_fc = run_skill_script(
            "skills/obsidian-evidence/scripts/evidence.py",
            ["fetch-from-candidates", "--candidates-file", str(cand_file), "--format", "json"],
            prof_path,
        )
        assert p_fc.returncode == 0, p_fc.stderr
        fetched_file = tmp_path / "fetched.json"
        fetched_file.write_text(p_fc.stdout, encoding="utf-8")
        fetched = json.loads(p_fc.stdout)
        gr_frag = next(f for f in fetched["fragments"] if f["path"] == "notes/GraphRAG.md")
        assert gr_frag["status"] == "resolved"
        assert "GraphRAG builds hierarchical community summaries" in gr_frag["text"]

        ev_valid = tmp_path / "ev_valid.json"
        ev_valid.write_text(
            json.dumps([
                {
                    "claim": "GraphRAG builds community summaries",
                    "fragment_id": gr_frag["fragment_id"],
                    "quote": "GraphRAG builds hierarchical community summaries",
                    "directness": "direct",
                    "confidence": "high",
                    "retrieval_methods": ["omnisearch", "semantic"],
                }
            ]),
            encoding="utf-8",
        )
        p_ev_val = run_skill_script(
            "skills/obsidian-evidence/scripts/evidence.py",
            ["validate", "--fetched-file", str(fetched_file), "--evidence-file", str(ev_valid), "--format", "json"],
            prof_path,
        )
        assert p_ev_val.returncode == 0, p_ev_val.stderr
        assert parse_json_stdout(p_ev_val)["valid"] is True

        p_ev_ren = run_skill_script(
            "skills/obsidian-evidence/scripts/evidence.py",
            ["render", "--fetched-file", str(fetched_file), "--evidence-file", str(ev_valid)],
            prof_path,
        )
        assert p_ev_ren.returncode == 0, p_ev_ren.stderr
        assert "Total read cost:" in p_ev_ren.stdout

        # Fabricated quote rejected by validate & render
        ev_fake = tmp_path / "ev_fake.json"
        ev_fake.write_text(
            json.dumps([
                {
                    "claim": "Invented",
                    "fragment_id": gr_frag["fragment_id"],
                    "quote": "This sentence does not exist anywhere in the note",
                    "directness": "direct",
                    "confidence": "high",
                }
            ]),
            encoding="utf-8",
        )
        p_ev_bad = run_skill_script(
            "skills/obsidian-evidence/scripts/evidence.py",
            ["validate", "--fetched-file", str(fetched_file), "--evidence-file", str(ev_fake), "--format", "json"],
            prof_path,
        )
        assert p_ev_bad.returncode == 1
        assert parse_json_stdout(p_ev_bad)["valid"] is False

        # Direct evidence.py fetch with addresses file
        addrs = tmp_path / "addrs.json"
        addrs.write_text(
            json.dumps([{"tag": "hs", "path": "notes/HybridSearch.md", "heading": "Overview"}]),
            encoding="utf-8",
        )
        p_fetch = run_skill_script(
            "skills/obsidian-evidence/scripts/evidence.py",
            ["fetch", "--addresses-file", str(addrs), "--format", "json"],
            prof_path,
        )
        assert p_fetch.returncode == 0, p_fetch.stderr
        assert "BM25" in parse_json_stdout(p_fetch)["fragments"][0]["text"]

        # 6. sync.py rename & delete
        (vault / "notes/Cooking.md").rename(vault / "notes/PastaGuide.md")
        p_ren = run_skill_script(
            "skills/obsidian-index-sync/scripts/sync.py",
            ["rename", "--old", "notes/Cooking.md", "--new", "notes/PastaGuide.md", "--format", "json"],
            prof_path,
        )
        assert p_ren.returncode == 0, p_ren.stderr
        ren_res = parse_json_stdout(p_ren)["results"]
        assert ren_res[0]["status"] == "deleted" and ren_res[1]["status"] == "indexed"

        p_del = run_skill_script(
            "skills/obsidian-index-sync/scripts/sync.py",
            ["delete", "--paths", "notes/PastaGuide.md", "--format", "json"],
            prof_path,
        )
        assert p_del.returncode == 0, p_del.stderr
        assert parse_json_stdout(p_del)["results"][0]["status"] == "deleted"

        p_st2 = run_skill_script(
            "skills/obsidian-index-sync/scripts/sync.py",
            ["status", "--paths", "notes/Cooking.md", "notes/PastaGuide.md", "--format", "json"],
            prof_path,
        )
        assert p_st2.returncode == 0
        assert all(r["vectors"] == 0 for r in parse_json_stdout(p_st2))


def test_sync_status_and_semantic_search_degraded_without_traceback(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    with LocalServicesStub() as stub:
        dead_port = stub.port

    # Unreachable HTTP Qdrant -> sync.py status returns rc=1 JSON error, no traceback!
    p_http = write_profile(
        vault,
        tmp_path / "dead_http.yaml",
        extra={
            "vectorstore": {"enabled": True, "mode": "http", "host": "127.0.0.1", "port": dead_port},
            "embeddings": {"enabled": True, "host": "127.0.0.1", "port": dead_port},
        },
    )
    proc_st = run_skill_script(
        "skills/obsidian-index-sync/scripts/sync.py",
        ["status", "--paths", "notes/A.md", "--format", "json"],
        p_http,
    )
    assert proc_st.returncode == 1
    assert "Traceback" not in proc_st.stderr
    assert "vectorstore_unavailable" in parse_json_stdout(proc_st)["error"]

    # Disabled vectorstore -> sync.py status & semantic_search.py degrade cleanly
    p_dis = write_profile(vault, tmp_path / "disabled.yaml")
    proc_st_dis = run_skill_script(
        "skills/obsidian-index-sync/scripts/sync.py",
        ["status", "--paths", "notes/A.md", "--format", "json"],
        p_dis,
    )
    assert proc_st_dis.returncode == 1
    assert "disabled" in parse_json_stdout(proc_st_dis)["error"]

    proc_sem_dis = run_skill_script(
        "skills/obsidian-semantic-search/scripts/semantic_search.py",
        ["search", "--query", "test", "--format", "json"],
        p_dis,
    )
    assert proc_sem_dis.returncode == 1
    assert "embeddings_unavailable" in parse_json_stdout(proc_sem_dis)["degraded"]

    proc_exp_dis = run_skill_script(
        "skills/obsidian-semantic-search/scripts/semantic_search.py",
        ["expand", "--node-ids", "fake-id", "--format", "json"],
        p_dis,
    )
    assert proc_exp_dis.returncode == 1
    assert "vectorstore_unavailable" in parse_json_stdout(proc_exp_dis)["degraded"]
