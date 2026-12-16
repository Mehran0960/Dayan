from dayan_engine.ranking import rank_snapshot_posts


def test_acceleration_takes_priority_over_velocity_and_total_views():
    records = [
        {
            "post_id": "views",
            "observations": [{"views": 100_000, "media_type": "video"}],
        },
        {
            "post_id": "velocity",
            "observations": [{"views": 2_000, "views_per_hour": 80, "media_type": "video"}],
        },
        {
            "post_id": "acceleration",
            "observations": [
                {"views": 1_000, "views_per_hour": 50, "views_acceleration_per_hour_squared": 12, "media_type": "video"}
            ],
        },
    ]

    ranked = rank_snapshot_posts(records)
    assert [item["post_id"] for item in ranked] == [
        "acceleration",
        "velocity",
        "views",
    ]


def test_ranking_orders_by_highest_signal_within_each_tier():
    records = [
        {"post_id": "a", "observations": [{"views": 100, "views_per_hour": 10, "media_type": "video"}]},
        {"post_id": "b", "observations": [{"views": 100, "views_per_hour": 20, "media_type": "video"}]},
        {
            "post_id": "c",
            "observations": [
                {
                    "views": 100,
                    "media_type": "video",
                    "views_per_hour": 5,
                    "views_acceleration_per_hour_squared": 1,
                }
            ],
        },
        {
            "post_id": "d",
            "observations": [
                {
                    "views": 100,
                    "media_type": "video",
                    "views_per_hour": 5,
                    "views_acceleration_per_hour_squared": 3,
                }
            ],
        },
    ]

    ranked = rank_snapshot_posts(records)
    assert [item["post_id"] for item in ranked] == ["d", "c", "b", "a"]


def test_explicit_campaign_commission_is_only_a_tie_breaker():
    records = [
        {
            "post_id": "low",
            "observations": [
                {
                    "views": 100,
                    "media_type": "video",
                    "views_per_hour": 20,
                    "commission_mentions": [{"amount": 100_000, "currency": "TOMAN"}],
                }
            ],
        },
        {
            "post_id": "high",
            "observations": [
                {
                    "views": 100,
                    "media_type": "video",
                    "views_per_hour": 20,
                    "commission_mentions": [{"amount": 300_000, "currency": "TOMAN"}],
                }
            ],
        },
    ]

    ranked = rank_snapshot_posts(records)
    assert [item["post_id"] for item in ranked] == ["high", "low"]
    assert ranked[0]["explicit_commission_mention_toman"] == 300_000



def test_non_video_posts_are_not_ranked_as_video_candidates():
    records = [
        {
            "post_id": "video",
            "observations": [{"views": 100, "media_type": "video", "views_per_hour": 5}],
        },
        {
            "post_id": "image",
            "observations": [{"views": 10_000, "media_type": "image", "views_per_hour": 100}],
        },
        {
            "post_id": "unknown",
            "observations": [{"views": 20_000, "views_per_hour": 200}],
        },
    ]

    ranked = rank_snapshot_posts(records)
    assert [item["post_id"] for item in ranked] == ["video"]



def test_zero_or_negative_acceleration_falls_back_to_positive_velocity():
    records = [
        {
            "post_id": "zero-acceleration",
            "observations": [{
                "views": 5000,
                "views_per_hour": 10,
                "views_acceleration_per_hour_squared": 0,
                "media_type": "video",
            }],
        },
        {
            "post_id": "negative-acceleration",
            "observations": [{
                "views": 200,
                "views_per_hour": 30,
                "views_acceleration_per_hour_squared": -2,
                "media_type": "video",
            }],
        },
        {
            "post_id": "positive-velocity-only",
            "observations": [{
                "views": 1000,
                "views_per_hour": 20,
                "media_type": "video",
            }],
        },
    ]

    ranked = rank_snapshot_posts(records)
    assert [item["post_id"] for item in ranked] == [
        "negative-acceleration",
        "positive-velocity-only",
        "zero-acceleration",
    ]
    assert all(item["signal_type"] == "velocity" for item in ranked)


def test_nonpositive_velocity_falls_back_to_total_views():
    records = [
        {
            "post_id": "declining",
            "observations": [{
                "views": 80_000,
                "views_per_hour": -5,
                "views_acceleration_per_hour_squared": -1,
                "media_type": "video",
            }],
        },
        {
            "post_id": "growing",
            "observations": [{
                "views": 100,
                "views_per_hour": 1,
                "media_type": "video",
            }],
        },
    ]

    ranked = rank_snapshot_posts(records)
    assert [item["post_id"] for item in ranked] == ["growing", "declining"]
    assert ranked[1]["signal_type"] == "views"
