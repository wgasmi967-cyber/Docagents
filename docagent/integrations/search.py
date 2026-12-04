"""Controlled Tavily discovery and extraction; no direct page scraper."""
from docagent.core.config import settings
from docagent.core.errors import AppError


def extraction_results(response):
    results = response.get("results", [])
    failures = response.get("failed_results", [])
    if failures and not results:
        raise AppError("EXTRACTION_PROVIDER_FAILED", "External extraction failed for all requested pages", 502)
    if failures:
        warnings = ["Extraction failed for " + str(item.get("url", "requested page"))
                    for item in failures]
        results = [{**item, "_extraction_warnings": warnings} for item in results]
    return results


class TavilySearch:
    def __init__(self):
        key = settings().tavily_api_key
        if not key:
            raise AppError("PROVIDER_NOT_CONFIGURED", "TAVILY_API_KEY is required", 503)
        from tavily import AsyncTavilyClient
        self.client = AsyncTavilyClient(api_key=key)

    async def search(self, query, max_results=4, timeout=20):
        try:
            result = await self.client.search(query=query, max_results=max_results,
                include_answer=False, include_raw_content=False, timeout=timeout)
            return result.get("results", [])
        except Exception as exc:
            raise AppError("SEARCH_PROVIDER_FAILED", "External search failed", 502) from exc

    async def extract(self, urls, timeout=20):
        try:
            result = await self.client.extract(urls=urls, extract_depth="basic", timeout=timeout)
            return extraction_results(result)
        except AppError:
            raise
        except Exception as exc:
            raise AppError("EXTRACTION_PROVIDER_FAILED", "External extraction failed", 502) from exc
