"""Sign-in under the identity of the machine the anisette data come from: an anisette server, or the one emulated here.

Apple ties the anisette data to the machine it was generated for: its user and device identifiers, its routing info
and its model and system. The library takes only the one-time password and the machine id from a server and makes up
the rest, which Apple can tell apart. Here, everything the server says about its machine is sent as it is. Without a
server, the library registers a machine under one identity and signs in under another: here, both are the same.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import plistlib
import secrets
import uuid
from pathlib import Path
from typing import Any

from anisette import Anisette, AnisetteDeviceConfig

from findmy import (
    AsyncAppleAccount,
    InvalidCredentialsError,
    LocalAnisetteProvider,
    RemoteAnisetteProvider,
    UnhandledProtocolError,
)

# In the saved session: signed in under the identity of the server. Sessions saved before keep the one they had, as
# Apple gave them their tokens for it.
SERVER_IDENTITY = "server_identity"

SERIAL_HEADER = "X-Apple-I-SRL-NO"
# Where the registration of an emulated machine keeps the serial number it sends.
REGISTRATION_SERIAL = "_findmy_serial"

_CLIENT_INFO = "x-mme-client-info"
_USER_ID = "x-apple-i-md-lu"
_DEVICE_ID = "x-mme-device-id"
_SERIAL = "x-apple-i-srl-no"
# What describes the machine, under the names the library sends.
_IDENTITY = {
    _USER_ID: "X-Apple-I-MD-LU",
    _DEVICE_ID: "X-Mme-Device-Id",
    "x-apple-i-md-rinfo": "X-Apple-I-MD-RINFO",
    _SERIAL: SERIAL_HEADER,
}
# The program that signs in to iCloud on a Mac, for the requests that do not go to the sign-in service itself.
_ICLOUD_CLIENT = "<com.apple.AOSKit/282 (com.apple.accountsd/113)>"
_TWO_FACTOR_STATUS = 409
# "Possible environment mismatch": Apple refuses the machine, before it looks at the account.
_MACHINE_REFUSED = -29004
# The program that signs in, named to the sign-in service: without it, Apple has been reported to refuse a right
# password since December 25, 2026.
_SIGN_IN_CLIENT = {
    "X-Apple-Client-App-Name": "akd",
    "X-Apple-I-Client-Bundle-Id": "com.apple.akd",
}
# The serial number of the library, kept by the sessions signed in with it.
_NO_SERIAL = "0"
# Serial numbers that are nobody's, sent by many programs and servers. Since January 1, 2027, Apple has been reported to
# refuse a right password with a number that too many share.
_SHARED_SERIALS = frozenset({_NO_SERIAL, "C02000000000", "C02000010000"})
# The characters and the length of the serial numbers of Macs since 2021.
_SERIAL_CHARACTERS = "0123456789CDFGHJKLMNPQRTVWXY"
_SERIAL_LENGTH = 10


def new_serial() -> str:
    """A made-up serial number, in the form of the ones of Macs."""
    return "".join(secrets.choice(_SERIAL_CHARACTERS) for _ in range(_SERIAL_LENGTH))


class MachineRefusedError(InvalidCredentialsError):
    """Apple refuses to sign in from this machine, whatever the account."""


class AnisetteServerError(RuntimeError):
    """The anisette server answered without anisette data (an error page, a machine Apple refused)."""


class ServerAnisetteProvider(RemoteAnisetteProvider):
    """Anisette data of a server, with the whole identity of its machine."""

    def to_json(self, dst: Any = None, /) -> Any:
        """The provider to save, marked so that it is restored as this one."""
        return {**super().to_json(dst), SERVER_IDENTITY: True}

    def _server(self) -> dict[str, str]:
        """The answer of the server, by lower case header name: servers do not agree on the case."""
        return {name.lower(): str(value) for name, value in (self._anisette_data or {}).items() if value is not None}

    @property
    def user_id(self) -> str | None:
        """The user identifier of the machine, as text."""
        try:
            return base64.b64decode(self._server().get(_USER_ID, ""), validate=True).decode("ascii") or None
        except (binascii.Error, UnicodeDecodeError):
            return None

    @property
    def device_id(self) -> str | None:
        """The device identifier of the machine."""
        return self._server().get(_DEVICE_ID) or None

    @property
    def client(self) -> str:
        """The model, system and program of the machine."""
        return self._server().get(_CLIENT_INFO) or super().client

    async def get_headers(
        self, user_id: str, device_id: str, serial: str = "0", with_client_info: bool = False
    ) -> dict[str, str]:
        """The anisette headers of a request to Apple."""
        try:
            headers = await super().get_headers(user_id, device_id, serial, with_client_info)
        except ValueError as err:
            raise AnisetteServerError("the anisette server did not answer with anisette data") from err
        if not self.otp or not self.machine:
            self._anisette_data = None  # asked again next time instead of kept
            raise AnisetteServerError("no anisette data in the answer of the anisette server")
        server = self._server()
        if serial != _NO_SERIAL and server.get(_SERIAL) in _SHARED_SERIALS:
            del server[_SERIAL]  # the one of the account stays
        headers.update({name: server[key] for key, name in _IDENTITY.items() if server.get(key)})
        if not with_client_info and _CLIENT_INFO in server:
            machine = self.client.rsplit(" <", 1)[0]
            headers["X-Mme-Client-Info"] = f"{machine} {_ICLOUD_CLIENT}"
        return headers

    async def get_cpd(self, user_id: str, device_id: str, serial: str = "0") -> dict[str, Any]:
        """The anisette data in the body of a sign-in request: the client info is in its headers only."""
        cpd: dict[str, Any] = dict(await super().get_cpd(user_id, device_id, serial))
        cpd.pop("X-Mme-Client-Info", None)
        return cpd


class NamedAccount(AsyncAppleAccount):
    """An Apple Account whose requests say what the library leaves out: the program that signs in, a serial number."""

    def __init__(self, anisette: Any, *, state_info: Any = None) -> None:
        """Restore the serial number of a saved session: none when it was signed in without one."""
        super().__init__(anisette, state_info=state_info)
        self._serial: str | None = (state_info or {}).get("serial")

    def to_json(self, path: Any = None, /) -> Any:
        """The session to save, with its serial number."""
        state = dict(super().to_json(path))
        if self._serial:
            state["serial"] = self._serial
        return state

    async def get_anisette_headers(self, with_client_info: bool = False, serial: str = _NO_SERIAL) -> dict[str, str]:
        """The anisette headers of the requests that do not go to the sign-in service itself."""
        headers: dict[str, str] = await super().get_anisette_headers(with_client_info, self._serial or serial)
        return headers

    def _sign_in_serial(self) -> str:
        """The serial number to sign in with, kept from then on: a session saved without one gets it here."""
        if self._serial is None:
            self._serial = new_serial()
        return self._serial

    async def _gsa_request(self, parameters: dict[str, Any]) -> dict[str, Any]:
        """A request to the sign-in service."""
        cpd = await self._anisette.get_cpd(self._uid, self._devid, self._sign_in_serial())
        return await self._send_gsa(parameters, cpd, {})

    async def _send_gsa(
        self, parameters: dict[str, Any], cpd: dict[str, Any], headers: dict[str, str]
    ) -> dict[str, Any]:
        answer = await self._http.post(
            self._ENDPOINT_GSA,
            headers={
                "Content-Type": "text/x-xml-plist",
                "Accept": "*/*",
                "User-Agent": "akd/1.0 CFNetwork/978.0.7 Darwin/18.7.0",
                "X-MMe-Client-Info": self._anisette.client,
                **_SIGN_IN_CLIENT,
                **headers,
            },
            data=plistlib.dumps({"Header": {"Version": "1.0.1"}, "Request": {"cpd": cpd, **parameters}}),
        )
        if not answer.ok:
            raise UnhandledProtocolError(f"Error response for GSA request: {answer.status_code}")
        response: dict[str, Any] = answer.plist()["Response"]
        status = response.get("Status")
        if isinstance(status, dict) and status.get("ec") == _MACHINE_REFUSED:
            raise MachineRefusedError(f"{status.get('em') or 'environment mismatch'} ({_MACHINE_REFUSED})")
        return response


class EmulatedMachine(LocalAnisetteProvider):
    """Anisette data of a new machine emulated here, registered under an identity known from the start.

    Once saved, the machine keeps this identity in its own data: the provider of the library restores it.
    """

    def __init__(self, libs_path: Path | None) -> None:
        super().__init__(libs_path=libs_path)
        self._libs = libs_path
        self.user_id = secrets.token_hex(32).upper()
        self.device_id = str(uuid.uuid4()).upper()
        self.serial = new_serial()

    async def _get_ani(self) -> Anisette:
        """The anisette engine, its machine registered."""
        if self._ani is None:
            self._ani = await asyncio.get_running_loop().run_in_executor(None, self._register)
        return self._ani

    def _register(self) -> Anisette:
        """Load the engine and register the machine (blocking: downloads, emulation, requests to Apple)."""
        files = [self._libs] if self._libs is not None and self._libs.exists() else []
        config = AnisetteDeviceConfig(
            server_friendly_description=self.client,
            unique_device_id=self.device_id,
            adi_id=secrets.token_hex(8),
            local_user_uuid=self.user_id,
        )
        ani = Anisette.load(*files, default_device_config=config)
        if self._libs is not None:
            ani.save_libs(self._libs)
        with contextlib.suppress(AttributeError):  # the engine may change: another made-up number is sent then
            ani._ani_provider.provisioning_session.__dict__[REGISTRATION_SERIAL] = self.serial
        ani.provision()
        return ani


class LocalAccount(NamedAccount):
    """An Apple Account to sign in from a new machine emulated here."""

    def __init__(self, libs_path: Path | None) -> None:
        machine = EmulatedMachine(libs_path)
        super().__init__(machine)
        self._uid = machine.user_id
        self._devid = machine.device_id
        self._serial = machine.serial


class ServerAccount(NamedAccount):
    """An Apple Account signed in from the machine of an anisette server."""

    _anisette: ServerAnisetteProvider

    async def _gsa_request(self, parameters: dict[str, Any]) -> dict[str, Any]:
        """A request to the sign-in service, with the identifiers of the machine used by the rest of the sign-in.

        The library gives the machine id in the body only: HTTP 503 answers from Apple have been reported to stop
        once it is in the headers too.
        """
        await self._anisette.get_headers(self._uid, self._devid)
        self._uid = self._anisette.user_id or self._uid
        self._devid = self._anisette.device_id or self._devid
        cpd = await self._anisette.get_cpd(self._uid, self._devid, self._sign_in_serial())
        response = await self._send_gsa(parameters, cpd, {"X-Apple-I-MD-M": cpd["X-Apple-I-MD-M"]})
        status = response.get("Status")
        # Apple can ask for a verification code with this status alone, without naming the method.
        if isinstance(status, dict) and status.get("hsc") == _TWO_FACTOR_STATUS and not status.get("au"):
            status["au"] = "trustedDeviceSecondaryAuth"
        return response
