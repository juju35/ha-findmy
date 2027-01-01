"""Sign-in through an anisette server: the identity of its machine reaches Apple."""

from __future__ import annotations

import base64
import json
import plistlib
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from findmy import AsyncAppleAccount, UnhandledProtocolError

from custom_components.findmy.anisette_server import (
    AnisetteServerError,
    NamedAccount,
    ServerAccount,
    ServerAnisetteProvider,
)
from custom_components.findmy.network import NetworkClient, NetworkError

URL = "http://ani:6969"
USER_ID = "0F1E2D3C"
MAC = "<MacBookPro13,3> <Mac OS X;10.12.6;16G29>"
ANSWER = {
    "X-Apple-I-MD": "otp",
    "X-Apple-I-MD-M": "machine",
    "X-Apple-I-MD-LU": base64.b64encode(USER_ID.encode()).decode(),
    "X-Apple-I-MD-RINFO": "33883392",
    "X-Apple-I-SRL-NO": "C02",
    "X-MMe-Client-Info": f"{MAC} <com.apple.AuthKit/1 (com.apple.akd/1.0)>",
    "X-Mme-Device-Id": "DEVICE-1",
}


def _provider(answer: Any = ANSWER) -> ServerAnisetteProvider:
    provider = ServerAnisetteProvider(URL)
    response = MagicMock()
    response.json = MagicMock(side_effect=lambda: json.loads(answer if isinstance(answer, str) else json.dumps(answer)))
    provider._http = MagicMock(get=AsyncMock(return_value=response), close=AsyncMock())
    return provider


async def test_headers_carry_the_machine_of_the_server() -> None:
    headers = await _provider().get_headers("made-up", "made-up")
    assert headers["X-Apple-I-MD-LU"] == ANSWER["X-Apple-I-MD-LU"]
    assert headers["X-Mme-Device-Id"] == "DEVICE-1"
    assert headers["X-Apple-I-MD-RINFO"] == "33883392"
    assert headers["X-Apple-I-SRL-NO"] == "C02"
    assert headers["X-Mme-Client-Info"] == f"{MAC} <com.apple.AOSKit/282 (com.apple.accountsd/113)>"
    signin = await _provider().get_headers("made-up", "made-up", with_client_info=True)
    assert signin["X-Mme-Client-Info"] == ANSWER["X-MMe-Client-Info"]


async def test_cpd_has_no_client_info() -> None:
    cpd = await _provider().get_cpd("made-up", "made-up")
    assert cpd["X-Mme-Device-Id"] == "DEVICE-1"
    assert "X-Mme-Client-Info" not in cpd


async def test_server_without_identity_keeps_the_library_one() -> None:
    provider = _provider({"X-Apple-I-MD": "otp", "X-Apple-I-MD-M": "machine"})
    headers = await provider.get_headers("user", "device")
    assert headers["X-Mme-Device-Id"] == "DEVICE"
    assert "X-Mme-Client-Info" not in headers
    assert provider.user_id is None
    assert provider.device_id is None
    assert "Mac OS X" in provider.client


@pytest.mark.parametrize("answer", ["<html>500</html>", {"error": "no machine"}])
async def test_answer_without_anisette_data(answer: Any) -> None:
    with pytest.raises(AnisetteServerError):
        await _provider(answer).get_headers("user", "device")


@pytest.mark.parametrize(
    ("status", "method"),
    [
        ({"ec": 0, "hsc": 409}, "trustedDeviceSecondaryAuth"),
        ({"ec": 0, "hsc": 409, "au": "secondaryAuth"}, "secondaryAuth"),
        ({"ec": 0, "hsc": 200}, None),
    ],
)
async def test_sign_in_request(status: dict[str, Any], method: str | None) -> None:
    account = ServerAccount(_provider())
    answer = MagicMock(ok=True)
    answer.plist = MagicMock(return_value={"Response": {"Status": dict(status)}})
    account._http = MagicMock(post=AsyncMock(return_value=answer), close=AsyncMock())
    response = await account._gsa_request({"o": "complete"})
    assert response["Status"].get("au") == method
    sent = account._http.post.await_args.kwargs
    assert sent["headers"]["X-MMe-Client-Info"] == ANSWER["X-MMe-Client-Info"]
    assert sent["headers"]["X-Apple-I-MD-M"] == ANSWER["X-Apple-I-MD-M"]
    body = plistlib.loads(sent["data"])
    assert body["Header"] == {"Version": "1.0.1"}
    assert body["Request"]["o"] == "complete"
    assert body["Request"]["cpd"]["X-Apple-I-MD-M"] == ANSWER["X-Apple-I-MD-M"]
    assert body["Request"]["cpd"]["X-Apple-I-MD-LU"] == ANSWER["X-Apple-I-MD-LU"]
    assert account.to_json()["ids"] == {"uid": USER_ID, "devid": "DEVICE-1"}


CLIENT_NAME = {"X-Apple-Client-App-Name": "akd", "X-Apple-I-Client-Bundle-Id": "com.apple.akd"}


SHARED = {**ANSWER, "X-Apple-I-SRL-NO": "0"}


