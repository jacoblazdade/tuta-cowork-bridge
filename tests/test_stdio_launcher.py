# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/mcp-stdio.sh: bridge.env decides the tools and limits, and stdout carries only JSON-RPC.

Uses a throwaway config directory and a file credential backend with no file, so no login can happen.
"""

import json
import os
import subprocess
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "mcp-stdio.sh"
READ_TOOLS = {"list_folders", "list_emails", "search_emails", "read_email", "get_email_metadata", "get_thread",
              "connector_status"}

pytestmark = pytest.mark.skipif(not (REPO / ".venv/bin/tuta-cowork-bridge").exists(), reason="needs the project venv")

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}}
INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def run(tmp_path, bridge_env: str, *messages):
    """Keeps stdin open until every reply is in, like a real client: closing it cancels what's in flight."""
    (tmp_path / "bridge.env").write_text(bridge_env)
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "TCB_CONFIG_DIR": str(tmp_path),
           "TCB_LOG_DIR": str(tmp_path / "logs")}
    all_messages = (INIT, INITIALIZED, *messages)
    p = subprocess.Popen([str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, env=env, cwd="/")
    watchdog = threading.Timer(120, p.kill)
    watchdog.start()
    try:
        p.stdin.write("".join(json.dumps(m) + "\n" for m in all_messages))
        p.stdin.flush()
        wanted, replies = {m["id"] for m in all_messages if "id" in m}, {}
        while wanted - replies.keys():
            line = p.stdout.readline()
            assert line, "bridge closed stdout early"
            reply = json.loads(line)  # stray output fails to parse here
            replies[reply.get("id")] = reply
        p.stdin.close()
        assert p.wait(timeout=30) == 0
        return replies
    finally:
        watchdog.cancel()
        p.kill()


def settings(tmp_path, write_tools: str) -> str:
    return ("TCB_CREDENTIAL_BACKEND=file\n"
            f"TCB_CREDENTIALS_FILE={tmp_path}/no-such-file\n"
            f"TCB_WRITE_TOOLS={write_tools}\n"
            f"TCB_AUDIT_FILE={tmp_path}/audit.jsonl\n")


TOOLS_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


def test_write_tool_switches_come_from_bridge_env(tmp_path):
    replies = run(tmp_path, settings(tmp_path, "organize"), TOOLS_LIST)
    names = {t["name"] for t in replies[2]["result"]["tools"]}
    assert names == READ_TOOLS | {"move_emails", "trash_emails", "restore_emails", "mark_emails"}


def test_empty_write_tools_means_read_only(tmp_path):
    replies = run(tmp_path, settings(tmp_path, ""), TOOLS_LIST)
    assert {t["name"] for t in replies[2]["result"]["tools"]} == READ_TOOLS


def test_a_tool_outside_the_configured_set_is_refused(tmp_path):
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "send_email", "arguments": {"to": ["a@example.com"], "subject": "s", "body": "b"}}}
    replies = run(tmp_path, settings(tmp_path, "organize"), call)
    assert "error" in replies[2] or replies[2]["result"]["isError"] is True
    assert not (tmp_path / "audit.jsonl").exists()


def test_logs_go_to_the_bridge_log_not_stdout(tmp_path):
    run(tmp_path, settings(tmp_path, ""), TOOLS_LIST)
    assert (tmp_path / "logs").is_dir()
    assert oct(os.stat(tmp_path / "logs").st_mode)[-3:] == "700"


def test_last_setting_without_a_trailing_newline_is_read(tmp_path):
    """bridge.env edited by hand often ends without a newline; that line used to be dropped."""
    env = settings(tmp_path, "organize").rstrip("\n").split("\n")
    env.append(env.pop(2))  # TCB_WRITE_TOOLS last, no newline after it
    replies = run(tmp_path, "\n".join(env), TOOLS_LIST)
    assert "move_emails" in {t["name"] for t in replies[2]["result"]["tools"]}


def test_windows_line_endings_in_settings(tmp_path):
    replies = run(tmp_path, settings(tmp_path, "organize").replace("\n", "\r\n"), TOOLS_LIST)
    assert "move_emails" in {t["name"] for t in replies[2]["result"]["tools"]}


def _call(name, arguments=None, id=2):
    return {"jsonrpc": "2.0", "id": id, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}}


def test_status_needs_no_login_and_missing_credentials_give_a_clean_error(tmp_path):
    replies = run(tmp_path, settings(tmp_path, ""), _call("connector_status"), _call("list_folders", id=3))
    status = json.loads(replies[2]["result"]["content"][0]["text"])
    assert status["tuta_session"] == {"logged_in": False, "login_paused_seconds": 0, "last_error": None}
    assert status["read_only"] is True
    error = json.loads(replies[3]["result"]["content"][0]["text"])["error"]
    assert "credentials are unavailable" in error and str(tmp_path) not in error


def test_sigterm_stops_the_bridge_promptly(tmp_path):
    (tmp_path / "bridge.env").write_text(settings(tmp_path, ""))
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "TCB_CONFIG_DIR": str(tmp_path),
           "TCB_LOG_DIR": str(tmp_path / "logs")}
    p = subprocess.Popen([str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, env=env, cwd="/")
    try:
        p.stdin.write(json.dumps(INIT) + "\n")
        p.stdin.flush()
        assert json.loads(p.stdout.readline())["id"] == 1
        p.terminate()  # stdin stays open, as when the client is killed rather than closed
        p.wait(timeout=15)
        log = (tmp_path / "logs" / "bridge.log")
        assert "stopping on a signal" in log.read_text()
        assert oct(os.stat(log).st_mode)[-3:] == "600"
    finally:
        p.kill()
