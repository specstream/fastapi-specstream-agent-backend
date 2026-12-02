"""The backend against a mock of api.specstream.ai (httpx.MockTransport): offline, no key, nothing spent."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.specstream import SpecStream

SEEN: list[httpx.Request] = []


def fake_api(request: httpx.Request) -> httpx.Response:
    SEEN.append(request)
    path = request.url.path
    body = json.loads(request.content) if request.content else {}
    if request.headers.get("Authorization") == "Bearer low-balance":
        return httpx.Response(402, json={"error": {"code": "payment_required", "message": "Add credit.", "details": {}}})
    if path == "/v1/web-search":
        if body["q"] == "nothing at all":
            return httpx.Response(200, json={"data": {"answer": None, "sources": [], "rows": [], "price_usd": 0.001}})
        if body["q"] == "too fast":
            return httpx.Response(429, headers={"Retry-After": "30"}, json={"error": {"code": "rate_limited", "message": "Slow down."}})
        return httpx.Response(200, json={"data": {
            "kind": "fact", "request_id": "req_1", "took_ms": 937, "price_usd": 0.001,
            "answer": {"value": "August 2, 2025", "page": "https://eu.example/ai-act"},
            "sources": [
                {"url": "https://eu.example/ai-act", "title": "AI Act timeline", "site": "eu.example", "snippet": "GPAI rules apply",
                 "published": "2025-07-30", "cited": True},
                {"url": "https://blog.example/x", "title": None, "site": None, "snippet": None},
            ]}})
    if path == "/v1/extract":
        return httpx.Response(200, json={"data": {"price_usd": 0.0008, "results": [
            {"url": body["urls"][0], "status": "ok", "title": "Example Domain", "text": "# Example Domain", "published": None,
             "read_from": "live"},
            {"url": "https://gone.example/", "status": "not_found", "title": None, "text": None},
        ]}})
    if path == "/v1/data/lists":
        if request.url.params["page"] == "/data/missing":
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "This page has no list for sale.", "details": {}}})
        return httpx.Response(200, json={"page": "/data/grants", "title": "Open federal grant opportunities", "rows": 1097,
                                         "columns": ["Opportunity number", "Title", "Agency"], "price_usd": 54.85})
    if path == "/v1/data/lists/sample":
        return httpx.Response(200, json={"page": "/data/grants", "columns": ["Title", "Agency"],
                                         "rows": [{"_id": "a", "Title": "Rural health", "Agency": None}]})
    if path == "/v1/data/lists/search":
        return httpx.Response(200, json={"lists": [{"page": "/data/grants/category/health", "rows": 675, "price_usd": 33.75}]})
    if path == "/v1/data/lists/rows":
        if request.url.params["max_cents"] == "0":
            return httpx.Response(200, json={"rows_waiting": 40, "new_rows_waiting": 12, "price_cents_all": 60})
        return httpx.Response(200, json={"columns": ["Title"], "rows": [["Rural health"]], "price_cents": 5, "next_cursor": None})
    return httpx.Response(404, json={"error": {"code": "not_found", "message": "Not found"}})


@pytest.fixture
def api(monkeypatch):
    def make(key: str = "test-key", token: str = "") -> TestClient:
        monkeypatch.setenv("BACKEND_TOKEN", token)
        app.state.specstream = SpecStream(key=key, transport=httpx.MockTransport(fake_api))
        return TestClient(app)

    SEEN.clear()
    yield make
    app.state.specstream = None


def test_web_search_fast_by_default_with_null_fields(api):
    with api() as c:
        r = c.post("/v1/web-search", json={"q": "When do the AI Act GPAI rules apply?"})
    assert r.status_code == 200
    sent = SEEN[-1]
    assert sent.headers["Authorization"] == "Bearer test-key"
    assert json.loads(sent.content) == {"q": "When do the AI Act GPAI rules apply?", "speed": "fast"}
    out = r.json()
    assert out["answer"] == "August 2, 2025" and out["answer_page"] == "https://eu.example/ai-act"
    assert out["sources"][1] == {"url": "https://blog.example/x", "title": "", "site": "", "snippet": "", "published": None, "cited": False}
    assert out["took_ms"] == 937


def test_default_tier_and_empty_result(api):
    with api() as c:
        r = c.post("/v1/web-search", json={"q": "nothing at all", "fast": False})
    assert json.loads(SEEN[-1].content) == {"q": "nothing at all"}
    assert r.json()["answer"] is None and r.json()["sources"] == []


def test_extract_reads_markdown_and_nulls(api):
    with api() as c:
        r = c.post("/v1/extract", json={"urls": ["https://example.com/"], "query": "domain"})
    assert json.loads(SEEN[-1].content) == {"urls": ["https://example.com/"], "format": "markdown", "query": "domain"}
    pages = r.json()["pages"]
    assert pages[0]["text"] == "# Example Domain" and pages[0]["read_from"] == "live"
    assert pages[1] == {"url": "https://gone.example/", "status": "not_found", "title": "", "text": "", "published": None, "read_from": None}


def test_extract_refuses_non_http_urls(api):
    with api() as c:
        assert c.post("/v1/extract", json={"urls": ["javascript:alert(1)"]}).status_code == 422
        assert c.post("/v1/extract", json={"urls": []}).status_code == 422
    assert SEEN == []


def test_datasets_are_free_and_send_no_key(api):
    with api(key="") as c:
        assert c.get("/v1/datasets/describe", params={"page": "/data/grants"}).json()["rows"] == 1097
        assert c.get("/v1/datasets/sample", params={"page": "data/grants"}).json()["rows"][0]["Agency"] is None
        assert c.get("/v1/datasets/search", params={"q": "health", "family": "grants"}).json()["lists"][0]["rows"] == 675
    assert all("Authorization" not in s.headers for s in SEEN)


def test_dataset_path_is_checked(api):
    with api() as c:
        assert c.get("/v1/datasets/describe", params={"page": "/v1/account/keys"}).status_code == 422
        assert c.get("/v1/datasets/describe", params={"page": "/data/../v1"}).status_code == 422
        missing = c.get("/v1/datasets/describe", params={"page": "/data/missing"})
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"


def test_rows_only_price_by_default_then_spend_within_max(api):
    with api() as c:
        priced = c.get("/v1/datasets/rows", params={"page": "/data/grants"}).json()
        assert SEEN[-1].url.params["max_cents"] == "0"
        assert priced["new_rows_waiting"] == 12
        taken = c.get("/v1/datasets/rows", params={"page": "/data/grants", "max_cents": 50, "new_only": True}).json()
    assert SEEN[-1].url.params["new_only"] == "true" and SEEN[-1].url.params["max_cents"] == "50"
    assert taken["rows"] == [["Rural health"]]


def test_specstream_errors_keep_status_and_code(api):
    with api(key="low-balance") as c:
        r = c.post("/v1/web-search", json={"q": "q"})
    assert r.status_code == 402 and r.json()["error"]["code"] == "payment_required"
    with api() as c:
        r = c.post("/v1/web-search", json={"q": "too fast"})
    assert r.status_code == 429 and "30 seconds" in r.json()["error"]["message"]


def test_missing_server_key(api):
    with api(key="") as c:
        r = c.post("/v1/web-search", json={"q": "q"})
    assert r.status_code == 500 and r.json()["error"]["code"] == "missing_api_key"
    assert SEEN == []


def test_backend_token_guards_every_route_but_health(api):
    with api(token="s3cret-token") as c:
        assert c.get("/healthz").status_code == 200
        assert c.post("/v1/web-search", json={"q": "q"}).status_code == 401
        assert c.post("/v1/web-search", json={"q": "q"}, headers={"Authorization": "Bearer wrong"}).status_code == 401
        ok = c.post("/v1/web-search", json={"q": "q"}, headers={"Authorization": "Bearer s3cret-token"})
    assert ok.status_code == 200