@pytest.mark.parametrize(
    ("kind", "added"), [(NamedAccount, CLIENT_NAME), (ServerAccount, {**CLIENT_NAME, "X-Apple-I-MD-M": "machine"})]
)
async def test_sign_in_request_is_the_one_of_the_library(kind: type[NamedAccount], added: dict[str, str]) -> None:
    """Only these headers (#27) and the serial number (#34) differ: fails when the library changes its request."""
    account = kind(_provider(SHARED))
    answer = MagicMock(ok=True)
    answer.plist = MagicMock(return_value={"Response": {"Status": {"ec": 0}}})
    account._http = MagicMock(post=AsyncMock(return_value=answer), close=AsyncMock())
    await account._gsa_request({"o": "init"})
    sent = account._http.post.await_args
    await AsyncAppleAccount._gsa_request(account, {"o": "init"})
    library = account._http.post.await_args
    assert sent.args == library.args
    assert sent.kwargs["headers"] == {**library.kwargs["headers"], **added}
    bodies = [plistlib.loads(call.kwargs["data"]) for call in (sent, library)]
    for body in bodies:
        body["Request"]["cpd"].pop("X-Apple-I-Client-Time")
    serials = [body["Request"]["cpd"].pop("X-Apple-I-SRL-NO") for body in bodies]
    assert serials == [account.to_json()["serial"], "0"]
    assert bodies[0] == bodies[1]


def _answering(account: NamedAccount) -> NamedAccount:
    answer = MagicMock(ok=True)
    answer.plist = MagicMock(side_effect=lambda: {"Response": {"Status": {"ec": 0}}})
    account._http = MagicMock(post=AsyncMock(return_value=answer), close=AsyncMock())
    return account


def _sent_serial(account: NamedAccount) -> str:
    return plistlib.loads(account._http.post.await_args.kwargs["data"])["Request"]["cpd"]["X-Apple-I-SRL-NO"]


@pytest.mark.parametrize("shared", ["0", "C02000000000", "C02000010000", None])
async def test_account_has_its_own_serial_number(shared: str | None) -> None:
    """Apple refuses the numbers that many share (#34): each account has one, the same for all its requests."""
    account = _answering(ServerAccount(_provider({**ANSWER, "X-Apple-I-SRL-NO": shared})))
    await account._gsa_request({"o": "init"})
    serial = _sent_serial(account)
    assert re.fullmatch(r"[0-9C-Y]{10}", serial)
    await account._gsa_request({"o": "complete"})
    assert _sent_serial(account) == serial
    assert (await account.get_anisette_headers())["X-Apple-I-SRL-NO"] == serial
    other = _answering(ServerAccount(_provider({**ANSWER, "X-Apple-I-SRL-NO": shared})))
    await other._gsa_request({"o": "init"})
    assert _sent_serial(other) != serial
    # Kept with the session.
    state = json.loads(json.dumps(account.to_json()))
    restored = _answering(ServerAccount(_provider(SHARED), state_info=state))
    await restored._gsa_request({"o": "init"})
    assert _sent_serial(restored) == serial


async def test_serial_number_of_the_server_is_kept() -> None:
    account = _answering(ServerAccount(_provider({**ANSWER, "X-Apple-I-SRL-NO": "C02ABCDEFGHJ"})))
    await account._gsa_request({"o": "init"})
    assert _sent_serial(account) == "C02ABCDEFGHJ"


@pytest.mark.parametrize("before", ["0", "C02000000000"])
async def test_session_saved_without_a_serial_number(before: str) -> None:
    """Its requests do not change until it signs in again, which Apple refuses with the number it had."""
    answer = {**ANSWER, "X-Apple-I-SRL-NO": before}
    state = json.loads(json.dumps(ServerAccount(_provider(answer)).to_json()))
    assert "serial" not in state
    account = _answering(ServerAccount(_provider(answer), state_info=state))
    assert (await account.get_anisette_headers())["X-Apple-I-SRL-NO"] == before
    await account._gsa_request({"o": "init"})
    assert _sent_serial(account) != before
    assert (await account.get_anisette_headers())["X-Apple-I-SRL-NO"] == account.to_json()["serial"]


async def test_sign_in_request_refused() -> None:
    account = ServerAccount(_provider())
    account._http = MagicMock(post=AsyncMock(return_value=MagicMock(ok=False, status_code=503)), close=AsyncMock())
    with pytest.raises(UnhandledProtocolError, match="503"):
        await account._gsa_request({"o": "init"})


async def test_session_is_restored_with_the_identity_it_was_saved_with() -> None:
    state = json.loads(json.dumps(ServerAccount(_provider()).to_json()))
    client = NetworkClient("test")
    try:
        await client.restore(state)
        assert isinstance(client._account, ServerAccount)
        assert (await client.export_session())["anisette"] == state["anisette"]
        # Saved by an earlier version: Apple gave the tokens to the identity of the library.
        state["anisette"] = {"type": "aniRemote", "url": URL}
        await client.restore(state)
        assert type(client._account) is NamedAccount
    finally:
        await client.close()


async def test_login_reports_a_server_without_data() -> None:
    client = NetworkClient("test")
    try:
        with (
            patch("custom_components.findmy.network.ServerAnisetteProvider", return_value=_provider("<html>")),
            pytest.raises(NetworkError, match="anisette server"),
        ):
            await client.login("jane@example.com", "pw", URL)
    finally:
        await client.close()
