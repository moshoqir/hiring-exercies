from datetime import datetime, timezone

from app import clock
from tests.conftest import place


def at(monkeypatch, day, hour=10):
    """Pretend it is this moment (the service takes its time from app.clock)."""
    moment = datetime(2026, 11, day, hour, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clock, "now", lambda: moment)


def report(client, day):
    return client.get("/reports/daily", params={"date": "2026-11-%02d" % day}).json()


def test_cancelled_orders_are_left_out_of_the_report(client, monkeypatch):
    # Complaint 7: "3 of that day's orders were cancelled and refunded, so neither number can be right".
    at(monkeypatch, 3)
    place(client, {"KETTLE": 1}, request_id="a")
    cancelled = place(client, {"TEAPOT": 1, "SPOON": 3}, request_id="b").json()
    place(client, {"SPOON": 3}, request_id="c")
    client.post("/orders/%d/cancel" % cancelled["order_id"])

    assert report(client, 3) == {
        "date": "2026-11-03",
        "orders": 2,
        "revenue": 22.99,
        "units_sold": {"KETTLE": 1, "SPOON": 3},
    }


def test_a_day_with_only_cancelled_orders_is_empty(client, monkeypatch):
    at(monkeypatch, 4)
    order = place(client, {"KETTLE": 1}).json()
    client.post("/orders/%d/cancel" % order["order_id"])
    assert report(client, 4) == {"date": "2026-11-04", "orders": 0, "revenue": 0, "units_sold": {}}


def test_the_report_covers_one_date_only(client, monkeypatch):
    at(monkeypatch, 3)
    place(client, {"KETTLE": 1}, request_id="a")
    at(monkeypatch, 4)
    place(client, {"GRINDER": 1}, request_id="b")
    assert report(client, 3)["revenue"] == 19.99
    assert report(client, 4)["revenue"] == 34.90


def test_cancelling_later_changes_the_report(client, monkeypatch):
    at(monkeypatch, 3)
    order = place(client, {"KETTLE": 1}).json()
    assert report(client, 3)["orders"] == 1
    at(monkeypatch, 5)  # cancelled two days later: it still did not happen on the 3rd
    client.post("/orders/%d/cancel" % order["order_id"])
    assert report(client, 3)["orders"] == 0