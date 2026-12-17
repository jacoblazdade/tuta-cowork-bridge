# SPDX-License-Identifier: AGPL-3.0-or-later
"""The synthetic server and the n8n example stay in step with the real routes."""

import importlib.util
import json
import re
from pathlib import Path

import httpx

from test_http import running

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = json.loads((ROOT / "examples/n8n/tuta-read-only-example.json").read_text())


def _synthetic():
    spec = importlib.util.spec_from_file_location("synthetic_server", ROOT / "examples/synthetic_server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_workflow_cannot_run_by_itself_or_write():
    assert WORKFLOW["active"] is False
    types = {n["type"] for n in WORKFLOW["nodes"]}
    assert types == {"n8n-nodes-base.manualTrigger", "n8n-nodes-base.httpRequest", "n8n-nodes-base.splitOut",
                     "n8n-nodes-base.set", "n8n-nodes-base.stickyNote"}
    for node in WORKFLOW["nodes"]:
        if node["type"] == "n8n-nodes-base.httpRequest":
            assert node["parameters"]["method"] == "GET"
            assert "credentials" not in node  # nothing from a real n8n instance was exported


async def test_workflow_requests_work_against_the_synthetic_server():
    synthetic = _synthetic()
    settings, app, tuta = synthetic.build()
    base = f"http://host.docker.internal:{settings.port}"
    item: dict = {}
    async with running(app.app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base) as c:
            for node in WORKFLOW["nodes"]:
                if node["type"] != "n8n-nodes-base.httpRequest":
                    continue
                p = node["parameters"]
                url = re.sub(r"\{\{\s*\$json\.(\w+)\s*\}\}", lambda m: item[m.group(1)], p["url"].lstrip("="))
                assert url.startswith(base + "/api/v1/"), url
                headers = {h["name"]: h["value"] for h in p["headerParameters"]["parameters"]}
                assert headers == {"X-API-Key": synthetic.SYNTHETIC_API_KEY}
                query = {q["name"]: q["value"] for q in p.get("queryParameters", {}).get("parameters", [])}
                r = await c.get(url, params=query, headers=headers)
                assert r.status_code == 200, (node["name"], r.text)
                if "emails" in r.json():
                    assert len(r.json()["emails"]) == 5
                    item = r.json()["emails"][0]  # what the Split Out node hands on
            last = r.json()
            assert {"email_id", "date", "from", "subject", "body", "attachments"} <= set(last)
            assert (await c.get("/api/v1/health")).status_code == 401
    await tuta.close()
