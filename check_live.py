"""Run the backend's free routes against the live API, and check the paid routes answer. Spends nothing.

    python check_live.py

The dataset routes run through the app itself (FastAPI's TestClient) to api.specstream.ai with no key. The paid
SpecStream routes are called with no key, which SpecStream answers with 402 and runs nothing.
"""
import httpx
from fastapi.testclient import TestClient

from app.main import app
from app.specstream import API, SpecStream

app.state.specstream = SpecStream(key="")
with TestClient(app) as c:
    info = c.get("/v1/datasets/describe", params={"page": "/data/grants"}).json()
    print(f"{info['title']}: {info['rows']:,} rows, {len(info['columns'])} columns, updated {info.get('updated')}")
    sample = c.get("/v1/datasets/sample", params={"page": "/data/grants"}).json()
    print(f"  sample: {len(sample['rows'])} free rows, first: {sample['rows'][0].get('Title', '')[:70]}")
    found = c.get("/v1/datasets/search", params={"q": "health", "family": "grants", "limit": 3}).json()
    for item in found["lists"]:
        print(f"  {item['rows']:>6,}  {item['page']}")

for path, body in (("/v1/web-search", {"q": "capital of France", "speed": "fast"}), ("/v1/extract", {"urls": ["https://example.com/"]})):
    r = httpx.post(API + path, json=body, timeout=60)
    assert r.status_code == 402 and r.json().get("x402Version"), (path, r.status_code, r.text[:200])
    print(f"{path:15} answers 402 without a key: set SPECSTREAM_API_KEY to search and read pages")
