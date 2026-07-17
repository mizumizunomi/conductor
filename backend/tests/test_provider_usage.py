from app import provider_usage


def test_claude_usage_normalizes_active_and_inactive_windows():
    result = provider_usage.normalize_claude_usage(
        {
            "five_hour": {"utilization": 0, "resets_at": None},
            "seven_day": {"utilization": 18, "resets_at": "2026-07-21T23:59:59+00:00"},
            "extra_usage": {"is_enabled": False},
        },
        {"subscriptionType": "pro", "accessToken": "must-not-leak"},
    )

    assert result["remaining_percent"] == 82
    assert result["windows"][0]["active"] is False
    assert result["windows"][1]["remaining_percent"] == 82
    assert "must-not-leak" not in str(result)


def test_codex_usage_preserves_model_scoped_buckets():
    result = provider_usage.normalize_codex_usage(
        {
            "rateLimits": {"limitId": "codex", "planType": "prolite"},
            "rateLimitsByLimitId": {
                "codex": {
                    "limitId": "codex",
                    "primary": {"usedPercent": 9, "windowDurationMins": 10080, "resetsAt": 1784800977},
                },
                "spark": {
                    "limitId": "spark",
                    "limitName": "Codex Spark",
                    "primary": {"usedPercent": 25, "windowDurationMins": 300, "resetsAt": 1784800977},
                },
            },
        },
        {"summary": {"lifetimeTokens": 123}, "dailyUsageBuckets": []},
    )

    assert result["remaining_percent"] == 75
    assert [window["label"] for window in result["windows"]] == [
        "Codex weekly",
        "Codex Spark 5h",
    ]
    assert result["account_usage"]["lifetime_tokens"] == 123
