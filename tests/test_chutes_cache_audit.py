from scripts.chutes_cache_audit import summarize


def test_coverage_and_worker_attribution():
    def row(second, alias, value, family="telegram_bot", model="A"):
        return {
            "startTime": f"2026-12-27T00:00:{second:02}Z",
            "model": model,
            "metadata": {
                "status": 200,
                "cache_worker": alias,
                "interface_name": family,
            },
            "usageDetails": {"prompt_tokens": 100, "cache_read_input_tokens": value},
        }

    a, b = "0123456789abcdef", "fedcba9876543210"
    result = summarize(
        [
            row(0, a, 0),
            row(1, None, None, "grillo"),
            row(2, a, 80),
            row(3, b, 60),
            row(4, "invalid", 0),
            row(5, b, 50, model="B"),
        ]
    )
    assert result["overall"]["cached_pct"] == 38
    assert result["overall"]["missing"] == 1
    assert result["overall"]["hit_calls"] == 3
    assert result["overall"]["reported"] == 5
    assert a not in str(result) and b not in str(result)
    groups = result["comparisons"]
    assert groups["A / telegram_bot / <2m / same / interleaved"]["cached"] == 80
    assert groups["A / telegram_bot / <2m / different / consecutive"]["cached"] == 60
    assert groups["A / telegram_bot / <2m / unknown / consecutive"]["cached"] == 0
    assert groups["B / telegram_bot / first / unknown / first"]["calls"] == 1
