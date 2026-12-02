"""An async SpecStream client on httpx: live web search, page extraction and ready-list datasets.

One AsyncClient is shared for the app's life, so connections are reused across requests. The key is read once
from SPECSTREAM_API_KEY; the dataset description and free sample need none.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

API = "https://api.specstream.ai"
USER_AGENT = "specstream-fastapi-backend/1.0"


class SpecStreamError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


class SpecStream:
    def __init__(self, key: str | None = None, base_url: str = API, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = 90.0):
        self.key = key if key is not None else os.environ.get("SPECSTREAM_API_KEY", "")
        self.http = httpx.AsyncClient(base_url=base_url, transport=transport, timeout=timeout,
                                      headers={"User-Agent": USER_AGENT, "Accept": "application/json"})

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _call(self, method: str, path: str, *, keyed: bool = True, params: dict | None = None,
                    json: Any = None) -> dict:
        headers = {}
        if keyed:
            if not self.key:
                raise SpecStreamError(500, "missing_api_key", "Set SPECSTREAM_API_KEY on the server.")
            headers["Authorization"] = f"Bearer {self.key}"
        params = {k: v for k, v in (params or {}).items() if v not in (None, "", False)}
        try:
            reply = await self.http.request(method, path, params=params, json=json, headers=headers)
        except httpx.HTTPError as error:
            raise SpecStreamError(502, "unreachable", f"SpecStream could not be reached: {type(error).__name__}") from None
        try:
            body = reply.json()
        except ValueError:
            body = {}
        if reply.status_code >= 400:
            error = body.get("error") if isinstance(body.get("error"), dict) else {}
            message = error.get("message") or body.get("error") or reply.reason_phrase
            if reply.status_code == 429:
                message = f"SpecStream asks to slow down; retry after {reply.headers.get('Retry-After', 'a few')} seconds."
            raise SpecStreamError(reply.status_code, str(error.get("code") or "error"), str(message), error.get("details"))
        return body

    async def web_search(self, q: str, *, fast: bool = True, num: int | None = None, news: bool = False) -> dict:
        """POST /v1/web-search. fast: $1 per 1,000 searches of up to 10 results; the default search is $5 per 1,000."""
        body = {"q": q, **({"speed": "fast"} if fast else {}), **({"num": num} if num else {}), **({"news": True} if news else {})}
        return (await self._call("POST", "/v1/web-search", json=body))["data"]

    async def extract(self, urls: list[str], *, query: str = "", fmt: str = "markdown") -> dict:
        """POST /v1/extract: the main text of 1 to 20 pages, $0.80 per 1,000 pages."""
        body = {"urls": urls[:20], "format": fmt, **({"query": query} if query else {})}
        return (await self._call("POST", "/v1/extract", json=body))["data"]

    async def describe(self, page: str) -> dict:
        """GET /v1/data/lists: a ready list's title, rows, columns, period and price. Free, no key."""
        return await self._call("GET", "/v1/data/lists", keyed=False, params={"page": page})

    async def sample(self, page: str) -> dict:
        """GET /v1/data/lists/sample: the 10 newest rows of a list. Free, no key."""
        return await self._call("GET", "/v1/data/lists/sample", keyed=False, params={"page": page})

    async def find_lists(self, q: str, family: str = "", limit: int = 10) -> dict:
        """GET /v1/data/lists/search: lists whose title matches, largest first. Free, no key."""
        return await self._call("GET", "/v1/data/lists/search", keyed=False, params={"q": q, "family": family, "limit": limit})

    async def rows(self, page: str, *, max_cents: int, since: str = "", new_only: bool = False, cursor: str = "",
                   limit: int = 100) -> dict:
        """GET /v1/data/lists/rows: rows of a dated list, never more than max_cents. 0 only prices them.
        A row costs 5 cents the first time the account takes it, and comes again free."""
        params = {"page": page, "max_cents": max_cents, "since": since, "new_only": "true" if new_only else "",
                  "cursor": cursor, "limit": limit}
        if max_cents == 0:
            params["max_cents"] = "0"
        return await self._call("GET", "/v1/data/lists/rows", params=params)
