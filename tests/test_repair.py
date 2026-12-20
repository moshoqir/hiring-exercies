"""The repair, on small worlds that are broken in one way each (and one that is broken in every way)."""

import uuid
from collections import Counter

import provider
from app import db, repair
from app.pricing import to_cents
from tests.conftest import place

KETTLE = [{"sku": "KETTLE", "quantity": 1}]


# --- Helpers for building a broken world --------------------------------------------------

def sql(statement, params=()):
    connection = db.connect()
    with connection:
        connection.execute(statement, params)
    connection.close()


def order_in_db(order_id):
    return db.get_order(order_id)


def provider_order(provider_order_id):
    return provider.get_order(provider_order_id).body["order"]


def live_provider_orders():
    return [order for order in provider.list_orders().body["orders"] if order["status"] == "live"]


def billed(customer_id):
    return sum(o["amount_cents"] for o in provider.list_orders().body["orders"] if o["customer_id"] == customer_id)


def provider_order_like(order, customer_id=None):
    """A second provider order for the same items, as the old service made when a retry timed out."""
    items = [{"sku": line["sku"], "quantity": line["quantity"]} for line in order["lines"]]
    reply = provider.create_order(uuid.uuid4().hex, customer_id or order["customer_id"], items, to_cents(order["total"]))
    return reply.body["order"]


def second_db_order(order, request_id, provider_order_id):
    """Another confirmed order in our database, as the old service made when two identical requests raced."""
    return db.save_order(order["customer_id"], request_id, provider_order_id, order["lines"], order["total"])


def run_twice():
    first = repair.repair()
    assert repair.find_problems() == []
    assert repair.repair() == Counter()  # the second run changes nothing
    assert repair.find_problems() == []
    return first


# --- Nothing wrong ----------------------------------------------------------------------------

def test_a_world_without_problems_is_left_alone(client):
    place(client, {"KETTLE": 1}, request_id="a")
    place(client, {"MUG-MEDIUM": 6, "COFFEE": 4}, request_id="b")
    assert repair.repair() == Counter()
    assert repair.find_problems() == []


def test_an_empty_database_is_fine(client):
    assert repair.repair() == Counter()


# --- Provider orders nobody owns ---------------------------------------------------------------

def test_a_retry_that_was_billed_twice_is_refunded(client):
    # Complaint 1: one order, two bills.
    order = place(client, {"KETTLE": 1, "TEA-BLACK": 1}).json()
    extra = provider_order_like(order)
    assert billed("cust-1") == 2 * 2379
    stock = provider.stock("KETTLE")

    changes = run_twice()

    assert changes["provider_orders_cancelled"] == 1
    assert provider_order(extra["id"])["status"] == "cancelled"
    assert provider_order(extra["id"])["amount_cents"] == 0
    assert provider_order(order["provider_order_id"])["status"] == "live"
    assert billed("cust-1") == 2379
    assert provider.stock("KETTLE") == stock + 1  # the stock of the extra order is back on sale


def test_four_bills_for_one_order(client):
    # Complaint 2: three timeouts, an answer of 503, a second press on Buy.
    order = place(client, {"KETTLE": 2, "COFFEE": 2}).json()
    for _ in range(3):
        provider_order_like(order)
    run_twice()
    assert billed("cust-1") == to_cents(order["total"])
    assert len(live_provider_orders()) == 1


def test_a_request_we_answered_503_to_but_billed_is_refunded(client):
    stray = provider.create_order("old-ref", "cust-9", KETTLE, 1999).body["order"]  # no order of ours
    changes = run_twice()
    assert changes["provider_orders_cancelled"] == 1
    assert provider_order(stray["id"])["status"] == "cancelled"
    assert billed("cust-9") == 0


# --- Cancelled orders and the money --------------------------------------------------------------

def test_a_cancelled_provider_order_that_is_still_billed_is_refunded(client):
    order = place(client, {"GRINDER": 1}).json()
    provider.cancel_order(order["provider_order_id"])  # the old service cancelled but never refunded
    db.mark_cancelled(order["order_id"])
    assert provider_order(order["provider_order_id"])["amount_cents"] == 3490

    changes = run_twice()

    assert changes["refunds"] == 1
    assert provider_order(order["provider_order_id"])["amount_cents"] == 0
    assert billed("cust-1") == 0


def test_our_cancelled_order_with_money_still_on_it_is_zeroed(client):
    order = place(client, {"GRINDER": 1}).json()
    client.post("/orders/%d/cancel" % order["order_id"])
    sql("UPDATE orders SET charged = 34.9 WHERE id = ?", (order["order_id"],))
    changes = run_twice()
    assert changes["cancelled_orders_charged_zeroed"] == 1
    assert order_in_db(order["order_id"])["charged"] == 0


def test_a_cancelled_order_whose_provider_order_is_still_live_is_cancelled_there_too(client):
    order = place(client, {"GRINDER": 1}).json()
    db.mark_cancelled(order["order_id"])  # ours says cancelled, the provider still bills it
    run_twice()
    assert provider_order(order["provider_order_id"])["status"] == "cancelled"
    assert billed("cust-1") == 0


