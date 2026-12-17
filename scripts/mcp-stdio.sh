#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Starts the bridge for a local MCP client that launches it itself (the Claude desktop
# app, "command" in claude_desktop_config.json). No port and no API key on this path.
#
# Same settings as the launchd service: lib.sh loads bridge.env, which decides the write
# groups, send allowlist, daily limits and audit file, so the client config holds none of
# them. The bridge reads the Tuta credentials from the Keychain at first login. Only
# JSON-RPC may reach stdout; logs go to the usual bridge.log (scripts/logs.sh).
source "$(dirname "$0")/lib.sh"

[[ -f "$TCB_ENV_FILE" ]] || die "missing $TCB_ENV_FILE; run scripts/setup.sh first"
[[ -x "$BIN" ]] || die "missing $BIN; run scripts/setup.sh first"
mkdir -p "$TCB_LOG_DIR"
chmod 700 "$TCB_LOG_DIR"

cd "$REPO_DIR"
export TCB_LOG_FILE="$TCB_LOG_DIR/bridge.log" TUTAPROXY_TELEMETRY=false PYTHONDONTWRITEBYTECODE=1
exec "$BIN" stdio
