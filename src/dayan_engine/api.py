"""Read-only client for the Dayan partner API.

Routes and response envelopes were observed in Dayan's publicly served
frontend bundle. They are not a substitute for an official API specification.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

import requests


PARTNER_API_BASE = "https://NewApi.DayanAffiliate.com/api/partner/v1/"


class DayanAPIError(RuntimeError):
    """A sanitized API error that does not expose tokens or response bodies."""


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
                "User-Agent": "dayan-engine/0.3.0",
            }
        )
        self._timeout = timeout

    def close(self) -> None:
        self._session.close()

    def _get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        url = urljoin(PARTNER_API_BASE, path.lstrip("/"))
        try:
            response = self._session.get(
                url,
                params=params,
                timeout=self._timeout,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise DayanAPIError("Dayan API request failed.") from None

        if not 200 <= response.status_code < 300:
            raise DayanAPIError(
                f"Dayan API request failed (HTTP {response.status_code})."
            )

        try:
            body = response.json()
        except ValueError:
            raise DayanAPIError("Dayan API returned a non-JSON response.") from None

        # The frontend checks response.data and returns response.data.data.
        if not isinstance(body, dict) or "data" not in body or body["data"] is None:
            raise DayanAPIError("Dayan API response did not contain the expected data field.")
        return body["data"]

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