def test_a_confirmed_order_that_lost_its_provider_order_is_cancelled(client):
    order = place(client, {"GRINDER": 1}).json()
    provider.cancel_order(order["provider_order_id"])
    run_twice()
    assert order_in_db(order["order_id"])["status"] == "cancelled"
    assert order_in_db(order["order_id"])["charged"] == 0
    assert billed("cust-1") == 0


# --- One purchase, one order ------------------------------------------------------------------------

def test_a_repeated_request_keeps_the_first_order_only(client):
    first = place(client, {"TEAPOT": 1}).json()
    extra = provider_order_like(first)
    repeat_id = second_db_order(first, "req-1", extra["id"])  # same customer, same request_id

    changes = run_twice()

    assert changes["orders_cancelled"] == 1
    assert order_in_db(first["order_id"])["status"] == "confirmed"
    assert order_in_db(repeat_id)["status"] == "cancelled"
    assert order_in_db(repeat_id)["charged"] == 0
    assert provider_order(extra["id"])["amount_cents"] == 0
    assert billed("cust-1") == 2160


def test_if_the_customer_cancelled_the_purchase_its_repeats_are_cancelled_too(client):
    first = place(client, {"TEAPOT": 1}).json()
    extra = provider_order_like(first)
    repeat_id = second_db_order(first, "req-1", extra["id"])
    client.post("/orders/%d/cancel" % first["order_id"])

    run_twice()

    assert order_in_db(repeat_id)["status"] == "cancelled"
    assert billed("cust-1") == 0


def test_two_requests_by_different_customers_are_two_purchases(client):
    place(client, {"KETTLE": 1}, customer_id="cust-1", request_id="same")
    place(client, {"KETTLE": 1}, customer_id="cust-2", request_id="same")
    assert repair.repair() == Counter()


def test_two_orders_of_ours_cannot_share_one_provider_order(client):
    first = place(client, {"TEAPOT": 1}).json()
    second_id = second_db_order(first, "req-2", first["provider_order_id"])

    run_twice()

    assert order_in_db(first["order_id"])["status"] == "confirmed"
    assert order_in_db(second_id)["status"] == "cancelled"
    assert provider_order(first["provider_order_id"])["status"] == "live"  # still the first one's
    assert billed("cust-1") == 2160


# --- Prices --------------------------------------------------------------------------------------------

def wrong_order(lines, total, provider_cents, customer_id="cust-1", request_id="old-1"):
    """An order as the old service stored it: wrong total, and billed what it said."""
    items = [{"sku": line["sku"], "quantity": line["quantity"]} for line in lines]
    created = provider.create_order("old-" + request_id, customer_id, items, provider_cents).body["order"]
    return db.save_order(customer_id, request_id, created["id"], lines, total), created["id"]


def test_the_mug_deal_is_corrected_and_refunded(client):
    # Complaint 4: six medium mugs, paid for five.
    lines = [{"sku": "MUG-MEDIUM", "quantity": 6, "unit_price": 6.0, "line_total": 30.0}]
    order_id, provider_id = wrong_order(lines, 30.0, 3000)

    run_twice()

    order = order_in_db(order_id)
    assert (order["total"], order["charged"]) == (24.0, 24.0)
    assert order["lines"] == [{"sku": "MUG-MEDIUM", "quantity": 6, "unit_price": 6.0, "line_total": 24.0}]
    assert provider_order(provider_id)["amount_cents"] == 2400


def test_a_cent_too_little_is_billed_up_to_the_price_list(client):
    # Complaint 3: four bags of coffee, 24.82 instead of 24.84.
    lines = [{"sku": "COFFEE", "quantity": 4, "unit_price": 7.3, "line_total": 24.82}]
    order_id, provider_id = wrong_order(lines, 24.82, 2482)
    run_twice()
    assert order_in_db(order_id)["total"] == 24.84
    assert order_in_db(order_id)["charged"] == 24.84
    assert provider_order(provider_id)["amount_cents"] == 2484


def test_the_provider_amount_that_was_cut_short_is_fixed(client):
    # Complaint 3: ours says 19.99 (right), the provider billed 19.98.
    lines = [{"sku": "KETTLE", "quantity": 1, "unit_price": 19.99, "line_total": 19.99}]
    order_id, provider_id = wrong_order(lines, 19.99, 1998)
    changes = run_twice()
    assert provider_order(provider_id)["amount_cents"] == 1999
    assert order_in_db(order_id)["charged"] == 19.99
    assert changes["orders_repriced"] == 0  # our own numbers were right, only the provider's was not


