from __future__ import annotations

import pytest

from http_stubs import LocalServicesStub
from obsidian_common.embeddings import EmbeddingClient, EmbeddingUnavailable
from obsidian_common.summarizer import LLMSummarizer, SummarizerUnavailable, estimate_tokens


def test_embedding_client_embed_sort_auth_and_ping():
    with LocalServicesStub(dim=12) as stub:
        stub.state.require_api_key = "tok-123"
        stub.state.embed_reverse_order = True

        client = EmbeddingClient(host=stub.host, port=stub.port, model="qwen-test", api_key="tok-123")
        assert client.ping() is True
        assert client.embed([]).vectors == []

        res = client.embed(["graph retrieval", "cooking pasta"])
        assert res.dimension == 12
        assert res.model == "qwen-test"
        assert len(res.vectors) == 2
        # Verify order was restored by 'index' even though server returned reversed list
        single_first = client.embed_one("graph retrieval")
        assert res.vectors[0] == single_first
        assert res.vectors[0] != res.vectors[1]

        bad_key = EmbeddingClient(host=stub.host, port=stub.port, api_key="wrong")
        assert bad_key.ping() is False
        with pytest.raises(EmbeddingUnavailable, match="HTTP 401"):
            bad_key.embed(["hi"])


def test_embedding_client_error_modes():
    with LocalServicesStub() as stub:
        client = EmbeddingClient(host=stub.host, port=stub.port)

        stub.state.embed_error = (500, "no models loaded")
        with pytest.raises(EmbeddingUnavailable, match="HTTP 500"):
            client.embed(["x"])
        stub.state.embed_error = None

        stub.state.embed_bad_json = True
        with pytest.raises(EmbeddingUnavailable, match="non-JSON"):
            client.embed(["x"])
        stub.state.embed_bad_json = False

        stub.state.embed_missing_data = True
        with pytest.raises(EmbeddingUnavailable, match="no 'data'"):
            client.embed(["x"])

    # Closed port -> connection refused
    dead = EmbeddingClient(host="127.0.0.1", port=stub.port, timeout=1.0)
    assert dead.ping() is False
    with pytest.raises(EmbeddingUnavailable, match="not reachable"):
        dead.embed(["x"])


def test_summarizer_direct_and_recursive_token_aware():
    with LocalServicesStub() as stub:
        stub.state.require_api_key = "sum-key"
        s = LLMSummarizer(host=stub.host, port=stub.port, model="llm-test", api_key="sum-key", max_tokens=128)
        assert s.ping() is True
        assert s.summarize([]) == ""
        assert s.summarize_token_aware([]) == ""

        # Single-stage when under budget
        stub.state.chat_requests.clear()
        out = s.summarize_token_aware(["Alpha fact", "Beta fact"], max_input_tokens=500)
        assert out.startswith("SUMMARY:")
        assert len(stub.state.chat_requests) == 1

        # Multi-stage divide-and-conquer when combined texts exceed max_input_tokens,
        # including the adversarial case where each chunk AND each summary exceeds
        # max_input_tokens / 2 (regression test against infinite recursion).
        stub.state.chat_requests.clear()
        big_chunks = [f"Chunk {i}: " + ("word " * 30) for i in range(6)]
        assert estimate_tokens(big_chunks[0]) > 50
        out_multi = s.summarize_token_aware(big_chunks, max_input_tokens=100)
        assert out_multi.startswith("SUMMARY:")
        # 6 -> 3 -> 2 -> 1 = 6 calls via pairwise reduction, no RecursionError
        assert len(stub.state.chat_requests) == 6

        # Normal greedy grouping when 2 chunks fit together under max_input_tokens
        stub.state.chat_requests.clear()
        med_chunks = [f"Part {i}: " + ("word " * 12) for i in range(4)]
        assert 25 <= estimate_tokens(med_chunks[0]) <= 30
        out_greedy = s.summarize_token_aware(med_chunks, max_input_tokens=65)
        assert out_greedy.startswith("SUMMARY:")
        assert len(stub.state.chat_requests) >= 3


def test_summarizer_error_modes():
    with LocalServicesStub() as stub:
        s = LLMSummarizer(host=stub.host, port=stub.port)

        stub.state.chat_error = (503, "model busy")
        with pytest.raises(SummarizerUnavailable, match="HTTP 503"):
            s.summarize(["text"])
        stub.state.chat_error = None

        stub.state.chat_bad_json = True
        with pytest.raises(SummarizerUnavailable, match="non-JSON"):
            s.summarize(["text"])
        stub.state.chat_bad_json = False

        stub.state.chat_missing_choices = True
        with pytest.raises(SummarizerUnavailable, match="no 'choices'"):
            s.summarize(["text"])

    dead = LLMSummarizer(host="127.0.0.1", port=stub.port, timeout=1.0)
    assert dead.ping() is False
    with pytest.raises(SummarizerUnavailable, match="not reachable"):
        dead.summarize(["text"])
