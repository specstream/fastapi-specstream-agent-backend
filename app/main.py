"""An async FastAPI backend for agents: live cited web search, page extraction and ready-list datasets.

    uvicorn app.main:app --reload

Your agents, apps and tools call this backend; it calls SpecStream with the key held on the server. Set BACKEND_TOKEN
and every route but /healthz asks callers for "Authorization: Bearer <BACKEND_TOKEN>".
"""
from __future__ import annotations

import hmac
import os
import re
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, HttpUrl

from .specstream import SpecStream, SpecStreamError

LIST_PATH = re.compile(r"^/data/[a-z0-9][a-z0-9/._-]{0,250}$")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.specstream = getattr(app.state, "specstream", None) or SpecStream()
    yield
    await app.state.specstream.aclose()


app = FastAPI(title="SpecStream agent backend", version="1.0.0", lifespan=lifespan)


def client(request: Request) -> SpecStream:
    return request.app.state.specstream


def caller(authorization: Annotated[str, Header()] = "") -> None:
    token = os.environ.get("BACKEND_TOKEN", "")
    if token and not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Send Authorization: Bearer <BACKEND_TOKEN>.")


def list_path(page: str) -> str:
    page = "/" + page.strip().lstrip("/")
    if not LIST_PATH.match(page) or ".." in page:
        raise HTTPException(422, "Send a list path such as /data/grants, as its page on specstream.ai names it.")
    return page


Client = Annotated[SpecStream, Depends(client)]
guarded = [Depends(caller)]


@app.exception_handler(SpecStreamError)
async def specstream_error(_: Request, error: SpecStreamError) -> JSONResponse:
    # The caller sees SpecStream's own status and code: 402 for a low balance, 429 to slow down.
    status = error.status if 400 <= error.status < 600 else 502
    return JSONResponse({"error": {"code": error.code, "message": error.message}}, status_code=status)


class SearchIn(BaseModel):
    q: str = Field(min_length=1, max_length=2000, description="The question, in plain words")
    fast: bool = Field(True, description="The fast tier, $1 per 1,000; false runs the default search, $5 per 1,000")
    num: int | None = Field(None, ge=1, le=100)
    news: bool = False


class Source(BaseModel):
    url: str
    title: str = ""
    site: str = ""
    snippet: str = ""
    published: str | None = None
    cited: bool = False


class SearchOut(BaseModel):
    answer: str | None
    answer_page: str | None
    sources: list[Source]
    request_id: str | None
    price_usd: float | None
    took_ms: int | None


class ExtractIn(BaseModel):
    urls: list[HttpUrl] = Field(min_length=1, max_length=20)
    query: str = Field("", max_length=2000, description="Keep only the passages that answer this")


class PageOut(BaseModel):
    url: str
    status: str
    title: str = ""
    text: str = ""
    published: str | None = None
    read_from: str | None = None


class ExtractOut(BaseModel):
    pages: list[PageOut]
    price_usd: float | None


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}


@app.post("/v1/web-search", response_model=SearchOut, dependencies=guarded)
async def web_search(body: SearchIn, specstream: Client) -> SearchOut:
    data = await specstream.web_search(body.q, fast=body.fast, num=body.num, news=body.news)
    answer = data.get("answer") or {}
    return SearchOut(
        answer=_text(answer.get("value")) or None,
        answer_page=_text(answer.get("page")) or None,
        sources=[
            Source(url=_text(s.get("url")), title=_text(s.get("title")), site=_text(s.get("site")),
                   snippet=_text(s.get("snippet")), published=_text(s.get("published")) or None, cited=s.get("cited") is True)
            for s in data.get("sources") or []
        ],
        request_id=data.get("request_id"),
        price_usd=data.get("price_usd"),
        took_ms=data.get("took_ms"),
    )


@app.post("/v1/extract", response_model=ExtractOut, dependencies=guarded)
async def extract(body: ExtractIn, specstream: Client) -> ExtractOut:
    data = await specstream.extract([str(u) for u in body.urls], query=body.query)
    return ExtractOut(
        pages=[
            PageOut(url=_text(p.get("url")), status=_text(p.get("status")), title=_text(p.get("title")),
                    text=_text(p.get("text")), published=_text(p.get("published")) or None,
                    read_from=_text(p.get("read_from")) or None)
            for p in data.get("results") or []
        ],
        price_usd=data.get("price_usd"),
    )


@app.get("/v1/datasets/search", dependencies=guarded)
async def find_datasets(specstream: Client, q: Annotated[str, Query(min_length=1, max_length=200)],
                        family: str = "", limit: Annotated[int, Query(ge=1, le=50)] = 10) -> dict:
    """Ready lists whose title matches, with their row counts and prices. Free."""
    return await specstream.find_lists(q, family, limit)


@app.get("/v1/datasets/describe", dependencies=guarded)
async def describe_dataset(specstream: Client, page: str) -> dict:
    """A list's title, rows, columns, period and price. Free."""
    return await specstream.describe(list_path(page))


@app.get("/v1/datasets/sample", dependencies=guarded)
async def sample_dataset(specstream: Client, page: str) -> dict:
    """The 10 newest rows of a list, each with its source. Free."""
    return await specstream.sample(list_path(page))


@app.get("/v1/datasets/rows", dependencies=guarded)
async def dataset_rows(specstream: Client, page: str, max_cents: Annotated[int, Query(ge=0, le=100_000)] = 0,
                       since: str = "", new_only: bool = False, cursor: str = "",
                       limit: Annotated[int, Query(ge=1, le=1000)] = 100) -> dict:
    """Rows of a dated list. max_cents is the most this call may spend; 0, the default, only prices the rows."""
    return await specstream.rows(list_path(page), max_cents=max_cents, since=since, new_only=new_only,
                                 cursor=cursor, limit=limit)
