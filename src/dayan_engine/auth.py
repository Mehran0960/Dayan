"""Authentication against the Dayan partner login endpoint.

The request and response shape are based on Dayan's publicly served frontend
bundle. This endpoint is not yet backed by a public API specification.
"""

from __future__ import annotations

from typing import Any
import time

import requests

from .config import DayanCredentials


AUTH_API_BASE = "https://apipro.dayano.com/api/admin/v1/"
SIGN_IN_PATH = "partner-accounts/signin"
AUTH_MAX_ATTEMPTS = 8
AUTH_MAX_DELAY_SECONDS = 15
# The sign-in host has intermittently returned a transient 404 while other
# authenticated panel workflows succeeded. Retry it briefly, but still fail
# closed if the route remains unavailable after the bounded attempts.
AUTH_RETRYABLE_STATUS_CODES = {404, 408, 429}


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
        response = None
        for attempt in range(AUTH_MAX_ATTEMPTS):
            try:
                response = http.post(
                    url,
                    json={"username": credentials.username, "password": credentials.password},
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                        "User-Agent": "dayan-engine/0.3.0",
                        "Origin": "https://dayanaffiliate.com",
                        "Referer": "https://dayanaffiliate.com/panel/login",
                        "Sec-Fetch-Site": "same-site",
                        "Sec-Fetch-Mode": "cors",
                        "Sec-Fetch-Dest": "empty",
                    },
                    timeout=timeout,
                    allow_redirects=False,
                )
            except requests.RequestException:
                if attempt + 1 >= AUTH_MAX_ATTEMPTS:
                    raise DayanAuthenticationError("Dayan sign-in request failed.") from None
                time.sleep(min(2 ** attempt, AUTH_MAX_DELAY_SECONDS))
                continue

            retryable_status = (
                response.status_code in AUTH_RETRYABLE_STATUS_CODES
                or 500 <= response.status_code < 600
            )
            if retryable_status and attempt + 1 < AUTH_MAX_ATTEMPTS:
                time.sleep(2 ** attempt)
                continue
            break
    finally:
        if owns_session:
            http.close()

    if response is None:
        raise DayanAuthenticationError("Dayan sign-in request failed.")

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
