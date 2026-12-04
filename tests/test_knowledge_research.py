import asyncio
import pytest

from docagent.services.knowledge import chunk_blocks, reciprocal_rank_fusion
from docagent.services.research import ResearchService, validate_quote, public_url, validate_citations
from docagent.core.errors import AppError


def test_chunk_offsets_preserve_unicode_and_boundaries():
    class Tokens:
        def offsets(self, text):
            return [(i, i + 1) for i in range(len(text))]
    chunks = chunk_blocks([{"id": "b1", "text": "é🦉abcdef"}], Tokens(), max_tokens=5, overlap=2)
    assert [(c["text"], c["start"], c["end"]) for c in chunks] == [
        ("é🦉abc", 0, 5), ("bcdef", 3, 8)]
    assert all(c["block_ids"] == ["b1"] for c in chunks)


def test_rank_fusion_rewards_results_found_by_both_methods():
    assert reciprocal_rank_fusion([["a", "b"], ["c", "b"]])[0] == "b"


def test_quote_must_match_exact_snapshot_offsets():
    assert validate_quote("Une œuvre ancienne.", "œuvre", 4, 9)
    assert not validate_quote("Une œuvre ancienne.", "ancienne", 4, 9)
    assert not validate_quote("abc", "", 0, 0)


def test_research_stages_snapshots_without_auto_verdicts(monkeypatch):
    monkeypatch.setattr("docagent.services.research.public_url", lambda url: True)
    class Budget:
        remaining_seconds = 30
        def take(self, kind, amount=1):
            pass
    class Search:
        async def search(self, query, max_results, timeout):
            return [{"url": "https://example.com/history", "title": "History", "content": "snippet"}]
        async def extract(self, urls, timeout):
            return [{"url": urls[0], "raw_content": "A preserved museum snapshot."}]
    result = asyncio.run(ResearchService(None, "workspace", search=Search()).research(
        "document", "A historical claim", Budget()))
    assert len(result) == 1
    assert result[0]["source"]["text"] == "A preserved museum snapshot."
    assert result[0]["source"]["workspace_id"] == "workspace"
    assert result[0]["source"]["document_id"] == "document"
    assert result[0]["evidence"]["quote"] == "A preserved museum snapshot."
    assert "verdict" not in result[0]


def test_missing_search_provider_fails_explicitly(monkeypatch):
    from docagent.core.config import settings
    monkeypatch.setattr(settings(), "tavily_api_key", None)
    with pytest.raises(AppError):
        ResearchService(None, "w", search=None)._provider()


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://127.0.0.1/", "http://[::1]/",
    "http://169.254.169.254/latest", "https://user:pass@example.com/", "https://example.com:22/"])
def test_research_rejects_internal_or_unsafe_destinations(url):
    assert not public_url(url)


def test_search_snippets_cannot_become_evidence(monkeypatch):
    monkeypatch.setattr("docagent.services.research.public_url", lambda url: True)
    class Budget:
        remaining_seconds = 30
        def take(self, kind, amount=1):
            pass
    class Search:
        async def search(self, query, max_results, timeout):
            return [{"url": "https://example.com", "title": "Discovery", "content": "A snippet"}]
        async def extract(self, urls, timeout):
            return [{"url": urls[0], "content": "A snippet"}]
    assert asyncio.run(ResearchService(None, "w", Search()).research("d", "claim", Budget())) == []


def test_inaccessible_citation_is_rejected():
    class Result:
        def all(self):
            return []
    class DB:
        def execute(self, statement):
            return Result()
    with pytest.raises(AppError, match="unavailable"):
        validate_citations(DB(), "workspace", ["another-workspace-evidence"], "doc")


def test_citation_rejects_modified_snapshot():
    from types import SimpleNamespace
    class Result:
        def all(self):
            return [(SimpleNamespace(id="e", quote="text", start=0, end=4),
                     SimpleNamespace(text="text", content_hash="wrong"))]
    class DB:
        def execute(self, statement):
            return Result()
    with pytest.raises(AppError, match="snapshot"):
        validate_citations(DB(), "workspace", ["e"], "doc")


def test_evidence_selection_finds_relevant_later_paragraph():
    from docagent.services.research import select_passage
    text = "Unrelated introduction.\n\nThe lunar landing occurred in 1969.\n\nOther details."
    quote, start, end = select_passage(text, "lunar landing 1969")
    assert quote == "The lunar landing occurred in 1969."
    assert start == 25
    assert text[start:end] == quote


def test_extraction_failed_results_is_an_explicit_error():
    from docagent.integrations.search import extraction_results
    with pytest.raises(AppError, match="failed"):
        extraction_results({"results": [], "failed_results": [{"url": "https://example.com", "error": "blocked"}]})
