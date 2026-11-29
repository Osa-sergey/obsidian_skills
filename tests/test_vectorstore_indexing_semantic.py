from __future__ import annotations

from pathlib import Path

import pytest

from conftest import write_profile
from http_stubs import LocalServicesStub
from obsidian_common import indexing, raptor, semantic, vectorstore as vs
from obsidian_common.embeddings import EmbeddingUnavailable
from obsidian_common.profile import load_profile


def _make_local_profile(tmp_path: Path, stub: LocalServicesStub, *, summarizer_enabled: bool = False):
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    qdir = tmp_path / "qdrant_local"
    prof_path = write_profile(
        vault,
        tmp_path / "profile.yaml",
        extra={
            "omnisearch": {"enabled": True, "host": stub.host, "port": stub.port, "timeout": 2.0},
            "vectorstore": {"enabled": True, "mode": "local", "path": str(qdir)},
            "embeddings": {"enabled": True, "host": stub.host, "port": stub.port, "model": "stub-emb"},
            "summarizer": {
                "enabled": summarizer_enabled,
                "host": stub.host,
                "port": stub.port,
                "model": "stub-llm",
                "max_tokens": 512,
            },
        },
    )
    return vault, load_profile(prof_path), prof_path


def test_vectorstore_local_crud_dim_mismatch_and_named_vectors(tmp_path):
    with LocalServicesStub(dim=8) as stub:
        _, profile, _ = _make_local_profile(tmp_path, stub)
        assert vs.ping(profile) is True

        nodes = raptor.build_raptor_tree(
            "# GraphRAG\n\n## Overview\n\nGraph retrieval basics.\n\n## Details\n\nEntity extraction.\n",
            profile.vault_id,
            "notes/GraphRAG.md",
        )
        vectors = []
        for n in nodes:
            v = {"summary": [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]}
            if n.node_level in ("article", "section"):
                v["raw"] = [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            vectors.append(v)

        with vs.open_client(profile) as client:
            assert vs.count_by_source_path(client, profile, "notes/GraphRAG.md") == 0
            vs.ensure_collection(client, profile, dimension=8)
            with pytest.raises(vs.VectorStoreUnavailable, match="pinned to dimension 8"):
                vs.ensure_collection(client, profile, dimension=16)

            # Validation guards
            with pytest.raises(ValueError, match="nodes but"):
                vs.upsert_nodes(client, profile, nodes, vectors[:-1])
            with pytest.raises(ValueError, match="summary"):
                vs.upsert_nodes(client, profile, [nodes[0]], [{"raw": [0.1] * 8}])

            vs.upsert_nodes(client, profile, nodes, vectors)
            assert vs.count_by_source_path(client, profile, "notes/GraphRAG.md") == len(nodes)

            # Summary query hits all nodes; raw query hits only article + section
            sum_hits = vs.query(client, profile, [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], limit=20, using="summary")
            assert len(sum_hits) == len(nodes)
            raw_hits = vs.query(client, profile, [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], limit=20, using="raw")
            assert len(raw_hits) == 2
            assert {h.payload["node_level"] for h in raw_hits} == {"article", "section"}

            # Node level filter
            sec_hits = vs.query(
                client, profile, [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
                limit=10, node_levels=["subsection"], using="summary",
            )
            assert len(sec_hits) >= 1 and all(h.payload["node_level"] == "subsection" for h in sec_hits)

            with pytest.raises(ValueError, match="using must be one of"):
                vs.query(client, profile, [1.0] * 8, using="invalid")

            # Direct lookup by id
            got = vs.get_by_ids(client, profile, [nodes[0].node_id])
            assert len(got) == 1 and got[0].score == 1.0 and got[0].node_id == nodes[0].node_id
            assert vs.get_by_ids(client, profile, []) == []

            vs.delete_by_source_path(client, profile, "notes/GraphRAG.md")
            assert vs.count_by_source_path(client, profile, "notes/GraphRAG.md") == 0

        # Consecutive open_client confirms portalocker was released cleanly
        with vs.open_client(profile) as client2:
            assert vs.count_by_source_path(client2, profile, "notes/GraphRAG.md") == 0


def test_vectorstore_disabled_and_unreachable_http(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    p_dis = load_profile(write_profile(vault, tmp_path / "disabled.yaml"))
    assert vs.ping(p_dis) is False
    with pytest.raises(vs.VectorStoreUnavailable, match="disabled"):
        vs.get_client(p_dis)

    # HTTP mode pointing at an unreachable port
    with LocalServicesStub() as stub:
        dead_port = stub.port
    p_http = load_profile(
        write_profile(
            vault,
            tmp_path / "http.yaml",
            extra={"vectorstore": {"enabled": True, "mode": "http", "host": "127.0.0.1", "port": dead_port}},
        )
    )
    assert vs.ping(p_http) is False
    with vs.open_client(p_http) as client:
        with pytest.raises(vs.VectorStoreUnavailable, match="unreachable"):
            vs.count_by_source_path(client, p_http, "a.md")


def test_indexing_full_replacement_failure_leaves_dirty_and_zero_stale_vectors(tmp_path):
    with LocalServicesStub(dim=16) as stub:
        _, profile, _ = _make_local_profile(tmp_path, stub, summarizer_enabled=True)

        doc_v1 = (
            "---\ntype: concept\n---\n"
            "# GraphRAG\n\n## Architecture\n\nGraphRAG builds a community graph for retrieval.\n"
        )
        r1 = indexing.index_file(profile, "notes/GraphRAG.md", doc_v1)
        assert r1.status == "indexed"
        assert r1.nodes_written >= 3
        assert r1.nodes_deleted_first is True
        assert r1.dimension == 16
        assert r1.summary_fallback_nodes == []
        assert len(stub.state.chat_requests) >= 1  # summarizer actually called

        with vs.open_client(profile) as client:
            assert vs.count_by_source_path(client, profile, "notes/GraphRAG.md") == r1.nodes_written

        # Now inject embedding failure during resync -> ADR-0006 requires old vectors deleted first!
        stub.state.embed_error = (500, "model unloaded")
        r_fail = indexing.index_file(profile, "notes/GraphRAG.md", doc_v1 + "\n## New\n\nUpdated.\n")
        assert r_fail.status == "index_dirty"
        assert r_fail.nodes_deleted_first is True
        assert "embedding failed" in (r_fail.error or "")

        # Crucial invariant: 0 stale vectors remain AND local portalocker lock was released!
        with vs.open_client(profile) as client:
            assert vs.count_by_source_path(client, profile, "notes/GraphRAG.md") == 0

        # Recover: inject partial summarizer failure -> indexes with extractive fallback recorded
        stub.state.embed_error = None
        stub.state.chat_fail_on = lambda msg: "Updated." in msg
        r2 = indexing.index_file(profile, "notes/GraphRAG.md", doc_v1 + "\n## New\n\nUpdated.\n")
        assert r2.status == "indexed"
        assert r2.nodes_written > r1.nodes_written
        assert len(r2.summary_fallback_nodes) >= 1

        # Dimension change mid-life triggers index_dirty (old vectors deleted first)
        stub.state.chat_fail_on = None
        stub.state.dim = 32
        r_dim = indexing.index_file(profile, "notes/GraphRAG.md", doc_v1)
        assert r_dim.status == "index_dirty"
        assert r_dim.nodes_deleted_first is True
        assert "pinned to dimension 16" in (r_dim.error or "")

        # delete_file succeeds even after errors
        r_del = indexing.delete_file(profile, "notes/GraphRAG.md")
        assert r_del.status == "deleted"
        assert r_del.nodes_deleted_first is True


def test_indexing_disabled_flags(tmp_path):
    with LocalServicesStub() as stub:
        vault = tmp_path / "vault"
        vault.mkdir()
        p_no_vs = load_profile(write_profile(vault, tmp_path / "no_vs.yaml"))
        assert indexing.index_file(p_no_vs, "a.md", "# A\n\nBody\n").status == "index_dirty"
        assert indexing.delete_file(p_no_vs, "a.md").status == "index_dirty"

        p_no_emb = load_profile(
            write_profile(
                vault,
                tmp_path / "no_emb.yaml",
                extra={
                    "vectorstore": {"enabled": True, "mode": "local", "path": str(tmp_path / "q2")},
                    "embeddings": {"enabled": False},
                },
            )
        )
        res = indexing.index_file(p_no_emb, "a.md", "# A\n\nBody\n")
        assert res.status == "index_dirty"
        assert res.nodes_deleted_first is True
        assert "embeddings disabled" in (res.error or "")


def test_semantic_search_expand_and_disabled_guards(tmp_path):
    with LocalServicesStub(dim=16) as stub:
        _, profile, _ = _make_local_profile(tmp_path, stub, summarizer_enabled=False)

        indexing.index_file(
            profile,
            "notes/GraphRAG.md",
            "# GraphRAG\n\n## Retrieval\n\nGraphRAG uses community summaries and vector search.\n",
        )
        indexing.index_file(
            profile,
            "notes/Pasta.md",
            "# Pasta\n\n## Recipe\n\nBoil salted water and cook spaghetti al dente.\n",
        )

        hits = semantic.search(profile, "GraphRAG community vector search", top_k=5)
        assert len(hits) >= 1
        assert hits[0].source_path == "notes/GraphRAG.md"
        assert hits[0].vector_used == "summary"

        # Raw vector space only contains article/section/subsection nodes
        raw_hits = semantic.search(profile, "GraphRAG community vector search", top_k=5, using="raw")
        assert len(raw_hits) >= 1
        assert all(m.vector_used == "raw" for m in raw_hits)
        assert all(m.node_level in ("article", "section", "subsection") for m in raw_hits)

        # Progressive disclosure via expand()
        article_hits = semantic.search(profile, "GraphRAG", top_k=2, node_levels=["article"])
        assert len(article_hits) >= 1 and article_hits[0].child_ids
        children = semantic.expand(profile, article_hits[0].child_ids)
        assert len(children) == len(article_hits[0].child_ids)
        assert all(c.score == 1.0 and c.vector_used == "none" for c in children)

        # Disabled guards must fail before hitting network
        vault = tmp_path / "vault"
        p_no_emb = load_profile(
            write_profile(
                vault,
                tmp_path / "sem_no_emb.yaml",
                extra={"vectorstore": {"enabled": True, "mode": "local", "path": str(tmp_path / "qdrant_local")}},
            )
        )
        with pytest.raises(EmbeddingUnavailable, match="disabled"):
            semantic.search(p_no_emb, "GraphRAG")

        p_no_vs = load_profile(
            write_profile(
                vault,
                tmp_path / "sem_no_vs.yaml",
                extra={
                    "embeddings": {"enabled": True, "host": stub.host, "port": stub.port},
                    "vectorstore": {"enabled": False, "mode": "local", "path": str(tmp_path / "qdrant_local")},
                },
            )
        )
        before_calls = len(stub.state.embed_requests)
        with pytest.raises(vs.VectorStoreUnavailable, match="disabled"):
            semantic.search(p_no_vs, "GraphRAG")
        assert len(stub.state.embed_requests) == before_calls  # never called embeddings!
        with pytest.raises(vs.VectorStoreUnavailable, match="disabled"):
            semantic.expand(p_no_vs, [article_hits[0].node_id])
