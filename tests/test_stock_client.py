import httpx

from ridgeline.stock import StockClient

OK_BODY = {"items": [{"part_number": "RL1", "warehouses": {"DAL": 5, "PHX": 0}, "as_of": "2026-10-12T08:00:00-05:00"}],
           "not_found": ["RL2"]}
UNAVAILABLE = (503, {"error": "service_unavailable", "retry_after_seconds": 2})


def make_client(responses, sleeps, **kw):
    """responses: list of (status, body) or Exception, served in order."""
    calls = []

    def handler(request: httpx.Request):
        calls.append(request)
        r = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(r, Exception):
            raise r
        return httpx.Response(r[0], json=r[1])

    client = StockClient("http://stock", transport=httpx.MockTransport(handler), sleep=sleeps.append, **kw)
    return client, calls


def test_success_parses_found_and_not_found():
    client, calls = make_client([(200, OK_BODY)], [])
    res = client.get_stock(["RL1", "RL2"])
    assert res["RL1"].status == "ok" and res["RL1"].total == 5
    assert res["RL2"].status == "not_found"
    assert calls[0].url.params["part_numbers"] == "RL1,RL2"


def test_retries_503_then_succeeds_and_honours_retry_after():
    sleeps = []
    client, calls = make_client([UNAVAILABLE, UNAVAILABLE, (200, OK_BODY)], sleeps, backoff_max_s=4.0)
    res = client.get_stock(["RL1", "RL2"])
    assert res["RL1"].status == "ok"
    assert len(calls) == 3
    assert all(s >= 2 for s in sleeps)  # retry_after_seconds=2 respected


def test_retries_on_timeout():
    sleeps = []
    client, calls = make_client([httpx.ReadTimeout("slow"), (200, OK_BODY)], sleeps)
    assert client.get_stock(["RL1"])["RL1"].status == "ok"
    assert len(calls) == 2


def test_gives_up_and_marks_unavailable_without_raising():
    sleeps = []
    client, calls = make_client([UNAVAILABLE], sleeps, max_retries=3)
    res = client.get_stock(["RL1", "RL2"])
    assert len(calls) == 4                      # 1 try + 3 retries
    assert len(sleeps) == 3
    assert {r.status for r in res.values()} == {"unavailable"}
    assert "503" in res["RL1"].error


def test_backoff_grows_and_is_capped():
    client, _ = make_client([(200, OK_BODY)], [], backoff_base_s=0.5, backoff_max_s=1.5)
    delays = [client._backoff(a, None) for a in range(5)]
    assert 0.5 <= delays[0] <= 0.75
    assert 1.0 <= delays[1] <= 1.5
    assert all(d <= 1.5 for d in delays)


def test_non_retryable_error_does_not_retry():
    sleeps = []
    client, calls = make_client([(400, {"error": "bad"})], sleeps)
    res = client.get_stock(["RL1"])
    assert len(calls) == 1 and sleeps == []
    assert res["RL1"].status == "unavailable"


def test_batches_of_50_and_dedupes():
    client, calls = make_client([(200, {"items": [], "not_found": []})], [])
    client.get_stock([f"P{i}" for i in range(120)] + ["P0", "P1"])
    assert [len(c.url.params["part_numbers"].split(",")) for c in calls] == [50, 50, 20]


def test_part_missing_from_response_is_unavailable():
    client, _ = make_client([(200, {"items": [], "not_found": []})], [])
    assert client.get_stock(["RL9"])["RL9"].status == "unavailable"
