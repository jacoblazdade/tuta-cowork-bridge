# SPDX-License-Identifier: AGPL-3.0-or-later
"""Command line entry point.

    tuta-cowork-bridge serve        Streamable HTTP MCP and the read-only REST API (/api/v1) on
                                    TCB_HOST:TCB_PORT (loopback only by default)
    tuta-cowork-bridge stdio        stdio transport for local clients (Claude Code / Desktop)
    tuta-cowork-bridge check        configuration self-check; prints no secret values
    tuta-cowork-bridge live-check   logs in to Tuta and prints counts only (no mail content)
    tuta-cowork-bridge gen-api-key  create/rotate the MCP API key in the credential store
    tuta-cowork-bridge totp-code    current 6-digit code from the stored TOTP seed (to confirm
                                    a newly added second factor in Tuta)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Callable

from . import __version__, vendor

vendor.setup()

from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

from .config import Settings  # noqa: E402
from .credentials import CredentialError, CredentialStore  # noqa: E402
from .http import Guard  # noqa: E402
from .logs import register_secret, setup_logging  # noqa: E402
from .mail import MailReader  # noqa: E402
from .rest import PREFIX as API_PREFIX, RestApi  # noqa: E402
from .session import TutaClient, TutaSession  # noqa: E402
from .tools import ToolRunner, allowed_tools, build_server, verify_allowlist  # noqa: E402
from .write import AuditLog, MailWriter  # noqa: E402


@dataclass
class Bridge:
    """The one set of objects every transport uses: MCP over HTTP, MCP over stdio and REST."""
    mcp: Any
    tuta: TutaSession
    store: CredentialStore
    reader: MailReader
    runner: ToolRunner


def assemble(settings: Settings, store: CredentialStore | None = None,
             client_factory: Callable = TutaClient, audit: AuditLog | None = None) -> Bridge:
    store = store or CredentialStore(settings)

    def load_tuta():
        creds = store.tuta()
        register_secret(creds.password)
        register_secret(creds.totp_secret)
        return creds

    tuta = TutaSession(load_tuta, client_factory)
    reader = MailReader(tuta)
    runner = ToolRunner(settings.tool_timeout, settings.max_concurrent_tools)
    writer = None
    if settings.write_groups:
        if not settings.audit_file and audit is None:
            raise CredentialError("TCB_WRITE_TOOLS needs TCB_AUDIT_FILE (undo and daily limits depend on it)")
        writer = MailWriter(tuta, reader, audit or AuditLog(settings.audit_file),
                            daily_write_limit=settings.daily_write_limit,
                            daily_send_limit=settings.daily_send_limit,
                            send_allowlist=settings.send_allowlist)
    mcp = build_server(reader, tuta, runner, settings.source_url, writer, settings.write_groups)
    return Bridge(mcp, tuta, store, reader, runner)


def build(settings: Settings, store: CredentialStore | None = None,
          client_factory: Callable = TutaClient, audit: AuditLog | None = None) -> tuple:
    b = assemble(settings, store, client_factory, audit)
    return b.mcp, b.tuta, b.store


def build_http_app(settings: Settings, store: CredentialStore | None = None,
                   client_factory: Callable = TutaClient, audit: AuditLog | None = None) -> tuple:
    """The network service: MCP Streamable HTTP at TCB_MCP_PATH and the read-only REST adapter
    under /api/v1, behind one guard and on one Tuta session. Write groups are those of
    settings.for_http()."""
    settings = settings.for_http()
    b = assemble(settings, store, client_factory, audit)
    mcp, tuta, store = b.mcp, b.tuta, b.store
    api_key = store.api_key()  # fail fast if missing
    register_secret(api_key)
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=settings.allowed_hosts,
        allowed_origins=list(settings.allowed_origins),
    )
    inner = mcp.streamable_http_app(
        streamable_http_path=settings.mcp_path,
        json_response=True,
        stateless_http=True,
        max_request_body_size=settings.max_body_bytes,
        transport_security=security,
        host=settings.host,
    )
    api = RestApi(b.reader, tuta, b.runner, store.status, settings.write_groups)
    app = Guard(inner, api_key=api_key, mcp_path=settings.mcp_path, allowed_tools=allowed_tools(settings.write_groups),
                allowed_origins=settings.allowed_origins, max_body=settings.max_body_bytes,
                rate_per_minute=settings.rate_per_minute, api=api, api_prefix=API_PREFIX,
                allowed_hosts=settings.allowed_hosts)
    return app, mcp, tuta


def uvicorn_server(settings: Settings, app):
    import uvicorn

    config = uvicorn.Config(
        app, host=settings.host, port=settings.port, log_config=None, access_log=False,
        proxy_headers=False, server_header=False, date_header=False, lifespan="on",
        limit_concurrency=64, timeout_keep_alive=5, timeout_graceful_shutdown=10,
        h11_max_incomplete_event_size=64 * 1024,
    )
    return uvicorn.Server(config)


async def _serve(settings: Settings) -> None:
    settings = settings.for_http()
    app, mcp, tuta = build_http_app(settings)
    await verify_allowlist(mcp, allowed_tools(settings.write_groups))
    try:
        await uvicorn_server(settings, app).serve()
    finally:
        await tuta.close()


async def _stdio(settings: Settings) -> None:
    """Ends when the client closes stdin or the process gets SIGTERM/SIGINT/SIGHUP. Either
    way the Tuta session is logged out, so restarts of the client leave no sessions behind."""
    mcp, tuta, _ = build(settings)
    await verify_allowlist(mcp, allowed_tools(settings.write_groups))
    loop = asyncio.get_running_loop()
    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    stopping: list[asyncio.Task] = []

    async def stop() -> None:
        # Not done by cancelling the transport: its stdin read runs in a thread that cannot
        # be interrupted while the client keeps the pipe open.
        logging.getLogger(__name__).info("stdio bridge stopping on a signal")
        try:
            await tuta.close()
        finally:
            _exit_now()

    def on_signal() -> None:
        if not stopping:
            stopping.append(loop.create_task(stop()))

    for sig in signals:
        loop.add_signal_handler(sig, on_signal)
    try:
        await mcp.run_stdio_async()
    finally:
        for sig in signals:
            loop.remove_signal_handler(sig)
        if stopping:
            await stopping[0]
        else:
            await tuta.close()


def _exit_now() -> None:
    """Ends the process after a signal: the transport is still blocked reading stdin and
    would keep the interpreter alive. The Tuta session is already logged out."""
    logging.shutdown()
    os._exit(0)


def _vendor_pins() -> dict:
    pins = {}
    for name in vendor.UPSTREAMS:
        path = vendor.VENDOR_DIR / name
        try:
            rev = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], stdin=subprocess.DEVNULL,
                                 capture_output=True, text=True, timeout=10).stdout.strip()
            tag = subprocess.run(["git", "-C", str(path), "describe", "--tags", "--exact-match"],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10).stdout.strip()
        except OSError:
            rev, tag = "", ""
        pins[name] = {"commit": rev or "unknown", "tag": tag or None}
    return pins


async def _check(settings: Settings) -> int:
    store = CredentialStore(settings)
    mcp, _, _ = build(settings, store)
    try:
        await verify_allowlist(mcp, allowed_tools(settings.write_groups))
        allowlist_ok = True
    except RuntimeError:
        allowlist_ok = False
    items = store.status()
    report = {
        "version": __version__,
        "listen": f"{settings.host}:{settings.port}{settings.mcp_path}",
        "public_hosts_configured": len(settings.public_hosts),
        "credential_backend": settings.credential_backend,
        "credentials_present": items,
        "tool_allowlist_ok": allowlist_ok,
        "write_groups": list(settings.write_groups),
        "http_write_groups": list(settings.for_http().write_groups),
        "rest_api": f"{API_PREFIX} (read-only)",
        "local_hosts": list(settings.local_hosts),
        "send_allowlist_entries": len(settings.send_allowlist) if "send" in settings.write_groups else 0,
        "tools": sorted(allowed_tools(settings.write_groups)),
        "upstream": _vendor_pins(),
        "telemetry_env": os.environ.get("TUTAPROXY_TELEMETRY"),
    }
    print(json.dumps(report, indent=2))
    ok = allowlist_ok and items["TUTA_EMAIL"] and items["TUTA_PASSWORD"] and items["TCB_API_KEY"]
    return 0 if ok else 1


async def _live_check(settings: Settings) -> int:
    """Minimal live read: counts and booleans only, never names, subjects or bodies."""
    _, tuta, store = build(settings)
    reader = MailReader(tuta)
    try:
        folders = (await reader.list_folders())["folders"]
        page = await reader.list_emails("inbox", limit=3)
        report = {
            "login": "ok",
            "folders": len(folders),
            "folder_types_present": sorted({f["type"] for f in folders}),
            "inbox_page_size": len(page["emails"]),
            "inbox_page_decrypted": sum(1 for e in page["emails"] if e["subject"] != "(cannot decrypt)"),
            "inbox_has_more": page["next_cursor"] is not None,
        }
        print(json.dumps(report, indent=2))
        return 0
    finally:
        await tuta.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="tuta-cowork-bridge", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["serve", "stdio", "check", "live-check", "gen-api-key", "totp-code"])
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)

    try:
        settings = Settings.from_env()
    except ValueError as e:
        print(f"configuration error: {e}", file=sys.stderr)
        sys.exit(2)
    setup_logging(settings.log_level, os.environ.get("TCB_LOG_FILE") or None)
    try:
        if args.command == "serve":
            asyncio.run(_serve(settings))
        elif args.command == "stdio":
            asyncio.run(_stdio(settings))
        elif args.command == "check":
            sys.exit(asyncio.run(_check(settings)))
        elif args.command == "live-check":
            sys.exit(asyncio.run(_live_check(settings)))
        elif args.command == "gen-api-key":
            CredentialStore(settings).generate_api_key()
            print(f"API key stored ({settings.credential_backend}: {settings.keychain_service} / TCB_API_KEY). "
                  "Restart the service to use it.")
        elif args.command == "totp-code":
            from tuta.crypto import generate_totp

            seed = CredentialStore(settings).get("TUTA_TOTP_SECRET")
            if not seed:
                raise CredentialError("no TUTA_TOTP_SECRET stored")
            print(f"{generate_totp(seed):06d}  (valid for the current 30 s window)")
    except CredentialError as e:
        print(f"credential error: {e}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
