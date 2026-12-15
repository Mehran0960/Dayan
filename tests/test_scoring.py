import pytest

from dayan_engine.scoring import expected_net_commission_per_1000_views


def test_expected_commission_calculation():
    result = expected_net_commission_per_1000_views(
        commission_per_valid_order=120_000,
        click_through_rate=0.02,
        click_to_valid_order_rate=0.03,
        invalid_or_return_rate=0.10,
    )
    assert result == pytest.approx(64_800)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"click_through_rate": -0.01},
        {"click_to_valid_order_rate": 1.01},
        {"invalid_or_return_rate": -0.2},
    ],
)
def test_invalid_rates_are_rejected(kwargs):
    values = {
        "commission_per_valid_order": 100_000,
        "click_through_rate": 0.02,
        "click_to_valid_order_rate": 0.03,
        "invalid_or_return_rate": 0.1,
    }
    values.update(kwargs)
    with pytest.raises(ValueError):
        expected_net_commission_per_1000_views(**values)


def test_negative_commission_is_rejected():
    with pytest.raises(ValueError):
        expected_net_commission_per_1000_views(
            commission_per_valid_order=-1,
            click_through_rate=0.02,
            click_to_valid_order_rate=0.03,
            invalid_or_return_rate=0.1,
        )



def test_view_velocity_is_normalized_per_hour():
    from dayan_engine.scoring import calculate_view_velocity

    assert calculate_view_velocity(
        earlier_views=1_000,
        later_views=1_120,
        elapsed_hours=3,
    ) == pytest.approx(40)


def test_view_acceleration_is_change_in_hourly_velocity():
    from dayan_engine.scoring import calculate_view_acceleration

    assert calculate_view_acceleration(
        earlier_velocity=20,
        later_velocity=50,
        elapsed_between_midpoints_hours=4,
    ) == pytest.approx(7.5)


def test_view_metrics_reject_invalid_elapsed_time():
    from dayan_engine.scoring import calculate_view_velocity

    with pytest.raises(ValueError):
        calculate_view_velocity(
            earlier_views=100,
            later_views=150,
            elapsed_hours=0,
        )
