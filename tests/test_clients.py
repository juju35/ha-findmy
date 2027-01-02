"""The iCloud and Find My network clients, with the libraries faked at their edge."""

from __future__ import annotations

import plistlib
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
import requests
from findmy import AsyncAppleAccount, InvalidCredentialsError, LoginState, UnauthorizedError, UnhandledProtocolError
from findmy.errors import EmptyResponseError
from findmy.reports.twofactor import AsyncTrustedDeviceSecondFactor
from homeassistant.core import HomeAssistant
from pyicloud import PyiCloudService
from pyicloud.exceptions import (
    PyiCloud2FARequiredException,
    PyiCloudAPIResponseException,
    PyiCloudFailedLoginException,
    PyiCloudTrustedDeviceVerificationException,
)

from custom_components.findmy.const import KIND_ACCESSORY
from custom_components.findmy.icloud import (
    ICloudAuthError,
    ICloudBlocked,
    ICloudClient,
    ICloudError,
    ICloudInvalidCredentials,
    ICloudLocked,
    device_state,
)
from custom_components.findmy.importer import accessory_from_plist
from custom_components.findmy.models import battery_state_from_status
from custom_components.findmy.network import (
    AnisetteRefusedError,
    NetworkAnisetteRefused,
    NetworkAuthError,
    NetworkClient,
    NetworkError,
    NetworkInvalidCredentials,
    NetworkSignInFailed,
    _provisioning_refusal,
)

from .conftest import beacon_plist

IPHONE = {
    "id": "abc==",
    "name": "Jane's iPhone",
    "deviceDisplayName": "iPhone 15 Pro",
    "rawDeviceModel": "iPhone16,1",
    "deviceClass": "iPhone",
    "batteryLevel": 0.756,
    "batteryStatus": "Charging",
    "deviceStatus": "200",
    "lostModeCapable": True,
    "lostModeEnabled": False,
    "features": {"SND": True, "MSG": True, "LOC": True},
    "location": {
        "latitude": 48.1173,
        "longitude": -1.6778,
        "horizontalAccuracy": 14.2,
        "timeStamp": 1763632800000,
        "positionType": "GPS",
    },
}


def test_device_state() -> None:
    state = device_state(IPHONE)
    assert state.device_id == "abc=="
    assert state.model == "iPhone16,1"
    assert state.model_name == "iPhone 15 Pro"
    assert state.battery_level == 76
    assert state.charging is True
    assert state.status == "online"
    assert state.latitude == 48.1173
    assert state.accuracy == 14.2
    assert state.last_seen == datetime.fromtimestamp(1763632800, tz=UTC).isoformat()
    assert state.can_play_sound and state.can_message and state.can_lost_mode


def test_device_state_unknowns() -> None:
    state = device_state(
        {
            "id": "x",
            "deviceDisplayName": "AirPods",
            "batteryLevel": 0,
            "batteryStatus": "Unknown",
            "deviceStatus": "999",
        }
    )
    assert state.name == "AirPods"
    assert state.battery_level is None
    assert state.charging is None
    assert state.status == "unknown"
    assert not state.has_position


def test_device_state_placeholders() -> None:
    """What iCloud sends for a device it cannot reach is not a measure."""
    state = device_state(
        {**IPHONE, "batteryLevel": 0, "batteryStatus": "NotCharging", "location": {"latitude": 0.0, "longitude": 0.0}}
    )
    assert state.battery_level is None
    assert state.charging is False
    assert not state.has_position
    assert state.last_seen is None
    # On the equator, a real position.
    assert device_state({**IPHONE, "location": {"latitude": 0.0, "longitude": 9.45}}).has_position


@pytest.mark.parametrize(("status", "battery"), [(0x00, "full"), (0x40, "medium"), (0x80, "low"), (0xC4, "critical")])
def test_battery_from_status(status: int, battery: str) -> None:
    assert battery_state_from_status(status) == battery


async def test_icloud_client(hass: HomeAssistant, tmp_path: Path) -> None:
    api = MagicMock(requires_2fa=True, requires_2sa=False, is_trusted_session=False, two_factor_delivery_method="sms")
    device = MagicMock(data=IPHONE)
    api.devices.devices = {"abc==": device}
    with patch("custom_components.findmy.icloud.PyiCloudService", return_value=api) as service:
        client = ICloudClient(hass, "jane@example.com", "pw", str(tmp_path), True)
        assert await client.connect() is True
        assert service.call_args.kwargs["authenticate"] is False
        api.authenticate.assert_called_once()
        assert await client.request_code() == "sms"
        api.validate_2fa_code.return_value = True

        def _trusted() -> bool:
            api.requires_2fa = False
            return True

        api.trust_session.side_effect = _trusted
        assert await client.validate_code("123456") is True
        devices = await client.fetch(locate=True)
        api.devices.refresh.assert_called_once_with(locate=True)
        assert devices["abc=="].battery_level == 76

        await client.play_sound("abc==", "Find My")
        device.play_sound.assert_called_once_with(subject="Find My")
        await client.lost_mode("abc==", "+33", "")
        device.lost_device.assert_called_once_with(number="+33")
        await client.close()


