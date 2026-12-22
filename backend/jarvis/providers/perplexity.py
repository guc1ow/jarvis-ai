from dataclasses import dataclass
from datetime import date
from urllib.parse import urlsplit

import httpx

from jarvis.providers.base import ProviderError, code_for_status

URL = "https://api.perplexity.ai"
COST_MICROUSD = 5_000  # per successful request, also with several queries or no results; price list of 2026-12-21
EXCERPT_CHARS = 4_000


@dataclass(frozen=True)
class SourceRecord:
    url: str
    title: str
    excerpt: str
    published_on: date | None  # None when the provider does not know it


class PerplexitySearch:
    name = "perplexity"

    def __init__(self, api_key: str, base_url: str = URL):
        self._client = httpx.AsyncClient(
            base_url=base_url, headers={"authorization": f"Bearer {api_key}"}, timeout=httpx.Timeout(30, connect=10)
        )

    async def search(self, queries: list[str], limit: int) -> list[SourceRecord]:
        """Up to five queries in one request. Results from all of them share one ranked list."""
        try:
            r = await self._client.post(
                "/search", json={"query": queries, "max_results": limit, "max_tokens_per_page": 1000}
            )
        except httpx.HTTPError as e:
            raise ProviderError("unavailable", type(e).__name__) from e
        if r.status_code != 200:
            raise ProviderError(code_for_status(r.status_code), f"HTTP {r.status_code}")
        try:
            results = r.json()["results"]
            found: dict[str, SourceRecord] = {}
            for item in results:
                url = item["url"]
                # The links end up in the browser, so nothing but web addresses.
                if url in found or urlsplit(url).scheme not in ("http", "https") or not item["snippet"].strip():
                    continue
                title = " ".join(item["title"].split())[:300] or urlsplit(url).netloc
                found[url] = SourceRecord(url, title, item["snippet"][:EXCERPT_CHARS], _date(item.get("date")))
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise ProviderError("unavailable", "unexpected response") from e
        return list(found.values())


def _date(value: object) -> date | None:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
