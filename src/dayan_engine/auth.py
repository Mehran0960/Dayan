"""Authentication against the Dayan partner login endpoint.

The request and response shape are based on Dayan's publicly served frontend
bundle. This endpoint is not yet backed by a public API specification.
"""

from __future__ import annotations

from typing import Any

import requests

from .config import DayanCredentials


AUTH_API_BASE = "https://apipro.dayano.com/api/admin/v1/"
SIGN_IN_PATH = "partner-accounts/signin"


class DayanAuthenticationError(RuntimeError):
    """Sanitized authentication failure; never includes secrets or response body."""


def authenticate(
    credentials: DayanCredentials,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (5.0, 20.0),
) -> str:
    """Exchange username/password for a bearer token without following redirects."""
    owns_session = session is None
    http = session or requests.Session()
    url = AUTH_API_BASE + SIGN_IN_PATH
    try:
        try:
            response = http.post(
                url,
                json={"username": credentials.username, "password": credentials.password},
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "User-Agent": "dayan-engine/0.3.0",
                },
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise DayanAuthenticationError("Dayan sign-in request failed.") from None
    finally:
        if owns_session:
            http.close()

    if not 200 <= response.status_code < 300:
        raise DayanAuthenticationError(
            f"Dayan sign-in was not successful (HTTP {response.status_code})."
        )

    try:
        body: Any = response.json()
    except ValueError:
        raise DayanAuthenticationError("Dayan sign-in returned a non-JSON response.") from None

    # The public frontend destructures Axios response.data.data and then uses
    # that value directly as the bearer token.
    if not isinstance(body, dict) or not isinstance(body.get("data"), str):
        raise DayanAuthenticationError(
            "Dayan sign-in response did not contain the expected token field."
        )

    token = body["data"].strip()
    if not token:
        raise DayanAuthenticationError("Dayan sign-in returned an empty token.")
    return token