def _refusal(status: int, code: str | None = None) -> PyiCloudFailedLoginException:
    """A sign-in Apple answered with this status, as the library wraps it."""
    response = MagicMock(status_code=status, text="")
    response.json.return_value = {"serviceErrors": [{"code": code}]} if code else {}
    err = PyiCloudFailedLoginException("Failed to initiate srp authentication.")
    err.__cause__ = PyiCloudAPIResponseException("refused", status, response)
    return err


def _unreachable() -> PyiCloudFailedLoginException:
    err = PyiCloudFailedLoginException("Failed to initiate srp authentication.")
    err.__cause__ = PyiCloudAPIResponseException("Request failed to iCloud")
    err.__cause__.__cause__ = requests.ConnectTimeout()
    return err


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (_refusal(503), ICloudError),
        (_unreachable(), ICloudError),
        (_refusal(400, "-900007"), ICloudBlocked),
        (_refusal(403, "-20209"), ICloudLocked),
        (_refusal(401, "-20101"), ICloudInvalidCredentials),
    ],
)
async def test_icloud_sign_in_refusals(
    hass: HomeAssistant, tmp_path: Path, error: Exception, expected: type[Exception]
) -> None:
    client = ICloudClient(hass, "jane@example.com", "pw", str(tmp_path), True)
    with (
        patch("custom_components.findmy.icloud.PyiCloudService", side_effect=error),
        pytest.raises(ICloudError) as raised,
    ):
        await client.connect()
    assert raised.type is expected


async def test_icloud_close_with_the_real_library(hass: HomeAssistant, tmp_path: Path) -> None:
    """The refresh thread of the installed library is stopped by close(), and by a new connection."""

    def _threads() -> set[threading.Thread]:
        return {thread for thread in threading.enumerate() if thread.daemon}

    def _answer(self: Any, method: str, url: str, **kwargs: Any) -> MagicMock:
        return MagicMock(json=lambda: {"content": [IPHONE], "serverContext": {}, "userInfo": {}})

    client = ICloudClient(hass, "jane@example.com", "pw", str(tmp_path), False)
    with (
        patch.object(PyiCloudService, "authenticate"),
        patch.object(PyiCloudService, "requires_2fa", False),
        patch.object(PyiCloudService, "requires_2sa", False),
        patch.object(PyiCloudService, "get_webservice_url", return_value="https://example.com"),
        patch("pyicloud.session.PyiCloudSession.request", _answer),
    ):
        await client.connect()
        before = _threads()
        assert "abc==" in await client.fetch(locate=False)
        refreshing = _threads() - before
        await client.connect()
        for thread in refreshing:
            await hass.async_add_executor_job(thread.join, 5)
            assert not thread.is_alive()
        before = _threads()
        await client.fetch(locate=False)
        refreshing = _threads() - before
        await client.close()
    for thread in refreshing:
        await hass.async_add_executor_job(thread.join, 5)
        assert not thread.is_alive()


async def test_icloud_code_requests(hass: HomeAssistant, tmp_path: Path) -> None:
    # The library's own method, that no public one replaces.
    assert callable(PyiCloudService._request_sms_2fa_code)
    client = ICloudClient(hass, "jane@example.com", "pw", str(tmp_path), True)
    for call in (client.request_code(), client.request_code(by_sms=True), client.validate_code("123456")):
        with pytest.raises(ICloudError, match="Not signed in"):
            await call
    api = MagicMock(requires_2fa=True, requires_2sa=False, two_factor_delivery_method="sms")
    with patch("custom_components.findmy.icloud.PyiCloudService", return_value=api):
        await client.connect()
    assert await client.request_code(by_sms=True) == "sms"
    api._request_sms_2fa_code.assert_called_once_with()
    api.request_2fa_code.assert_not_called()
    api.validate_2fa_code.side_effect = PyiCloudTrustedDeviceVerificationException("used")
    assert await client.validate_code("000000") is False


