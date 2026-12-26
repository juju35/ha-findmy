"""Sign-in through an anisette server, under the identity of the machine that server emulates.

Apple ties the anisette data to the machine it was generated for: its user and device identifiers, its routing info
and its model and system. The library takes only the one-time password and the machine id from the server and makes up
the rest, which Apple can tell apart. Here, everything the server says about its machine is sent as it is.
"""

from __future__ import annotations

import base64
import binascii
import plistlib
from typing import Any

from findmy import AsyncAppleAccount, RemoteAnisetteProvider, UnhandledProtocolError

# In the saved session: signed in under the identity of the server. Sessions saved before keep the one they had, as
# Apple gave them their tokens for it.
SERVER_IDENTITY = "server_identity"

_CLIENT_INFO = "x-mme-client-info"
_USER_ID = "x-apple-i-md-lu"
_DEVICE_ID = "x-mme-device-id"
# What describes the machine, under the names the library sends.
_IDENTITY = {
    _USER_ID: "X-Apple-I-MD-LU",
    _DEVICE_ID: "X-Mme-Device-Id",
    "x-apple-i-md-rinfo": "X-Apple-I-MD-RINFO",
    "x-apple-i-srl-no": "X-Apple-I-SRL-NO",
}
# The program that signs in to iCloud on a Mac, for the requests that do not go to the sign-in service itself.
_ICLOUD_CLIENT = "<com.apple.AOSKit/282 (com.apple.accountsd/113)>"
_TWO_FACTOR_STATUS = 409
# The program that signs in, named to the sign-in service: without it, Apple has been reported to refuse a right
# password since December 25, 2026.
_SIGN_IN_CLIENT = {
    "X-Apple-Client-App-Name": "akd",
    "X-Apple-I-Client-Bundle-Id": "com.apple.akd",
}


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
    """An Apple Account whose sign-in requests name the program that signs in, which the library leaves out."""

    async def _gsa_request(self, parameters: dict[str, Any]) -> dict[str, Any]:
        """A request to the sign-in service."""
        return await self._send_gsa(parameters, await self._anisette.get_cpd(self._uid, self._devid), {})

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
        return response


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
        cpd = await self._anisette.get_cpd(self._uid, self._devid)
        response = await self._send_gsa(parameters, cpd, {"X-Apple-I-MD-M": cpd["X-Apple-I-MD-M"]})
        status = response.get("Status")
        # Apple can ask for a verification code with this status alone, without naming the method.
        if isinstance(status, dict) and status.get("hsc") == _TWO_FACTOR_STATUS and not status.get("au"):
            status["au"] = "trustedDeviceSecondaryAuth"
        return response
