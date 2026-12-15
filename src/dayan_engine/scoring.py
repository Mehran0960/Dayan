"""Transparent first-pass economics helpers.

No conversion, return or commission assumptions are hard-coded. Until real
account data exists, every estimate must be supplied explicitly by the caller.
"""

from __future__ import annotations


def expected_net_commission_per_1000_views(
    *,
    commission_per_valid_order: float,
    click_through_rate: float,
    click_to_valid_order_rate: float,
    invalid_or_return_rate: float,
) -> float:
    """Estimate net commission per 1,000 video views.

    Rates must be fractions between 0 and 1. The commission should be the
    expected commission for a valid order in the same currency.
    """
    if commission_per_valid_order < 0:
        raise ValueError("commission_per_valid_order cannot be negative.")

    rates = {
        "click_through_rate": click_through_rate,
        "click_to_valid_order_rate": click_to_valid_order_rate,
        "invalid_or_return_rate": invalid_or_return_rate,
    }
    for name, value in rates.items():
        if not 0 <= value <= 1:
            raise ValueError(f"{name} must be between 0 and 1.")

    valid_orders_per_view = (
        click_through_rate
        * click_to_valid_order_rate
        * (1 - invalid_or_return_rate)
    )
    return commission_per_valid_order * valid_orders_per_view * 1000



def calculate_view_velocity(
    *,
    earlier_views: int,
    later_views: int,
    elapsed_hours: float,
) -> float:
    """Return net views gained per hour between two observations."""
    if earlier_views < 0 or later_views < 0:
        raise ValueError("View counts cannot be negative.")
    if elapsed_hours <= 0:
        raise ValueError("elapsed_hours must be positive.")
    return (later_views - earlier_views) / elapsed_hours


def calculate_view_acceleration(
    *,
    earlier_velocity: float,
    later_velocity: float,
    elapsed_between_midpoints_hours: float,
) -> float:
    """Return change in views/hour per hour between two velocity windows."""
    if elapsed_between_midpoints_hours <= 0:
        raise ValueError("elapsed_between_midpoints_hours must be positive.")
    return (later_velocity - earlier_velocity) / elapsed_between_midpoints_hours
