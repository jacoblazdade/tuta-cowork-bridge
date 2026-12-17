# SPDX-License-Identifier: AGPL-3.0-or-later
"""The read-only REST adapter: same data as the MCP tools, plain HTTP semantics, no writes."""

import json
import logging
import os
import tempfile

import httpx
import pytest

from tuta_cowork_bridge.config import Settings
from tuta_cowork_bridge.main import build_http_app
from tuta_cowork_bridge.tools import READ_TOOLS

from conftest import API_KEY, FakeStore
from fakes import EMAIL, PASSWORD, FakeTutaClient
from test_http import HOST, call, http, running  # noqa: F401  (http is a fixture)

KEY = {"x-api-key": API_KEY}
AUDIT = os.path.join(tempfile.mkdtemp(prefix="tcb-test-"), "audit.jsonl")  # never written: no write happens
MISSING = "BAG000000001/MISSING00000"


async def get(c, path, **kwargs):
    return await c.get("/api/v1" + path, headers=kwargs.pop("headers", KEY), **kwargs)


async def tool(c, name, **arguments):
    result = (await call(c, "tools/call", {"name": name, "arguments": arguments})).json()["result"]
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


# -- authentication and routing ------------------------------------------------------


@pytest.mark.parametrize("path", ["/health", "/auth", "/folders", "/emails", "/emails/search", "/nope"])
@pytest.mark.parametrize("key", [None, "wrong", API_KEY[:-1]])
async def test_every_route_needs_the_api_key(http, path, key):
    r = await get(http, path, headers={"x-api-key": key} if key else {})
    assert r.status_code == 401 and r.json() == {"error": "unauthorized"}
    assert http.fake.logins == 0


async def test_unknown_endpoint_and_prefix_lookalike(http):
    assert (await get(http, "/nope")).json() == {"error": {"code": "not_found", "message": "no such endpoint"}}
    assert (await http.get("/api/v1x/health", headers=KEY)).status_code == 404
    assert (await http.get("/api/v2/health", headers=KEY)).status_code == 404


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("path", ["/emails", "/emails/BAG000000001/M00000000001", "/folders", "/emails/search"])
async def test_only_get_is_accepted(http, method, path):
    r = await http.request(method, "/api/v1" + path, headers=KEY, json={"email_ids": ["BAG000000001/M00000000001"]})
    assert r.status_code == 405 and r.json()["error"]["code"] == "method_not_allowed"
    assert http.fake.modifications == [] and http.fake.writes == [] and http.fake.logins == 0


@pytest.mark.settings({"TCB_WRITE_TOOLS": "organize,folders,send", "TCB_AUDIT_FILE": AUDIT})
async def test_no_write_route_even_with_write_tools_enabled(http):
    for path in ("/emails/move", "/emails/trash", "/emails/BAG000000001/M00000000001/trash", "/send", "/drafts"):
        r = await http.post("/api/v1" + path, headers=KEY, json={})
        assert r.status_code == 405
    assert http.fake.modifications == [] and http.fake.sent == []


async def test_foreign_origin_and_unknown_host_rejected(http):
    r = await get(http, "/folders", headers={**KEY, "origin": "https://evil.example"})
    assert r.status_code == 403
    r = await get(http, "/folders", headers={**KEY, "host": "attacker.example"})
    assert r.status_code == 421
    r = await get(http, "/folders", headers={**KEY, "host": "host.docker.internal:8080"})
    assert r.status_code == 421  # not configured in this fixture
    assert http.fake.logins == 0


@pytest.mark.settings({"TCB_LOCAL_HOSTS": "host.docker.internal"})
async def test_docker_host_name_is_accepted_when_configured(http):
    docker = {"host": "host.docker.internal:8080"}
    assert (await get(http, "/folders", headers={**KEY, **docker})).status_code == 200
    r = await call(http, "tools/list", **docker)  # the MCP endpoint accepts the same name
    assert r.status_code == 200 and "tools" in r.json()["result"]
    assert (await get(http, "/folders", headers={**KEY, "host": "host.docker.internal:9999"})).status_code == 421
    assert (await get(http, "/folders", headers={"host": "host.docker.internal:8080"})).status_code == 401


# -- health and authentication status ---------------------------------------------------


async def test_health_answers_without_touching_tuta(http):
    r = await get(http, "/health")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["status"] == "ok" and body["bridge"] == "tuta-cowork-bridge"
    assert body["tuta_session"] == {"logged_in": False, "login_paused_seconds": 0, "last_error": None}
    assert http.fake.logins == 0


