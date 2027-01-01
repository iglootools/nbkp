"""
Reading the JSON API of a forge, for the engines without a client library.

requests comes with an optional extra, so import this module only once
:func:`~nbkp.syncengine.forge.mirroring.has_client` says it is there.
"""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from typing import override

import requests
from pydantic import SecretStr, TypeAdapter, ValidationError
from requests.adapters import HTTPAdapter
from requests.auth import AuthBase
from urllib3.util import Retry

from nbkp.syncengine.forge.engine import ForgeApiError
from nbkp.syncengine.masking import SecretMask
from nbkp.syncengine.service import ServiceState

LISTING_RETRIES = 3
"""How often a listing tries again. A check does not: being offline is found quickly."""

_TIMEOUT_SECONDS = 15
# A server may ask to wait for hours, and a run cannot hang.
_MAX_RETRY_AFTER_SECONDS = 90
_PASSING_STATUSES = (429, 502, 503, 504)

_NOT_FOUND = 404
_CLIENT_ERROR = 400
_SERVER_ERROR = 500


class _TokenAuth(AuthBase):
    """
    Signs in with a token, or as nobody.

    Given even without a token: requests would otherwise use a password it finds in
    ``~/.netrc``, also in the place of a token set as a header.
    """

    def __init__(self, token: SecretStr | None) -> None:
        self._token = token

    @override
    def __call__(self, r: requests.PreparedRequest) -> requests.PreparedRequest:
        if self._token is not None:
            r.headers["Authorization"] = f"Bearer {self._token.get_secret_value()}"
        return r


class RestApi:
    """The API of one server. Every method raises :class:`ForgeApiError`."""

    def __init__(
        self,
        session: requests.Session,
        url: str,
        token: SecretStr | None,
    ) -> None:
        """Read below *url*, signed in with *token* if there is one."""
        self._session = session
        self._url = url
        self._token = token

    def get[T](self, path: str, answer: TypeAdapter[T], **params: str) -> T:
        """Return what *path* holds."""
        return self._parse(self._accepted(self._send(path, params)), answer)

    def find[T](self, path: str, answer: TypeAdapter[T], **params: str) -> T | None:
        """Return what *path* holds, ``None`` when there is no such thing."""
        response = self._send(path, params)
        return (
            None
            if response.status_code == _NOT_FOUND
            else self._parse(self._accepted(response), answer)
        )

    def list_all[T](
        self,
        path: str,
        page: TypeAdapter[list[T]],
        **params: str,
    ) -> Iterator[T]:
        """Yield the items of every page of *path*."""
        number = 1
        while True:
            response = self._accepted(self._send(path, {**params, "page": str(number)}))
            yield from self._parse(response, page)
            # Only whether there is one: a server set up with the wrong address puts
            # that in the link.
            if "next" not in response.links:
                return
            number += 1

    def _send(self, path: str, params: dict[str, str]) -> requests.Response:
        try:
            return self._session.get(
                f"{self._url}/{path}",
                params=params,
                auth=_TokenAuth(self._token),
                timeout=_TIMEOUT_SECONDS,
            )
        except requests.exceptions.SSLError as e:
            # Somebody answers, but not as the forge.
            raise ForgeApiError(ServiceState.REFUSED, str(e)) from e
        except requests.exceptions.RequestException as e:
            raise ForgeApiError(ServiceState.NO_ANSWER, str(e)) from e

    def _accepted(self, response: requests.Response) -> requests.Response:
        """Return *response*, unless it is an error."""
        if response.status_code < _CLIENT_ERROR:
            return response
        raise ForgeApiError(
            ServiceState.NO_ANSWER
            if response.status_code >= _SERVER_ERROR
            else ServiceState.REFUSED,
            f"{self._reason(response)} (HTTP {response.status_code})",
        )

    def _reason(self, response: requests.Response) -> str:
        try:
            body = response.json()
        except requests.exceptions.JSONDecodeError:
            body = None
        message = body.get("message") if isinstance(body, dict) else None
        # A server may repeat the token that it refuses.
        mask = SecretMask(
            [self._token.get_secret_value()] if self._token is not None else [],
        )
        return mask.feed(str(message or "no reason given")) + mask.flush()

    def _parse[T](self, response: requests.Response, answer: TypeAdapter[T]) -> T:
        try:
            return answer.validate_json(response.content)
        except ValidationError as e:
            # Its own message would quote what the server sent.
            raise ForgeApiError(
                ServiceState.REFUSED,
                f"{self._url} does not answer as the API of this type of service",
            ) from e


@contextmanager
def open_api(url: str, token: SecretStr | None, *, retries: int) -> Generator[RestApi]:
    """Open the API at *url*, trying *retries* times more what may pass by itself."""
    with requests.Session() as session:
        session.headers["User-Agent"] = "nbkp"
        adapter = HTTPAdapter(
            max_retries=Retry(
                total=retries,
                status_forcelist=_PASSING_STATUSES,
                backoff_factor=1,
                backoff_jitter=1,
                retry_after_max=_MAX_RETRY_AFTER_SECONDS,
                raise_on_status=False,
            ),
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        yield RestApi(session, url, token)
