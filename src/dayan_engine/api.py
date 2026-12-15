"""Minimal read-only client for the Dayan partner API.

The route names below were observed in Dayan's publicly served frontend bundle.
They are not a substitute for an official API specification and may change.
Authentication is intentionally kept out of this first implementation until
the sign-in request/response contract has been verified.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

import requests


PARTNER_API_BASE = "https://NewApi.DayanAffiliate.com/api/partner/v1/"


class DayanAPIError(RuntimeError):
    """A sanitized API error that does not expose tokens or credentials."""


class DayanPartnerClient:
    """Read-only access to partner account, shops, products and banners."""

    def __init__(
        self,
        access_token: str,
        *,
        session: requests.Session | None = None,
        timeout: tuple[float, float] = (5.0, 20.0),
    ) -> None:
        if not access_token or not access_token.strip():
            raise ValueError("A non-empty access token is required.")

        self._session = session or requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
                "User-Agent": "dayan-engine/0.1.0",
            }
        )
        self._timeout = timeout

    def _get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        url = urljoin(PARTNER_API_BASE, path.lstrip("/"))
        try:
            response = self._session.get(
                url,
                params=params,
                timeout=self._timeout,
            )
            response.raise_for_status()
            body = response.json()
        except requests.RequestException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            suffix = f" (HTTP {status})" if status else ""
            raise DayanAPIError(f"Dayan API request failed{suffix}.") from None
        except ValueError:
            raise DayanAPIError("Dayan API returned a non-JSON response.") from None

        if not isinstance(body, dict):
            raise DayanAPIError("Unexpected Dayan API response format.")

        # The frontend expects Axios response.data.data for these routes.
        payload = body.get("data", body)
        if isinstance(payload, dict) and "errors" in payload and not payload.get("data"):
            raise DayanAPIError("Dayan API reported an application error.")

        if isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload

    def get_account(self) -> Any:
        return self._get("accounts/me")

    def list_shops(self) -> Any:
        return self._get("shops")

    def get_advertise_configs(self) -> Any:
        return self._get("advertises/configs")

    def search_products(self, *, title: str, shop_domain: str) -> Any:
        return self._get(
            "products",
            params={"title": title, "shopDomain": shop_domain},
        )

    def get_banners(
        self,
        *,
        advertise_area: str,
        advertise_kind: str,
        shop_domain: str,
        product_ids: list[str],
    ) -> Any:
        return self._get(
            "banners",
            params={
                "advertiseArea": advertise_area,
                "advertiseKind": advertise_kind,
                "shopDomain": shop_domain,
                "productIds": ",".join(product_ids),
            },
        )