async def test_deep_health_reads_the_folder_list(http):
    body = (await get(http, "/health?deep=true")).json()
    assert body["status"] == "ok" and body["mailbox"] == {"reachable": True, "folders": 8}
    assert body["tuta_session"]["logged_in"] is True and http.fake.logins == 1
    assert "Receipts" not in json.dumps(body)  # counts only, no folder names


async def test_deep_health_reports_a_rejected_login_without_retrying():
    fake = FakeTutaClient(password="the password in Tuta")
    app, _, _ = build_http_app(Settings.from_env({"TCB_PUBLIC_HOSTS": HOST}), FakeStore(), lambda: fake)
    async with running(app.app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"https://{HOST}") as c:
            first, second = await get(c, "/health?deep=true"), await get(c, "/health?deep=1")
            shallow, auth, listing = await get(c, "/health"), await get(c, "/auth"), await get(c, "/emails")
    for r in (first, second):
        assert r.status_code == 503 and r.json()["status"] == "degraded"
        assert r.json()["mailbox"]["code"] == "login_unavailable" and "setup.sh --credentials" in r.text
    assert fake.logins == 1  # the second probe hit the pause, not Tuta
    assert shallow.status_code == 200 and shallow.json()["tuta_session"]["last_error"] == "rejected credentials"
    assert auth.json()["tuta_session"]["login_paused_seconds"] > 0
    assert listing.status_code == 503 and listing.json()["error"]["code"] == "login_unavailable"
    for r in (first, second, shallow, auth, listing):
        assert PASSWORD not in r.text and API_KEY not in r.text and EMAIL not in r.text


async def test_auth_status_has_booleans_only(http):
    await get(http, "/folders")
    body = (await get(http, "/auth")).json()
    assert body == {
        "tuta_session": {"logged_in": True, "login_paused_seconds": 0, "last_error": None},
        "credentials_present": {"TUTA_EMAIL": True, "TUTA_PASSWORD": True, "TUTA_TOTP_SECRET": False,
                                "TCB_API_KEY": True},
        "read_only": True,
        "write_groups": [],
    }


# -- same answers as the MCP tools ---------------------------------------------------------


async def test_routes_return_what_the_tools_return(http):
    newest = (await tool(http, "list_emails", limit=1))["emails"][0]["email_id"]
    pairs = [
        ("/folders", ("list_folders", {})),
        ("/emails?folder=inbox&limit=7&unread_only=true", ("list_emails", dict(folder="inbox", limit=7, unread_only=True))),
        ("/emails/search?sender=alice&subject=report&limit=5&max_scan=100",
         ("search_emails", dict(sender="alice", subject="report", limit=5, max_scan=100))),
        ("/emails/search?folder=sent&has_attachments=false&since=2026-10-01",
         ("search_emails", dict(folder="sent", has_attachments=False, since="2026-10-01"))),
        (f"/emails/{newest}?max_chars=600", ("read_email", dict(email_id=newest, max_chars=600))),
        (f"/emails/{newest}/metadata", ("get_email_metadata", dict(email_id=newest))),
        (f"/emails/{newest}/thread?limit=5&include_bodies=true", ("get_thread", dict(email_id=newest, limit=5, include_bodies=True))),
    ]
    for path, (name, arguments) in pairs:
        r = await get(http, path)
        assert r.status_code == 200, (path, r.text)
        assert r.json() == await tool(http, name, **arguments), path
    assert http.fake.logins == 1  # REST and MCP share the one Tuta session
    assert http.fake.modifications == [] and http.fake.writes == []


async def test_pagination_with_next_cursor(http):
    seen, cursor, pages = [], None, 0
    while True:
        page = (await get(http, "/emails", params={"limit": 10, **({"cursor": cursor} if cursor else {})})).json()
        seen += [e["email_id"] for e in page["emails"]]
        cursor, pages = page["next_cursor"], pages + 1
        if not cursor:
            break
        assert pages < 10
    assert len(seen) == len(set(seen)) == 31  # the fake inbox


