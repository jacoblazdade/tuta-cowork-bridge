# SPDX-License-Identifier: AGPL-3.0-or-later
import os

import aiohttp
import pytest

from tuta.api import TutaAPIError
from tuta_cowork_bridge.credentials import TutaCredentials
from tuta_cowork_bridge.mail import MailReader
from tuta_cowork_bridge.session import LoginUnavailable, TutaSession

from fakes import EMAIL, PASSWORD, FakeTutaClient


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


async def test_lazy_login_and_reuse(tuta, fake, reader):
    assert fake.logins == 0
    await reader.list_folders()
    await reader.list_emails(limit=1)
    assert fake.logins == 1


async def test_failed_login_backs_off_without_retrying():
    fake, clock = FakeTutaClient(password="other"), Clock()
    s = TutaSession(lambda: TutaCredentials(EMAIL, PASSWORD, None), lambda: fake, clock=clock)
    with pytest.raises(TutaAPIError):
        await MailReader(s).list_folders()
    assert fake.logins == 1 and fake.closed
    for _ in range(5):  # no further login attempts while paused
        with pytest.raises(LoginUnavailable) as e:
            await MailReader(s).list_folders()
    assert fake.logins == 1 and e.value.reason == "rejected credentials" and e.value.retry_in >= 299
    clock.t += 301
    with pytest.raises(TutaAPIError):
        await MailReader(s).list_folders()
    assert fake.logins == 2
    clock.t += 301  # second failure doubles the pause to 600 s
    with pytest.raises(LoginUnavailable):
        await MailReader(s).list_folders()
    assert s.status()["last_error"] == "rejected credentials"


async def test_expired_session_relogs_and_retries_once(tuta, fake, reader):
    await reader.list_folders()
    fake.fail_next = [TutaAPIError(440, "expired")]
    page = await reader.list_emails(limit=2)
    assert len(page["emails"]) == 2 and fake.logins == 2


async def test_network_error_retried_once(tuta, fake, reader):
    await reader.list_folders()
    fake.fail_next = [aiohttp.ClientConnectionError("boom")]
    assert len((await reader.list_emails(limit=1))["emails"]) == 1
    fake.fail_next = [aiohttp.ClientConnectionError("a"), aiohttp.ClientConnectionError("b")]
    with pytest.raises(aiohttp.ClientConnectionError):
        await reader.list_emails(limit=1)


async def test_totp_secret_only_in_env_during_login():
    fake = FakeTutaClient()
    s = TutaSession(lambda: TutaCredentials(EMAIL, PASSWORD, "JBSWY3DPEHPK3PXP"), lambda: fake)
    await MailReader(s).list_folders()
    assert fake.totp_seen == "JBSWY3DPEHPK3PXP"
    assert "TUTA_TOTP_SECRET" not in os.environ


async def test_close_logs_out(tuta, fake, reader):
    await reader.list_folders()
    await tuta.close()
    assert fake.logouts == 1 and fake.closed and tuta.status()["logged_in"] is False


def test_credentials_repr_hides_values():
    c = TutaCredentials(EMAIL, PASSWORD, "SEED")
    assert PASSWORD not in repr(c) and "SEED" not in repr(c) and EMAIL not in repr(c)


# -- reauthentication after the owner changes the Tuta password ---------------------


class MutableStore:
    def __init__(self, password):
        self.password, self.loads = password, 0

    def __call__(self):
        self.loads += 1
        return TutaCredentials(EMAIL, self.password, None)


async def test_new_stored_password_ends_the_pause_without_a_restart():
    fake, clock, store = FakeTutaClient(password="new password"), Clock(), MutableStore("old password")
    s = TutaSession(store, lambda: fake, clock=clock)
    reader = MailReader(s)
    with pytest.raises(TutaAPIError):
        await reader.list_folders()
    with pytest.raises(LoginUnavailable):  # same stored password: no second attempt against the account
        await reader.list_folders()
    assert fake.logins == 1
    store.password = "new password"  # scripts/setup.sh --credentials
    assert (await reader.list_folders())["folders"]
    assert fake.logins == 2 and s.status() == {"logged_in": True, "login_paused_seconds": 0, "last_error": None}


async def test_password_changed_while_logged_in():
    """Tuta closes other sessions on a password change: the next call gets 401, the re-login with the
    stale password is rejected once, and it recovers as soon as the stored password is replaced."""
    fake, clock, store = FakeTutaClient(), Clock(), MutableStore(PASSWORD)
    s = TutaSession(store, lambda: fake, clock=clock)
    reader = MailReader(s)
    await reader.list_folders()
    fake.password = "new password"
    fake.fail_next = [TutaAPIError(401, "session closed")]
    with pytest.raises(TutaAPIError):
        await reader.list_emails(limit=1)
    assert fake.logins == 2 and s.status()["last_error"] == "rejected credentials"
    with pytest.raises(LoginUnavailable):
        await reader.list_emails(limit=1)
    assert fake.logins == 2
    store.password = "new password"
    assert len((await reader.list_emails(limit=1))["emails"]) == 1
    assert fake.logins == 3


async def test_pause_after_a_network_failure_is_not_lifted_by_credentials():
    class Offline(FakeTutaClient):
        async def login(self, email, password):
            self.logins += 1
            raise aiohttp.ClientConnectionError("down")

    fake, clock, store = Offline(), Clock(), MutableStore(PASSWORD)
    s = TutaSession(store, lambda: fake, clock=clock)
    with pytest.raises(aiohttp.ClientConnectionError):
        await MailReader(s).list_folders()
    store.password, loads = "something else", store.loads
    with pytest.raises(LoginUnavailable) as e:
        await MailReader(s).list_folders()
    assert e.value.reason == "network error" and fake.logins == 1 and store.loads == loads


async def test_tool_error_for_a_rejected_login_says_what_to_do(caplog):
    from tuta_cowork_bridge.tools import ToolRunner

    secret = "old password"
    fake = FakeTutaClient(password="new password")
    s = TutaSession(MutableStore(secret), lambda: fake, clock=Clock())
    runner = ToolRunner(5, 1)
    first = await runner("list_folders", MailReader(s).list_folders())
    paused = await runner("list_folders", MailReader(s).list_folders())
    for reply in (first, paused):
        assert "rejected credentials" in reply["error"] and "setup.sh --credentials" in reply["error"]
        assert secret not in reply["error"] and EMAIL not in reply["error"]
    assert "Traceback" not in caplog.text and secret not in caplog.text