async def test_icloud_client_errors(hass: HomeAssistant, tmp_path: Path) -> None:
    client = ICloudClient(hass, "jane@example.com", "pw", str(tmp_path), True)
    with (
        patch("custom_components.findmy.icloud.PyiCloudService", side_effect=PyiCloudFailedLoginException("bad")),
        pytest.raises(ICloudInvalidCredentials),
    ):
        await client.connect()
    with (
        patch(
            "custom_components.findmy.icloud.PyiCloudService",
            side_effect=PyiCloud2FARequiredException("jane", MagicMock()),
        ),
        pytest.raises(ICloudAuthError),
    ):
        await client.connect()
    with pytest.raises(ICloudAuthError):
        await client.fetch(locate=False)
    api = MagicMock(requires_2fa=False, requires_2sa=False)
    api.devices.refresh.side_effect = requests.ConnectionError("down")
    with patch("custom_components.findmy.icloud.PyiCloudService", return_value=api):
        assert await client.connect() is False
    with pytest.raises(ICloudError):
        await client.fetch(locate=False)


def _fake_report(timestamp: datetime) -> MagicMock:
    return MagicMock(
        is_decrypted=True,
        latitude=48.123456789,
        longitude=-1.6,
        horizontal_accuracy=25,
        timestamp=timestamp,
        status=0x40,
        confidence=2,
    )


async def test_network_client() -> None:
    account = MagicMock()
    account.login = AsyncMock(return_value=LoginState.LOGGED_IN)
    account.login_state = LoginState.LOGGED_IN
    account.close = AsyncMock()
    account.to_json.return_value = {"type": "account"}
    reports: dict = {}

    async def fetch_location(devices):
        return {device: reports.get("value") for device in devices}

    account.fetch_location = fetch_location
    spec = accessory_from_plist(beacon_plist(), name="Keys")
    client = NetworkClient("test")
    try:
        with patch("custom_components.findmy.network.LocalAccount", return_value=account):
            assert await client.login("jane@example.com", "pw", None) is False
        assert await client.fetch(10) == {}  # no accessory
        await client.set_accessories(
            {"sub": (KIND_ACCESSORY, spec.data, {"date": "2026-01-01T00:00:00+00:00", "index": 7}, None)}
        )
        reports["value"] = _fake_report(datetime(2026, 11, 20, tzinfo=UTC))
        result = await client.fetch(10)
        assert result["sub"].latitude == 48.1234568
        assert result["sub"].status == 0x40
        state = await client.accessory_state()
        assert state["sub"]["alignment"]["index"] == 7
        assert await client.export_session() == {"type": "account"}
        reports["value"] = None
        assert await client.fetch(10) == {"sub": None}

        async def unauthorized(devices):
            raise UnauthorizedError("expired")

        account.fetch_location = unauthorized
        with pytest.raises(NetworkAuthError):
            await client.fetch(10)
        account.login_state = LoginState.REQUIRE_2FA
        with pytest.raises(NetworkAuthError):
            await client.fetch(10)
    finally:
        await client.close()
    account.close.assert_awaited()


def _anisette_error() -> Exception:
    """An error raised from a frame of the anisette engine, as a damaged libraries file gives."""
    scope: dict = {}
    exec(compile("def load():\n    raise EOFError('Compressed file ended')\n", "/lib/anisette/_fs.py", "exec"), scope)  # noqa: S102
    try:
        scope["load"]()
    except EOFError as err:
        return err
    raise AssertionError


async def test_network_client_drops_damaged_anisette_libs(tmp_path) -> None:
    """A local anisette failure with saved libraries: the file is removed and the sign-in tried once more."""
    libs = tmp_path / "findmy_anisette.bin"
    libs.write_bytes(b"broken")
    account = MagicMock()
    account.login = AsyncMock(side_effect=[_anisette_error(), LoginState.REQUIRE_2FA])
    account.close = AsyncMock()
    client = NetworkClient("test", libs)
    try:
        with patch("custom_components.findmy.network.LocalAccount", return_value=account):
            assert await client.login("jane@example.com", "pw", None) is True
    finally:
        await client.close()
    assert not libs.exists()
    assert account.login.await_count == 2


async def test_network_client_anisette_error_without_libs_is_reported(tmp_path) -> None:
    """No saved libraries (or a remote anisette server): no second try, the reason is shown."""
    account = MagicMock()
    account.login = AsyncMock(side_effect=_anisette_error())
    account.close = AsyncMock()
    client = NetworkClient("test", tmp_path / "missing.bin")
    try:
        with (
            patch("custom_components.findmy.network.LocalAccount", return_value=account),
            pytest.raises(NetworkSignInFailed, match="EOFError"),
        ):
            await client.login("jane@example.com", "pw", None)
    finally:
        await client.close()
    assert account.login.await_count == 1