async def test_message_with_attachment_information(http):
    hit = (await get(http, "/emails/search", params={"has_attachments": "true"})).json()["emails"][0]
    mail = (await get(http, f"/emails/{hit['email_id']}")).json()
    assert mail["attachments"] == [{"name": "agenda.pdf", "mime": "application/pdf"}]
    assert mail["unread"] == hit["unread"] and "untrusted" in mail["notice"]
    meta = (await get(http, f"/emails/{hit['email_id']}/metadata")).json()
    assert "body" not in meta and meta["attachments"] == mail["attachments"]


async def test_non_ascii_text_is_returned_as_utf8(http):
    r = await get(http, "/emails/search", params={"subject": "Übung"})
    assert r.status_code == 200 and r.json()["emails"] == []
    assert r.headers["content-type"] == "application/json; charset=utf-8"


# -- errors ----------------------------------------------------------------------------------


@pytest.mark.parametrize("query, fragment", [
    ("/emails?limt=5", "unknown parameter 'limt'"),
    ("/emails?limit=five", "must be an integer"),
    ("/emails?limit=5&limit=6", "more than once"),
    ("/emails?unread_only=yes", "must be true or false"),
    ("/emails/search?since=yesterday", "invalid date"),
    ("/emails/search?folder=Nope", "unknown folder"),
    ("/emails?cursor=../../x", "invalid cursor"),
    ("/folders?x=1", "unknown parameter"),
    ("/emails/BAG000000001/bad$id", "email_id must look like"),
    ("/health?deep=maybe", "must be true or false"),
])
async def test_invalid_requests_are_400(http, query, fragment):
    r = await get(http, query)
    assert r.status_code == 400, r.text
    assert r.json()["error"]["code"] == "invalid_request" and fragment in r.json()["error"]["message"]
    assert http.fake.modifications == []


async def test_missing_message_is_404(http):
    for suffix in ("", "/metadata", "/thread"):
        r = await get(http, f"/emails/{MISSING}{suffix}")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
        assert "TutaAPI" not in r.text and "Traceback" not in r.text


async def test_logs_have_no_query_strings_or_content(http, caplog):
    caplog.set_level(logging.DEBUG)
    await get(http, "/emails/search", params={"sender": "alice@example.org", "subject": "Project kickoff"})
    await get(http, "/emails/BAG000000001/M00000000029")
    await get(http, "/health", headers={"x-api-key": "guess-" + API_KEY[:10]})
    from tuta_cowork_bridge.logs import RedactingFormatter
    out = "\n".join(RedactingFormatter("%(message)s").format(r) for r in caplog.records
                    if r.name.startswith("tuta_cowork_bridge"))  # not the test client's own request log
    assert "GET /api/v1/emails/search -> 200" in out
    for leak in (API_KEY, PASSWORD, "Project kickoff", "Body 29", "alice", "sender=", EMAIL):
        assert leak not in out


# -- the network service gets its own write switch ----------------------------------------------


def test_http_write_groups_setting():
    env = {"TCB_WRITE_TOOLS": "organize,send", "TCB_AUDIT_FILE": "/x/audit.jsonl"}
    assert Settings.from_env(env).for_http().write_groups == ("organize", "send")  # unset: unchanged behaviour
    split = Settings.from_env({**env, "TCB_HTTP_WRITE_TOOLS": ""})
    assert split.write_groups == ("organize", "send") and split.for_http().write_groups == ()
    assert Settings.from_env({**env, "TCB_HTTP_WRITE_TOOLS": "organize"}).for_http().write_groups == ("organize",)
    with pytest.raises(ValueError, match="TCB_HTTP_WRITE_TOOLS"):
        Settings.from_env({"TCB_HTTP_WRITE_TOOLS": "delete"})
    with pytest.raises(ValueError, match="TCB_LOCAL_HOSTS"):
        Settings.from_env({"TCB_LOCAL_HOSTS": "host.docker.internal:8080"})


@pytest.mark.settings({"TCB_WRITE_TOOLS": "organize,folders,send", "TCB_HTTP_WRITE_TOOLS": "",
                       "TCB_AUDIT_FILE": AUDIT})
async def test_network_service_is_read_only_while_stdio_keeps_write_tools(http):
    tools = (await call(http, "tools/list")).json()["result"]["tools"]
    assert {t["name"] for t in tools} == READ_TOOLS
    r = await call(http, "tools/call", {"name": "trash_emails", "arguments": {"email_ids": ["BAG000000001/M00000000001"]}})
    assert r.status_code == 403
    assert (await get(http, "/auth")).json()["read_only"] is True
    assert http.fake.modifications == []
