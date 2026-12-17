# SPDX-License-Identifier: AGPL-3.0-or-later
"""stdio transport: shutdown, the keychain helper and the log file."""

import asyncio
import logging
import os
import signal
import stat
import subprocess

from tuta_cowork_bridge import credentials, logs, main
from tuta_cowork_bridge.config import Settings
from tuta_cowork_bridge.mail import MailReader


exits: list[int] = []


async def _run_stdio_with(monkeypatch, tuta, serve):
    exits.clear()

    async def verified(*_):
        return None

    monkeypatch.setattr(main, "verify_allowlist", verified)
    done = asyncio.Event()  # the real _exit_now ends the process; here it ends the fake transport

    def exit_now():
        exits.append(1)
        done.set()

    class Mcp:
        async def run_stdio_async(self):
            await asyncio.wait([asyncio.ensure_future(serve()), asyncio.ensure_future(done.wait())],
                               return_when=asyncio.FIRST_COMPLETED)

    monkeypatch.setattr(main, "build", lambda settings: (Mcp(), tuta, None))
    monkeypatch.setattr(main, "_exit_now", exit_now)
    await asyncio.wait_for(main._stdio(Settings()), 10)


async def test_sigterm_logs_out_of_tuta(monkeypatch, tuta, fake):
    async def serve():
        await MailReader(tuta).list_folders()  # a client call logged in
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.Event().wait()

    await _run_stdio_with(monkeypatch, tuta, serve)
    assert fake.logins == 1 and fake.logouts == 1 and fake.closed and exits == [1]
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL  # handler removed again


async def test_closed_stdin_logs_out_of_tuta(monkeypatch, tuta, fake):
    async def serve():
        await MailReader(tuta).list_folders()  # then stdin reaches EOF and the transport returns

    await _run_stdio_with(monkeypatch, tuta, serve)
    assert fake.logouts == 1 and fake.closed and exits == []


def test_keychain_helper_does_not_inherit_stdin(monkeypatch):
    """Under stdio the bridge's stdin is the JSON-RPC channel; a child must not be able to read it."""
    seen = {}

    def run(cmd, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="value\n", stderr="")

    monkeypatch.setattr(credentials.subprocess, "run", run)
    assert credentials._Keychain("svc").get("TUTA_EMAIL") == "value"
    assert seen["stdin"] is subprocess.DEVNULL


def test_log_file_is_owner_only(tmp_path):
    path = tmp_path / "bridge.log"
    path.write_text("")
    path.chmod(0o644)  # as left behind by an older version
    root = logging.getLogger()
    saved, level = root.handlers[:], root.level
    try:
        logs.setup_logging("INFO", str(path))
        logging.getLogger("tuta_cowork_bridge.test").info("hello")
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    finally:
        for h in root.handlers:
            h.close()
        root.handlers[:] = saved
        root.setLevel(level)
