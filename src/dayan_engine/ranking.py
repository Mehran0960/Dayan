"""Rank video-only public content snapshots by observed attention momentum.

Priority is lexicographic, not a blended score:
1) observed view acceleration,
2) observed view velocity when acceleration is unavailable,
3) total views when no velocity can yet be calculated.

Explicit commission mentions are tie-break information only; they are not
treated as verified commission or sales data.
"""

from __future__ import annotations

from typing import Any, Iterable


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _latest_observation(record: dict[str, Any]) -> dict[str, Any] | None:
    observations = record.get("observations")
    if not isinstance(observations, list) or not observations:
        return None
    latest = observations[-1]
    return latest if isinstance(latest, dict) else None


def _explicit_commission_toman(observation: dict[str, Any]) -> int:
    total = 0
    mentions = observation.get("commission_mentions")
    if not isinstance(mentions, list):
        return total
    for mention in mentions:
        if not isinstance(mention, dict):
            continue
        if mention.get("currency") != "TOMAN":
            continue
        amount = mention.get("amount")
        if isinstance(amount, int) and not isinstance(amount, bool) and amount > 0:
            total += amount
    return total


def rank_snapshot_posts(
    posts: Iterable[dict[str, Any]],
    *,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Rank video posts by positive acceleration, then positive velocity, then views."""
    if limit <= 0:
        return []

    ranked: list[tuple[tuple[float, ...], dict[str, Any]]] = []
    for record in posts:
        if not isinstance(record, dict):
            continue
        observation = _latest_observation(record)
        if observation is None or observation.get("media_type") != "video":
            continue

        acceleration = _number(observation.get("views_acceleration_per_hour_squared"))
        velocity = _number(observation.get("views_per_hour"))
        views = _number(observation.get("views")) or 0.0
        commission = float(_explicit_commission_toman(observation))

        if acceleration is not None and acceleration > 0 and velocity is not None and velocity > 0:
            tier = 3.0
            signal_type = "acceleration"
            signal_value = acceleration
            key = (tier, acceleration, velocity, commission, views)
        elif velocity is not None and velocity > 0:
            tier = 2.0
            signal_type = "velocity"
            signal_value = velocity
            key = (tier, velocity, commission, views)
        else:
            tier = 1.0
            signal_type = "views"
            signal_value = views
            key = (tier, views, commission)

        ranked.append(
            (
                key,
                {
                    "post_id": str(record.get("post_id") or ""),
                    "permalink": record.get("permalink"),
                    "signal_type": signal_type,
                    "signal_value": signal_value,
                    "views": int(views),
                    "explicit_commission_mention_toman": int(commission),
                    "product_codes": list(observation.get("product_codes") or []),
                    "media_type": observation.get("media_type"),
                },
            )
        )

    ranked.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in ranked[:limit]]
