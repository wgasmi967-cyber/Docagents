"""Research returns staged immutable records; the run owner publishes them under its fence."""
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import ipaddress
import socket
import re
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import and_, or_, select

from docagent.core.errors import AppError
from docagent.integrations.search import TavilySearch
from docagent.models.tables import Evidence, Source


def validate_quote(text, quote, start, end):
    return (isinstance(start, int) and isinstance(end, int) and bool(quote)
            and 0 <= start < end <= len(text) and text[start:end] == quote)


def select_passage(text, claim_text, max_chars=4000):
    words = {word.casefold() for word in re.findall(r"\w+", claim_text) if len(word) > 2}
    spans = list(re.finditer(r"\S[^\n]*(?:\n(?!\n)[^\n]*)*", text))
    if not spans:
        return text[:max_chars], 0, min(len(text), max_chars)
    selected = max(spans, key=lambda match: len(words.intersection(
        word.casefold() for word in re.findall(r"\w+", match.group()))))
    start, end = selected.start(), min(selected.end(), selected.start() + max_chars)
    # Long paragraphs retain context around the first matching term, rather than their introduction.
    if selected.end() - start > max_chars:
        matches = [m.start() for m in re.finditer(r"\w+", selected.group()) if m.group().casefold() in words]
        if matches:
            start += max(0, matches[0] - max_chars // 4)
            end = min(selected.end(), start + max_chars)
    return text[start:end], start, end


def public_url(url):
    """Validate a provider destination without performing a direct HTTP request."""
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"https", "http"} or not parts.hostname or parts.username or parts.password:
            return False
        if parts.port not in {None, 80, 443}:
            return False
        addresses = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
        return bool(addresses) and all(ipaddress.ip_address(a[4][0]).is_global for a in addresses)
    except (ValueError, OSError):
        return False


def validate_citations(db, workspace_id, evidence_ids, document_id=None):
    ids = list(dict.fromkeys(evidence_ids))
    if not ids:
        return []
    if len(ids) > 100:
        raise AppError("INVALID_CITATION", "Too many evidence references", 422)
    owned = Source.workspace_id == workspace_id
    if document_id is not None:
        owned = and_(owned, Source.document_id == document_id)
    records = db.execute(select(Evidence, Source).join(Source, Evidence.source_id == Source.id)
        .where(Evidence.id.in_(ids), or_(owned,
            and_(Source.workspace_id.is_(None), Source.kind == "museum_reference")))).all()
    by_id = {}
    for evidence, source in records:
        if (sha256(source.text.encode()).hexdigest() != source.content_hash or
                not validate_quote(source.text, evidence.quote, evidence.start, evidence.end)):
            raise AppError("INVALID_CITATION", "Evidence does not match its source snapshot", 422)
        by_id[evidence.id] = {"evidence_id": evidence.id, "source_id": source.id,
            "quote": evidence.quote, "start": evidence.start, "end": evidence.end,
            "url": source.url, "title": source.title, "publisher": source.publisher,
            "retrieved_at": source.retrieved_at.isoformat(), "kind": source.kind}
    if any(key not in by_id for key in ids):
        raise AppError("INVALID_CITATION", "Evidence unavailable", 422)
    return [by_id[key] for key in ids]


class ResearchService:
    def __init__(self, db, workspace_id, search=None):
        self.db, self.workspace_id, self.search = db, workspace_id, search

    def _provider(self):
        if self.search is None:
            self.search = TavilySearch()
        return self.search

    async def research(self, document_id, claim_text, budget):
        if not claim_text.strip() or len(claim_text) > 1500:
            raise AppError("VALIDATION_ERROR", "Research requires a focused claim of at most 1500 characters", 422)
        # Research only accepts a capability-scoped document; no transaction spans network calls.
        if self.db is not None:
            from docagent.models.tables import Document
            document = self.db.scalar(select(Document.id).where(Document.id == document_id,
                                      Document.workspace_id == self.workspace_id))
            if not document:
                from docagent.core.errors import inaccessible
                raise inaccessible()
            self.db.rollback()
        provider = self._provider()
        budget.take("search")
        timeout = min(20.0, budget.remaining_seconds)
        if timeout <= 0:
            raise AppError("BUDGET_EXHAUSTED", "Research deadline reached", 422)
        async with asyncio.timeout(timeout):
            discovered = await provider.search(claim_text, max_results=4, timeout=timeout)
        candidates = {}
        for item in discovered[:4]:
            url = item.get("url", "")
            if url not in candidates and await asyncio.to_thread(public_url, url):
                candidates[url] = item
        staged = []
        # Sequential extraction naturally keeps external concurrency below the global limit of two.
        for url, metadata in candidates.items():
            budget.take("source")
            timeout = min(20.0, budget.remaining_seconds)
            if timeout <= 0:
                raise AppError("BUDGET_EXHAUSTED", "Research deadline reached", 422)
            async with asyncio.timeout(timeout):
                extracted = await provider.extract([url], timeout=timeout)
            for item in extracted[:1]:
                # Accept only the requested identity. Provider snippets/answers are never evidence.
                if item.get("url") != url or not await asyncio.to_thread(public_url, item.get("url", "")):
                    continue
                raw = item.get("raw_content")
                if not isinstance(raw, str) or not raw.strip():
                    continue
                text = raw[:100000]
                source_id, evidence_id = str(uuid4()), str(uuid4())
                quote, quote_start, quote_end = select_passage(text, claim_text)
                staged.append({"source": {"id": source_id, "workspace_id": self.workspace_id,
                    "document_id": document_id, "kind": "external", "url": url,
                    "title": str(metadata.get("title") or url)[:1000],
                    "publisher": urlsplit(url).hostname, "published_at": None,
                    "retrieved_at": datetime.now(timezone.utc).isoformat(),
                    "content_hash": sha256(text.encode()).hexdigest(), "text": text},
                    "evidence": {"id": evidence_id, "source_id": source_id,
                        "quote": quote, "start": quote_start, "end": quote_end},
                    "limitations": ["Source independence, event alignment and semantic support require assessment",
                        *item.get("_extraction_warnings", [])]})
        return staged