def test_every_line_of_a_repriced_order_is_updated(client):
    lines = [
        {"sku": "TEA-GREEN", "quantity": 3, "unit_price": 4.45, "line_total": 12.02},
        {"sku": "KETTLE", "quantity": 1, "unit_price": 19.99, "line_total": 19.99},
        {"sku": "FILTERS", "quantity": 2, "unit_price": 2.25, "line_total": 3.15},
    ]
    order_id, provider_id = wrong_order(lines, 35.16, 3516)
    run_twice()
    order = order_in_db(order_id)
    assert [(l["sku"], l["line_total"]) for l in order["lines"]] == [("TEA-GREEN", 12.03), ("KETTLE", 19.99), ("FILTERS", 3.16)]
    assert order["total"] == 35.18
    assert provider_order(provider_id)["amount_cents"] == 3518


def test_an_order_with_a_product_we_do_not_sell_is_reported_not_crashed_on(client, capsys):
    lines = [{"sku": "SAMOVAR", "quantity": 1, "unit_price": 99.0, "line_total": 99.0}]
    wrong_order(lines, 99.0, 9900)
    assert repair.main() == 1
    assert "SAMOVAR" in capsys.readouterr().out


# --- Stock holds ------------------------------------------------------------------------------------------

def test_every_hold_is_released(client):
    provider.reset(stock={"GRINDER": 0})
    for index in range(3):  # a refused order leaves its first line reserved
        provider.create_order("refused-%d" % index, "cust-%d" % index,
                              [{"sku": "KETTLE", "quantity": 2}, {"sku": "GRINDER", "quantity": 1}], 1)
    assert provider.stock("KETTLE") == 994

    changes = run_twice()

    assert changes["holds_released"] == 3
    assert provider.list_holds().body["holds"] == []
    assert provider.stock("KETTLE") == 1000


# --- Shop credit --------------------------------------------------------------------------------------------

def test_credit_above_the_limit_is_brought_back_to_25(client):
    for customer, amounts in {"cust-a": [20, 10], "cust-b": [40], "cust-c": [25], "cust-d": [5]}.items():
        for amount in amounts:
            sql("INSERT INTO credits (customer_id, amount, note, created_at) VALUES (?, ?, 'old', 'x')", (customer, amount))

    changes = run_twice()

    assert changes["credit_clamped"] == 2
    assert [db.credit_balance(c) for c in ("cust-a", "cust-b", "cust-c", "cust-d")] == [25, 25, 25, 5]
    connection = db.connect()
    kept = connection.execute("SELECT COUNT(*) FROM credits WHERE note = 'old'").fetchone()[0]
    connection.close()
    assert kept == 5  # what support gave is still there; the correction is a row of its own


# --- Everything at once, and not depending on order numbers ---------------------------------------------

def broken_world(client):
    provider.reset(stock={"GRINDER": 5})  # so that a grinder order can be refused below
    place(client, {"KETTLE": 1}, customer_id="cust-ok", request_id="fine")
    doubled = place(client, {"KETTLE": 1, "TEA-GREEN": 1}, customer_id="cust-2x").json()
    provider_order_like(doubled)
    provider_order_like(doubled)
    raced = place(client, {"TEAPOT": 2}, customer_id="cust-race").json()
    second_db_order(raced, "req-1", provider_order_like(raced)["id"])
    cancelled = place(client, {"KETTLE": 2}, customer_id="cust-cancel").json()
    provider.cancel_order(cancelled["provider_order_id"])
    db.mark_cancelled(cancelled["order_id"])
    # six large mugs, paid for five
    wrong_order([{"sku": "MUG-LARGE", "quantity": 6, "unit_price": 8.5, "line_total": 42.5}], 42.5, 4250,
                customer_id="cust-mugs")
    provider.create_order("stray", "cust-stray", KETTLE, 1999)
    provider.create_order("held", "cust-held", [{"sku": "KETTLE", "quantity": 2}, {"sku": "GRINDER", "quantity": 9}], 1)
    sql("INSERT INTO credits (customer_id, amount, note, created_at) VALUES ('cust-rich', 60, 'old', 'x')")


def test_everything_wrong_at_once_is_put_right_and_stays_right(client):
    broken_world(client)
    assert repair.find_problems() != []
    changes = run_twice()
    assert changes["provider_orders_cancelled"] >= 4   # 2 retries, 1 repeat, 1 stray
    assert changes["orders_repriced"] == 1             # the mugs
    assert changes["holds_released"] == 1
    assert changes["credit_clamped"] == 1
    assert changes["refunds"] >= 5


def test_it_does_not_depend_on_order_numbers(client):
    sql("UPDATE sqlite_sequence SET seq = 7000 WHERE name = 'orders'")
    broken_world(client)
    assert all(order["order_id"] > 7000 for order in db.orders_of_customer("cust-2x"))
    run_twice()


# --- The command ------------------------------------------------------------------------------------------------

def test_the_command_says_what_it_did_and_then_that_there_is_nothing_left(client, capsys):
    place(client, {"KETTLE": 1}).json()
    provider.create_order("stray", "cust-9", KETTLE, 1999)

    assert repair.main() == 0
    assert "provider_orders_cancelled" in capsys.readouterr().out

    assert repair.main() == 0
    assert "Nothing to repair." in capsys.readouterr().out