"""Environment-only credential loading.

This module deliberately never reads credentials from tracked files and never
prints or logs credential values.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


class ConfigurationError(RuntimeError):
    """Raised when required runtime configuration is missing."""


@dataclass(frozen=True)
class DayanCredentials:
    username: str = field(repr=False)
    password: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "DayanCredentials":
        username = os.getenv("DAYAN_USERNAME") or os.getenv("USERNAME")
        password = os.getenv("DAYAN_PASSWORD") or os.getenv("PASSWORD")

        missing = []
        if not username:
            missing.append("USERNAME (or DAYAN_USERNAME)")
        if not password:
            missing.append("PASSWORD (or DAYAN_PASSWORD)")

        if missing:
            raise ConfigurationError(
                "Missing runtime secret(s): " + ", ".join(missing)
            )

        return cls(username=username, password=password)
