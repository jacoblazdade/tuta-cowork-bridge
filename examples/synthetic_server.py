# SPDX-License-Identifier: AGPL-3.0-or-later
"""The bridge's network service with a synthetic mailbox, for building integrations.

Runs the real application (guard, MCP endpoint, REST adapter) on top of the in-memory
fake Tuta client from the test suite: about thirty made-up emails, no Tuta account, no
Keychain, no network access. Nothing here is a secret; the API key is fixed and public.

    uv run python examples/synthetic_server.py          # http://127.0.0.1:8099
    curl -H @examples/synthetic-key.header http://127.0.0.1:8099/api/v1/emails?limit=3

The header file holds the public demo key (SYNTHETIC_API_KEY below).

From a Docker Desktop container (n8n): http://host.docker.internal:8099/api/v1/...
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from tuta_cowork_bridge.config import Settings  # noqa: E402
from tuta_cowork_bridge.credentials import TutaCredentials  # noqa: E402
from tuta_cowork_bridge.logs import setup_logging  # noqa: E402
from tuta_cowork_bridge.main import build_http_app, uvicorn_server  # noqa: E402

from fakes import EMAIL, PASSWORD, FakeTutaClient  # noqa: E402

SYNTHETIC_API_KEY = "synthetic-demo-key-not-a-secret-0000"
PORT = 8099


class SyntheticStore:
    def tuta(self):
        return TutaCredentials(EMAIL, PASSWORD, None)

    def api_key(self):
        return SYNTHETIC_API_KEY

    def status(self):
        return {"TUTA_EMAIL": True, "TUTA_PASSWORD": True, "TUTA_TOTP_SECRET": False, "TCB_API_KEY": True}


def build(port: int = PORT):
    settings = Settings.from_env({"TCB_PORT": str(port), "TCB_LOCAL_HOSTS": "host.docker.internal",
                                  "TCB_HTTP_WRITE_TOOLS": ""})
    fake = FakeTutaClient()
    app, _, tuta = build_http_app(settings, SyntheticStore(), lambda: fake)
    return settings, app, tuta


async def main() -> None:
    setup_logging("INFO")
    settings, app, tuta = build(int(os.environ.get("PORT", PORT)))
    print(f"synthetic bridge on http://{settings.host}:{settings.port}  (MCP {settings.mcp_path}, REST /api/v1)",
          file=sys.stderr)
    try:
        await uvicorn_server(settings, app).serve()
    finally:
        await tuta.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
