import pytest

import provider
from app import provider_client
from app.provider_client import ProviderBusy, reference_for
from tests.conftest import place

KETTLE = [{"sku": "KETTLE", "quantity": 1}]


def provider_orders():
    return provider.list_orders().body["orders"]


def live_orders():
    return [order for order in provider_orders() if order["status"] == "live"]


def billed_in_total():
    """What the provider has billed all customers: cancelled orders count with what they still hold."""
    return sum(order["amount_cents"] for order in provider_orders())


# --- Timeouts: the provider usually processed the request anyway --------------------------

def test_a_timeout_that_was_processed_is_not_billed_twice(client):
    provider.set_plan(["timeout", "ok"])
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 201
    assert len(live_orders()) == 1
    assert live_orders()[0]["id"] == response.json()["provider_order_id"]
    assert billed_in_total() == 1999


def test_every_try_of_one_purchase_uses_the_same_reference(client):
    provider.set_plan(["timeout", "timeout", "ok"])
    assert place(client, {"KETTLE": 1}).status_code == 201
    assert len({reference for reference, _ in provider.calls()}) == 1


def test_giving_up_leaves_nothing_billed_or_reserved(client):
    provider.set_plan(["timeout", "timeout", "timeout"])
    assert place(client, {"KETTLE": 1}).status_code == 503
    assert live_orders() == []
    assert billed_in_total() == 0
    assert provider.stock("KETTLE") == 1000


def test_pressing_buy_again_after_a_failure_bills_once(client):
    # Complaint 2: "it said the order failed, so I pressed Buy again".
    provider.set_plan(["timeout", "timeout", "timeout"])
    assert place(client, {"KETTLE": 1}).status_code == 503
    second = place(client, {"KETTLE": 1})
    assert second.status_code == 201
    assert len(live_orders()) == 1
    assert billed_in_total() == 1999
    assert second.json()["charged"] == 19.99


def test_a_purchase_the_provider_has_but_we_never_stored_is_taken_over(client):
    # For example: the service died after the provider answered and before we saved the order.
    existing = provider.create_order(reference_for("cust-1", "req-1"), "cust-1", KETTLE, 1999).body["order"]
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 201
    assert response.json()["provider_order_id"] == existing["id"]
    assert len(provider_orders()) == 1


def test_the_same_request_id_with_another_cart_is_refused_when_the_provider_has_the_other_one(client):
    provider.create_order(reference_for("cust-1", "req-1"), "cust-1",
                          [{"sku": "KETTLE", "quantity": 2}], 3998)
    assert place(client, {"KETTLE": 1}).status_code == 409
    assert client.get("/customers/cust-1").json()["orders"] == []


def test_the_provider_is_billed_exact_cents(client):
    # int(19.99 * 100) is 1998; 4 bags of coffee are 24.84, not 24.82.
    place(client, {"KETTLE": 1}, request_id="a")
    place(client, {"COFFEE": 4}, request_id="b")
    place(client, {"MUG-MEDIUM": 6}, request_id="c")
    assert sorted(order["amount_cents"] for order in provider_orders()) == [1999, 2400, 2484]


# --- The reference ---------------------------------------------------------------------

def test_a_reference_depends_on_customer_and_request_id():
    assert reference_for("cust-1", "req-1") == reference_for("cust-1", "req-1")
    assert reference_for("cust-1", "req-1") != reference_for("cust-2", "req-1")
    assert reference_for("cust-1", "req-1") != reference_for("cust-1", "req-2")
    assert reference_for("a:b", "c") != reference_for("a", "b:c")
    assert reference_for("cust-1", "req-1") != reference_for("cust-1", "req-1", generation=1)


# --- Rate limit: wait if it is short, answer 503 if it is long ---------------------------------

def test_short_waits_are_waited_out_without_calling_early(client):
    provider.set_plan([("busy", 0.01), ("busy", 0.01), ("busy", 0.01), "ok"])
    assert place(client, {"KETTLE": 1}).status_code == 201  # 3 waits and 1 try: waiting is not a failed try
    assert [what for _, what in provider.calls()] == ["busy", "busy", "busy", "ok"]  # never "too early"


def test_too_many_short_waits_for_one_request(client):
    provider.set_plan([("busy", 0.01)] * 6)
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "1"


@pytest.mark.parametrize("wait, retry_after", [(2.01, "3"), (2.5, "3"), (3.0, "3"), (30, "30")])
def test_a_long_wait_answers_503_at_once_rounded_up(client, wait, retry_after):
    provider.set_plan([("busy", wait)])
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 503
    assert response.headers["Retry-After"] == retry_after
    assert len(provider.calls()) == 1


def test_nobody_calls_the_provider_during_a_long_wait(client, monkeypatch):
    monkeypatch.setattr(provider_client, "MAX_SHORT_WAIT", 0.05)
    provider.set_plan([("busy", 0.3)])
    assert place(client, {"KETTLE": 1}, customer_id="cust-1").status_code == 503

    other = place(client, {"TEAPOT": 1}, customer_id="cust-2")  # a different request, still told to wait
    assert other.status_code == 503
    assert other.headers["Retry-After"] == "1"
    assert len(provider.calls()) == 1  # it was never sent

    import time
    time.sleep(0.35)
    assert place(client, {"KETTLE": 1}, customer_id="cust-1").status_code == 201
    assert [what for _, what in provider.calls()] == ["busy", "ok"]  # still no "too early"


def test_the_two_second_limit(monkeypatch):
    slept = []
    monkeypatch.setattr(provider_client.time, "sleep", slept.append)

    provider_client.reset_cooldown()
    provider_client.start_cooldown(2.0)
    provider_client.wait_out_cooldown()  # exactly 2 seconds: wait and carry on
    assert len(slept) == 1 and 0 < slept[0] <= 2.0

    provider_client.reset_cooldown()
    provider_client.start_cooldown(2.2)
    with pytest.raises(ProviderBusy) as busy:
        provider_client.wait_out_cooldown()
    assert busy.value.retry_after == 3
    provider_client.reset_cooldown()


def test_a_shorter_wait_never_cuts_a_longer_one_short():
    provider_client.reset_cooldown()
    provider_client.start_cooldown(30)
    provider_client.start_cooldown(1)
    assert provider_client.cooldown_remaining() > 29
    provider_client.reset_cooldown()


# --- Refused orders keep nothing reserved --------------------------------------------------

def test_a_refused_order_releases_what_it_had_reserved(client):
    provider.reset(stock={"GRINDER": 0})
    response = place(client, {"KETTLE": 2, "GRINDER": 1})  # the kettles are reserved before the grinder is refused
    assert response.status_code == 409
    assert provider.list_holds().body["holds"] == []
    assert provider.stock("KETTLE") == 1000


def test_a_refused_order_leaves_no_order_behind(client):
    provider.reset(stock={"GRINDER": 0})
    place(client, {"KETTLE": 1, "GRINDER": 1})
    assert provider_orders() == []
    assert client.get("/customers/cust-1").json()["orders"] == []


# --- Quantities -------------------------------------------------------------------------------

def test_a_product_listed_twice_cannot_go_over_1000(client):
    cart = [{"sku": "KETTLE", "quantity": 600}, {"sku": "KETTLE", "quantity": 600}]
    response = client.post("/orders", json={"customer_id": "cust-1", "request_id": "x", "items": cart})
    assert response.status_code == 422
    assert provider_orders() == []


def test_exactly_1000_is_fine(client):
    assert place(client, {"KETTLE": 1000}).status_code == 201