from __future__ import annotations

import io
import json
import urllib.error

import pytest

from obsidian_common import evidence, omnisearch, profile, raptor
from conftest import write_note


def test_evidence_fetch_dedup_containment_and_quote_validation(tmp_vault):
    vault, profile_path = tmp_vault
    write_note(
        vault,
        "notes/Doc.md",
        "# Title\n\n## Section\nExact fact: latency is 42ms.\n\n### Sub\nSub detail.\n",
    )
    write_note(vault, ".obsidian/secret.md", "hidden\n")
    prof = profile.load_profile(profile_path)

    fetched = evidence.fetch_fragments(
        prof,
        [
            evidence.FragmentRequest("claim1", "notes/Doc.md", heading="Section", include_children=True, child_depth=1),
            evidence.FragmentRequest("claim2", "notes/Doc.md", heading="Sub"),  # contained inside claim1
            evidence.FragmentRequest("claim3", ".obsidian/secret.md"),
        ],
    )
    resolved = [f for f in fetched if f.status == "resolved"]
    assert len(resolved) == 1
    assert resolved[0].requested_for == ["claim1", "claim2"]
    assert any(f.status == "out_of_scope" for f in fetched)

    fid = resolved[0].fragment_id
    # Valid direct quote passes
    errs_ok = evidence.validate_evidence_items(
        fetched,
        [{"fragment_id": fid, "directness": "direct", "quote": "latency is 42ms", "claim": "c1"}],
    )
    assert errs_ok == []

    # Fabricated quote fails
    errs_bad = evidence.validate_evidence_items(
        fetched,
        [{"fragment_id": fid, "directness": "direct", "quote": "latency is 99ms", "claim": "c1"}],
    )
    assert len(errs_bad) == 1 and errs_bad[0].field == "quote"


def test_raptor_build_tree_and_bottom_up_summaries_with_partial_failure():
    raw = (
        "---\ntype: concept\n---\n"
        "## Суть\n\nКороткое описание темы. Важный механизм.\n\n"
        "## Архитектура\n\nОбщий обзор архитектуры.\n\n"
        "### Хранилище\n\nДетали хранилища данных.\n"
    )
    nodes = raptor.build_raptor_tree(raw, "v1", "notes/Arch.md")
    levels = {n.node_level for n in nodes}
    assert {"article", "section", "subsection", "chunk"}.issubset(levels)
    assert all(n.summary_source == "extractive_fallback" for n in nodes if n.node_level in ("article", "section", "subsection"))

    calls = []

    def flaky_summarizer(texts):
        calls.append(texts)
        if len(texts) == 1 and texts[0].strip() == "Детали хранилища данных.":
            raise RuntimeError("llm timeout")
        return "LLM summary: " + " | ".join(t[:20] for t in texts)

    errors = raptor.fill_summaries(nodes, flaky_summarizer)
    assert len(errors) == 1  # only the failing subsection fell back
    by_path = {tuple(n.heading_path): n for n in nodes if n.node_level in ("article", "section", "subsection")}
    assert by_path[("Архитектура", "Хранилище")].summary_source == "extractive_fallback"
    assert by_path[("Архитектура",)].summary_source == "llm"
    assert by_path[()].summary_source == "llm"


def test_omnisearch_clean_excerpt_filter_and_mocked_client(monkeypatch):
    assert omnisearch.clean_excerpt("Hello<br><b>world</b> &amp; friends") == "Hello / world & friends"

    hits = [
        omnisearch.OmnisearchHit(10.0, "other_vault", "a.md", "a", ["q"], [], "ex"),
    ]
    filtered, warn = omnisearch.filter_by_vault(hits, "my_vault")
    assert filtered == []
    assert warn is not None and "other_vault" in warn

    # Mock HTTP success
    payload = json.dumps([
        {"score": 5.0, "vault": "my_vault", "path": "notes/A.md", "basename": "A", "foundWords": ["rag"], "matches": [], "excerpt": "hit"},
        {"score": 4.0, "vault": "other", "path": "notes/B.md", "basename": "B", "foundWords": ["rag"], "matches": [], "excerpt": "hit"},
    ]).encode("utf-8")

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=5: FakeResp(payload))
    client = omnisearch.OmnisearchClient("localhost", 51361, timeout=1.0)
    res = client.search("rag", vault_filter="my_vault")
    assert len(res) == 1 and res[0].path == "notes/A.md"

    # Mock network failure -> OmnisearchUnavailable
    def fail_open(req, timeout=5):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", fail_open)
    with pytest.raises(omnisearch.OmnisearchUnavailable):
        client.search("rag")
    assert client.ping() is False