async def test_network_client_anisette_refused_is_reported(tmp_path) -> None:
    """Apple refuses to register the device: its status is shown, the saved libraries are kept, no second try."""
    libs = tmp_path / "findmy_anisette.bin"
    libs.write_bytes(b"libs")
    account = MagicMock()
    account.login = AsyncMock(side_effect=AnisetteRefusedError("Device not allowed (-45061)"))
    account.close = AsyncMock()
    client = NetworkClient("test", libs)
    try:
        with (
            patch("custom_components.findmy.network.LocalAccount", return_value=account),
            pytest.raises(NetworkAnisetteRefused, match="Device not allowed"),
        ):
            await client.login("jane@example.com", "pw", None)
    finally:
        await client.close()
    assert libs.exists()
    assert account.login.await_count == 1


def _plist(response: dict) -> bytes:
    return plistlib.dumps({"Header": {}, "Response": response})


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (_plist({"ptm": "AA==", "tk": "AA=="}), None),
        (_plist({"Status": {"ec": -45061, "em": "Device not allowed"}}), "Device not allowed (-45061)"),
        (_plist({"Status": {"ec": -45061}}), "error -45061"),
        (plistlib.dumps({"Header": {"Status": {"em": "Busy"}}, "Response": {}}), "Busy"),
        (_plist({}), "no provisioning data in Apple's answer"),
        (b"", "empty answer from Apple"),
        (b"<html>503</html>", "unreadable answer from Apple: <html>503</html>"),
    ],
)
def test_provisioning_refusal(body: bytes, reason: str | None) -> None:
    assert _provisioning_refusal(body) == reason


def test_provisioning_guard_raises_on_refusal() -> None:
    """The anisette engine's request is wrapped: a refused registration raises with Apple's status."""
    from anisette._session import ProvisioningSession  # noqa: PLC0415

    post = ProvisioningSession._post
    assert getattr(post, "_findmy_guard", False)
    refused = _plist({"Status": {"ec": -45061, "em": "Device not allowed"}})
    session = MagicMock()
    session._request.return_value = refused
    with pytest.raises(AnisetteRefusedError, match="-45061"):
        post(session, "https://gsa", "", {}, "midFinishProvisioning.xml")
    assert post(session, "https://gsa", "", {"X-Time": "now"}, "midStartProvisioning.xml") == refused
    # The device is registered with a serial number, the same in each request (#34).
    sent = [call.args[2] for call in session._request.call_args_list]
    assert sent[1]["X-Time"] == "now"
    assert sent[0]["X-Apple-I-SRL-NO"] == sent[1]["X-Apple-I-SRL-NO"]
    assert len(sent[0]["X-Apple-I-SRL-NO"]) == 10


async def test_network_client_invalid_credentials() -> None:
    account = MagicMock()
    account.login = AsyncMock(side_effect=InvalidCredentialsError("bad"))
    account.close = AsyncMock()
    client = NetworkClient("test")
    try:
        with (
            patch("custom_components.findmy.network.ServerAccount", return_value=account),
            pytest.raises(NetworkInvalidCredentials),
        ):
            await client.login("jane@example.com", "pw", "http://ani:6969")
    finally:
        await client.close()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (TypeError('can only concatenate str (not "NoneType") to str'), "TypeError: can only concatenate"),
        (KeyError("Status"), "KeyError: 'Status'"),
        (RuntimeError(), "RuntimeError"),
    ],
)
async def test_network_client_unexpected_sign_in_errors(error: Exception, reason: str) -> None:
    """Any other failure of the sign-in (anisette engine, Apple's answer) ends it with its reason, never unhandled."""
    account = MagicMock()
    account.login = AsyncMock(side_effect=error)
    account.close = AsyncMock()
    client = NetworkClient("test")
    try:
        with (
            patch("custom_components.findmy.network.ServerAccount", return_value=account),
            pytest.raises(NetworkSignInFailed, match=reason.split(":")[0]) as caught,
        ):
            await client.login("jane@example.com", "pw", "http://ani:6969")
        assert str(caught.value).startswith(reason)
    finally:
        await client.close()


