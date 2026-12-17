# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only REST adapter for clients that are not MCP clients (n8n's HTTP Request node,
a web application's server side, curl, health monitors).

It is a second way to address the same objects, not a second implementation: every route
calls the MailReader method behind the MCP tool of the same name through the same
ToolRunner (timeout, concurrency cap, sanitized errors) and returns the same JSON. What it
adds over a JSON-RPC tools/call is plain HTTP: GET with query parameters, and an HTTP
status per outcome so a workflow can branch on failure without parsing a result.

All routes are GET, sit behind http.Guard (API key, rate limit, Host and Origin checks) and
cannot modify the mailbox; write tools exist only as MCP tools.

    GET /api/v1/health                      process and session state; ?deep=true also reads the folder list
    GET /api/v1/auth                        Tuta session state and which credential items exist (booleans)
    GET /api/v1/folders                     list_folders
    GET /api/v1/emails                      list_emails      folder, limit, cursor, unread_only
    GET /api/v1/emails/search               search_emails    same filters as the tool
    GET /api/v1/emails/{list}/{id}          read_email       max_chars
    GET /api/v1/emails/{list}/{id}/metadata get_email_metadata
    GET /api/v1/emails/{list}/{id}/thread   get_thread       limit, include_bodies
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qsl

from . import __version__
from .mail import MailReader, make_email_id
from .session import TutaSession
from .tools import ERROR_KINDS, ToolRunner

PREFIX = "/api/v1"

_STR, _INT, _BOOL = "string", "integer", "boolean"
_LIST = {"folder": _STR, "limit": _INT, "cursor": _STR, "unread_only": _BOOL}
_SEARCH = {"folder": _STR, "sender": _STR, "recipient": _STR, "correspondent": _STR, "subject": _STR,
           "since": _STR, "until": _STR, "unread": _BOOL, "has_attachments": _BOOL, "body_contains": _STR,
           "limit": _INT, "max_scan": _INT, "cursor": _STR}


class BadRequest(ValueError):
    pass


def _query(scope, spec: dict[str, str]) -> dict[str, Any]:
    """Query string -> keyword arguments. Unknown, repeated or mistyped parameters are an
    error rather than ignored: a misspelt filter must not silently return everything."""
    try:
        pairs = parse_qsl(scope.get("query_string", b"").decode("utf-8"), keep_blank_values=True,
                          strict_parsing=bool(scope.get("query_string")), max_num_fields=32)
    except ValueError:
        raise BadRequest("malformed query string") from None
    out: dict[str, Any] = {}
    for key, value in pairs:
        kind = spec.get(key)
        if kind is None:
            raise BadRequest(f"unknown parameter {key!r}; allowed: {', '.join(sorted(spec)) or 'none'}")
        if key in out:
            raise BadRequest(f"parameter {key!r} given more than once")
        if kind == _INT:
            if not value.lstrip("-").isdigit() or len(value) > 9:
                raise BadRequest(f"parameter {key!r} must be an integer")
            out[key] = int(value)
        elif kind == _BOOL:
            if value.lower() not in ("true", "false", "1", "0"):
                raise BadRequest(f"parameter {key!r} must be true or false")
            out[key] = value.lower() in ("true", "1")
        elif value:
            out[key] = value
    return out


class RestApi:
    def __init__(self, reader: MailReader, tuta: TutaSession, runner: ToolRunner,
                 credential_status: Callable[[], dict[str, bool]], write_groups: tuple[str, ...] = ()):
        self._reader, self._tuta, self._runner = reader, tuta, runner
        self._credential_status = credential_status
        self._write_groups = write_groups

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("method") not in ("GET", "HEAD"):
            return await self._reply(send, 405, _error("method_not_allowed", "this API is read-only: GET only"),
                                     [(b"allow", b"GET, HEAD")])
        parts = [p for p in scope.get("path", "")[len(PREFIX):].split("/") if p]
        try:
            status, body = await self._route(scope, parts)
        except BadRequest as e:
            status, body = 400, _error("invalid_request", str(e))
        await self._reply(send, status, body, head=scope.get("method") == "HEAD")

    async def _route(self, scope, parts: list[str]) -> tuple[int, dict]:
        r = self._reader
        match parts:
            case ["health"]:
                return await self._health(_query(scope, {"deep": _BOOL}).get("deep", False))
            case ["auth"]:
                _query(scope, {})
                return 200, {
                    "tuta_session": self._tuta.status(),
                    "credentials_present": await asyncio.to_thread(self._credential_status),
                    "read_only": not self._write_groups,
                    "write_groups": list(self._write_groups),
                }
            case ["folders"]:
                _query(scope, {})
                return await self._call("list_folders", r.list_folders())
            case ["emails"]:
                return await self._call("list_emails", r.list_emails(**_query(scope, _LIST)))
            case ["emails", "search"]:
                return await self._call("search_emails", r.search_emails(**_query(scope, _SEARCH)))
            case ["emails", list_id, elem_id]:
                args = _query(scope, {"max_chars": _INT})
                return await self._call("read_email", r.read_email(make_email_id(list_id, elem_id), **args))
            case ["emails", list_id, elem_id, "metadata"]:
                _query(scope, {})
                return await self._call("get_email_metadata", r.get_email_metadata(make_email_id(list_id, elem_id)))
            case ["emails", list_id, elem_id, "thread"]:
                args = _query(scope, {"limit": _INT, "include_bodies": _BOOL})
                return await self._call("get_thread", r.get_thread(make_email_id(list_id, elem_id), **args))
        return 404, _error("not_found", "no such endpoint")

    async def _call(self, name: str, coro: Awaitable[dict]) -> tuple[int, dict]:
        result, kind = await self._runner.run(name, coro)
        if kind is None:
            return 200, result
        return ERROR_KINDS[kind], _error(kind, result["error"])

    async def _health(self, deep: bool) -> tuple[int, dict]:
        """Without deep: answers from memory, so it is safe to poll. With deep: one folder-list
        read, which logs in if needed (and therefore respects the login backoff)."""
        body: dict[str, Any] = {"status": "ok", "bridge": "tuta-cowork-bridge", "version": __version__,
                                "tuta_session": self._tuta.status()}
        if not deep:
            return 200, body
        result, kind = await self._runner.run("health", self._reader.list_folders())
        if kind is None:
            body["mailbox"] = {"reachable": True, "folders": len(result["folders"])}
            body["tuta_session"] = self._tuta.status()
            return 200, body
        body.update(status="degraded", mailbox={"reachable": False, "code": kind, "message": result["error"]},
                    tuta_session=self._tuta.status())
        return 503, body

    @staticmethod
    async def _reply(send, status: int, body: dict, extra_headers: list | None = None, head: bool = False) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = [(b"content-type", b"application/json; charset=utf-8"),
                   (b"content-length", str(len(data)).encode()), (b"cache-control", b"no-store"),
                   (b"x-content-type-options", b"nosniff")] + (extra_headers or [])
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": b"" if head else data})


def _error(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}