@pytest.mark.parametrize(
    "error",
    [
        aiohttp.ServerDisconnectedError(),
        aiohttp.InvalidURL("ani"),
        EmptyResponseError("empty"),
        aiohttp.ClientResponseError(MagicMock(), (), status=503),
    ],
)
async def test_network_client_transport_errors(error: Exception) -> None:
    """Failures that are not about the account become NetworkError, at sign-in and at fetch."""
    account = MagicMock()
    account.login = AsyncMock(side_effect=error)
    account.close = AsyncMock()
    client = NetworkClient("test")
    try:
        with patch("custom_components.findmy.network.ServerAccount", return_value=account):
            with pytest.raises(NetworkError) as raised:
                await client.login("jane@example.com", "pw", "http://ani:6969")
            assert not isinstance(raised.value, NetworkAuthError)
            account.login = AsyncMock(return_value=LoginState.LOGGED_IN)
            account.login_state = LoginState.LOGGED_IN
            await client.login("jane@example.com", "pw", "http://ani:6969")
        await client.set_accessories({"sub": (KIND_ACCESSORY, accessory_from_plist(beacon_plist()).data, None, None)})

        async def failing(devices):
            raise error

        account.fetch_location = failing
        with pytest.raises(NetworkError) as raised:
            await client.fetch(10)
        assert not isinstance(raised.value, NetworkAuthError)
    finally:
        await client.close()


def _http(status_code: int, response: dict | None = None) -> MagicMock:
    answer = MagicMock(ok=status_code == 200, status_code=status_code, text=MagicMock(return_value=""))
    answer.plist = MagicMock(return_value={"Response": response})
    return answer


@pytest.mark.parametrize(
    ("code_status", "sign_in", "error", "reason"),
    [
        (401, _http(200), None, None),
        (503, _http(200), NetworkSignInFailed, "503"),
        (200, _http(503), NetworkSignInFailed, "503"),
        (200, _http(200, {"Status": {"ec": -20209, "em": "Locked"}}), NetworkInvalidCredentials, "Locked"),
    ],
)
async def test_network_client_code(
    code_status: int, sign_in: MagicMock, error: type[Exception] | None, reason: str | None
) -> None:
    """Only a code that Apple refuses is a wrong code, not a failure of the sign-in that follows it."""
    anisette = MagicMock(client="mac", close=AsyncMock())
    anisette.get_headers = AsyncMock(return_value={})
    anisette.get_cpd = AsyncMock(return_value={})
    account = AsyncAppleAccount(anisette=anisette)
    account._username, account._password = "jane@example.com", "pw"
    account._set_login_state(LoginState.REQUIRE_2FA, {"adsid": "a", "idms_token": "t"})
    account._http = MagicMock(
        request=AsyncMock(return_value=_http(code_status)), post=AsyncMock(return_value=sign_in), close=AsyncMock()
    )
    client = NetworkClient("test")
    client._account = account
    client._method = AsyncTrustedDeviceSecondFactor(account)
    try:
        if error is None:
            assert await client.submit_code("123456") is False
        else:
            with pytest.raises(error, match=reason):
                await client.submit_code("123456")
    finally:
        await client.close()


async def test_network_client_code_not_enough() -> None:
    """Apple can accept the request and still ask for a code: the one given was wrong."""
    client = NetworkClient("test")
    client._method = MagicMock(
        submit=AsyncMock(
            side_effect=UnhandledProtocolError("Unexpected state after submitting 2FA: LoginState.REQUIRE_2FA")
        )
    )
    try:
        assert await client.submit_code("123456") is False
    finally:
        await client.close()


async def test_network_client_fetch_with_refused_password() -> None:
    account = MagicMock(login_state=LoginState.LOGGED_IN, close=AsyncMock())
    account.fetch_location = AsyncMock(side_effect=InvalidCredentialsError("Password authentication failed: no"))
    client = NetworkClient("test")
    client._account = account
    client._accessories = {"id": MagicMock()}
    try:
        with pytest.raises(NetworkAuthError, match="Password authentication failed"):
            await client.fetch(10)
    finally:
        await client.close()


async def test_network_client_half_signed_in() -> None:
    account = MagicMock()
    account.login = AsyncMock(return_value=LoginState.AUTHENTICATED)
    account.close = AsyncMock()
    client = NetworkClient("test")
    try:
        with (
            patch("custom_components.findmy.network.LocalAccount", return_value=account),
            pytest.raises(NetworkError, match="Unexpected sign-in state"),
        ):
            await client.login("jane@example.com", "pw", None)
    finally:
        await client.close()


async def test_icloud_actions_need_a_session(hass: HomeAssistant, tmp_path: Path) -> None:
    client = ICloudClient(hass, "jane@example.com", "pw", str(tmp_path), True)
    with pytest.raises(ICloudError, match="Not signed in"):
        await client.play_sound("abc==", "Find My")
    api = MagicMock(requires_2fa=False, requires_2sa=False)
    api.devices.devices = {}
    with patch("custom_components.findmy.icloud.PyiCloudService", return_value=api):
        await client.connect()
    with pytest.raises(ICloudError, match="no longer listed"):
        await client.lost_mode("gone", "+33", "")
