"""Puts right the orders that are already wrong.

Run it with:

    uv run python -m app.repair

It works on the files named by ORDERS_DB, PROVIDER_STATE and SERVICE_LOG (by
default the files in data/; app/config.py reads them and connects the provider
to PROVIDER_STATE). Run it while the service is stopped: it releases every
stock hold, and with no request in flight none of them can be legitimate.

It is safe to run twice: every step first looks at what is there, and only
changes what is still wrong. The second run changes nothing.

It never looks at order numbers or at the log. It works from two facts only,
our database and what the provider says it has (provider.list_orders()):

 1. Purchases. One customer + one request_id is one purchase. The lowest-numbered
    order of a purchase is the real one (the one the API would return again).
    Repeats of it are cancelled in our database; if the real one was cancelled,
    so are its repeats.
 2. Provider orders. Every confirmed order of ours keeps exactly one live order
    at the provider. Any other live provider order (a retry that timed out but
    was processed, a request we answered 503) belongs to nobody: it is cancelled.
    A confirmed order whose provider order is gone or cancelled is cancelled too.
 3. Money. Every cancelled provider order is set to 0 (cancelling alone does not
    refund) and every cancelled order of ours has charged = 0.
 4. Prices. Every confirmed order is priced again from its stored lines with the
    price list. Our lines, total and charged, and the amount billed at the
    provider, are set to that. (Billing a cent more, where the old rounding
    billed a cent too little, is intended: the price list is the truth.)
 5. Stock holds. Every hold is released.
 6. Shop credit. A customer above 25.00 gets a negative adjustment down to 25.00.

At the end it checks the rules again (find_problems) and exits with 1 if any is broken.
"""

import sys
import time
from collections import Counter
from typing import Any, Callable

import provider
from app import config, db, log
from app.pricing import price_cart, to_cents, to_money

Order = dict[str, Any]


class RepairError(Exception):
    """The provider would not do what we asked, so the repair cannot be trusted to be complete."""


# --- Talking to the provider ----------------------------------------------------------

def call(function: Callable, *args: Any, allowed: tuple[int, ...] = (200,)) -> Any:
    """Call the provider, trying again on a timeout or a 'please wait'. Returns the reply."""
    for _ in range(5):
        try:
            reply = function(*args)
        except provider.ProviderTimeout:
            continue
        if reply.status == 429:
            time.sleep(min(reply.retry_after or 1, 30))
            continue
        if reply.status in allowed:
            return reply
        raise RepairError("%s%r answered %s %s" % (function.__name__, args, reply.status, reply.body))
    raise RepairError("%s%r got no answer" % (function.__name__, args))


def provider_orders() -> dict[str, Order]:
    """All the provider's orders, by provider order id."""
    return {order["id"]: order for order in call(provider.list_orders).body["orders"]}


# --- Reading our database --------------------------------------------------------------

def load_orders() -> list[Order]:
    """All our orders (confirmed and cancelled) with their lines, lowest number first."""
    connection = db.connect()
    try:
        rows = connection.execute("SELECT * FROM orders ORDER BY id").fetchall()
        return [db.to_order(connection, row) for row in rows]
    finally:
        connection.close()


def cancel_in_db(order: Order, reason: str, changes: Counter, **details: Any) -> None:
    db.mark_cancelled(order["order_id"])  # status = cancelled, charged = 0
    changes["orders_cancelled"] += 1
    log.warn("repair", "order_cancelled", order=order["order_id"], reason=reason, **details)


# --- Step 1: one purchase, one order ------------------------------------------------------

def settle_purchases(changes: Counter) -> None:
    orders = load_orders()
    real_order: dict[tuple[str, str], Order] = {}
    for order in orders:  # lowest number first, whatever its status
        real_order.setdefault((order["customer_id"], order["request_id"]), order)

    claimed: set[str] = set()  # provider orders that already belong to a kept order
    for order in orders:
        if order["status"] != "confirmed":
            continue
        real = real_order[(order["customer_id"], order["request_id"])]
        if real["order_id"] != order["order_id"]:
            cancel_in_db(order, "repeat_of_request", changes, repeat_of=real["order_id"])
        elif order["provider_order_id"] in claimed:
            cancel_in_db(order, "provider_order_already_owned", changes, provider_order=order["provider_order_id"])
        else:
            claimed.add(order["provider_order_id"])


# --- Step 2 and 3: provider orders and the money on them ------------------------------------

def settle_provider_orders(changes: Counter) -> None:
    at_provider = provider_orders()

    # A confirmed order needs a live provider order. If it lost it, it cannot be shipped.
    owned: set[str] = set()
    for order in load_orders():
        if order["status"] != "confirmed":
            continue
        theirs = at_provider.get(order["provider_order_id"])
        if theirs is None or theirs["status"] != "live":
            cancel_in_db(order, "provider_order_missing" if theirs is None else "provider_order_cancelled", changes,
                         provider_order=order["provider_order_id"])
        else:
            owned.add(theirs["id"])

    # A live provider order that no confirmed order owns is billed to a customer for nothing.
    for theirs in at_provider.values():
        if theirs["status"] == "live" and theirs["id"] not in owned:
            call(provider.cancel_order, theirs["id"], allowed=(200, 409))
            changes["provider_orders_cancelled"] += 1
            log.warn("repair", "provider_order_cancelled", provider_order=theirs["id"],
                     customer=theirs["customer_id"], amount_cents=theirs["amount_cents"])

    # Cancelling does not give the money back: set_amount(0) does. Look at every cancelled order,
    # also the ones that were cancelled before (by the old service, or by an earlier run that stopped half way).
    for theirs in provider_orders().values():
        if theirs["status"] == "cancelled" and theirs["amount_cents"] > 0:
            call(provider.set_amount, theirs["id"], 0)
            changes["refunds"] += 1
            log.warn("repair", "refunded", provider_order=theirs["id"], customer=theirs["customer_id"],
                     amount_cents=theirs["amount_cents"])

    connection = db.connect()
    with connection:
        cursor = connection.execute("UPDATE orders SET charged = 0 WHERE status = 'cancelled' AND charged != 0")
    connection.close()
    if cursor.rowcount:
        changes["cancelled_orders_charged_zeroed"] += cursor.rowcount
        log.warn("repair", "charged_zeroed", orders=cursor.rowcount)


# --- Step 4: prices ----------------------------------------------------------------------------

def reprice_orders(changes: Counter) -> None:
    at_provider = provider_orders()
    for order in load_orders():
        if order["status"] != "confirmed":
            continue
        try:
            priced = price_cart([{"sku": line["sku"], "quantity": line["quantity"]} for line in order["lines"]])
        except KeyError as unknown:
            changes["orders_not_priceable"] += 1
            log.error("repair", "unknown_product", order=order["order_id"], sku=unknown)
            continue
        want = to_cents(priced["total"])
        theirs = at_provider[order["provider_order_id"]]  # settle_provider_orders made sure it exists and is live

        # Provider first, then our database: if we stop in between, the next run sees the difference and finishes.
        billed = theirs["amount_cents"]
        if billed != want:
            call(provider.set_amount, theirs["id"], want)
            billed = want
            changes["provider_amounts_fixed"] += 1
            log.warn("repair", "billed_amount_fixed", order=order["order_id"], provider_order=theirs["id"],
                     was_cents=theirs["amount_cents"], now_cents=want)

        stored_lines = [(line["sku"], line["quantity"], to_cents(line["unit_price"]), to_cents(line["line_total"]))
                        for line in order["lines"]]
        new_lines = [(line["sku"], line["quantity"], to_cents(line["unit_price"]), to_cents(line["line_total"]))
                     for line in priced["lines"]]
        prices_differ = stored_lines != new_lines or to_cents(order["total"]) != want
        charged_differs = to_cents(order["charged"]) != billed
        if prices_differ or charged_differs:
            write_prices(order["order_id"], priced, billed, rewrite_lines=stored_lines != new_lines)
        if prices_differ:
            changes["orders_repriced"] += 1
            log.warn("repair", "repriced", order=order["order_id"], was_cents=to_cents(order["total"]), now_cents=want)
        if charged_differs:
            changes["charged_fixed"] += 1


def write_prices(order_id: int, priced: dict[str, Any], billed_cents: int, rewrite_lines: bool) -> None:
    connection = db.connect()
    with connection:  # one transaction: commits at the end of the block, rolls back if anything fails
        connection.execute("UPDATE orders SET total = ?, charged = ? WHERE id = ?",
                           (priced["total"], to_money(billed_cents), order_id))
        if rewrite_lines:
            connection.execute("DELETE FROM order_lines WHERE order_id = ?", (order_id,))
            for line in priced["lines"]:
                connection.execute(
                    "INSERT INTO order_lines (order_id, sku, quantity, unit_price, line_total) VALUES (?, ?, ?, ?, ?)",
                    (order_id, line["sku"], line["quantity"], line["unit_price"], line["line_total"]))
        else:
            for line in priced["lines"]:
                connection.execute("UPDATE order_lines SET unit_price = ?, line_total = ? WHERE order_id = ? AND sku = ?",
                                   (line["unit_price"], line["line_total"], order_id, line["sku"]))
    connection.close()


# --- Step 5: stock holds -------------------------------------------------------------------------

def release_holds(changes: Counter) -> None:
    for hold in call(provider.list_holds).body["holds"]:
        call(provider.release, hold["reference"])
        changes["holds_released"] += 1
        log.warn("repair", "hold_released", reference=hold["reference"],
                 items=",".join("%s:%d" % (item["sku"], item["quantity"]) for item in hold["items"]))


# --- Step 6: shop credit ----------------------------------------------------------------------------

def clamp_credit(changes: Counter) -> None:
    connection = db.connect()
    rows = connection.execute("SELECT customer_id, SUM(amount) FROM credits GROUP BY customer_id").fetchall()
    connection.close()
    for customer_id, total in rows:
        excess_cents = round(total * 100) - db.MAX_CREDIT_CENTS
        if excess_cents > 0:  # a row we add ourselves, so what support gave stays visible
            db.add_credit(customer_id, -excess_cents / 100, "Correction: credit above the 25.00 limit")
            changes["credit_clamped"] += 1
            log.warn("repair", "credit_clamped", customer=customer_id, removed_cents=excess_cents)


# --- The rules, checked again ------------------------------------------------------------------------

def find_problems() -> list[str]:
    """Every rule from the README that does not hold right now. An empty list means all is well."""
    problems: list[str] = []
    orders = load_orders()
    at_provider = provider_orders()
    confirmed = [order for order in orders if order["status"] == "confirmed"]

    for key, count in Counter((o["customer_id"], o["request_id"]) for o in confirmed).items():
        if count > 1:
            problems.append("purchase %s has %d confirmed orders" % (key, count))

    owners = Counter(order["provider_order_id"] for order in confirmed)
    for order in confirmed:
        label = "order %d" % order["order_id"]
        theirs = at_provider.get(order["provider_order_id"])
        if theirs is None or theirs["status"] != "live":
            problems.append("%s has no live provider order" % label)
            continue
        try:
            want = to_cents(price_cart([{"sku": l["sku"], "quantity": l["quantity"]} for l in order["lines"]])["total"])
        except KeyError as unknown:
            problems.append("%s has a product that is not in the catalog: %s" % (label, unknown))
            continue
        if to_cents(order["total"]) != want:
            problems.append("%s total %s is not the price list's %s" % (label, order["total"], to_money(want)))
        if theirs["amount_cents"] != want:
            problems.append("%s is billed %d cents, should be %d" % (label, theirs["amount_cents"], want))
        if to_cents(order["charged"]) != theirs["amount_cents"]:
            problems.append("%s charged %s is not what the provider billed" % (label, order["charged"]))
        if sorted((i["sku"], i["quantity"]) for i in theirs["items"]) != sorted((l["sku"], l["quantity"]) for l in order["lines"]):
            problems.append("%s has other items at the provider" % label)

    for theirs in at_provider.values():
        if theirs["status"] == "live" and owners[theirs["id"]] != 1:
            problems.append("live provider order %s belongs to %d confirmed orders" % (theirs["id"], owners[theirs["id"]]))
        if theirs["status"] == "cancelled" and theirs["amount_cents"] != 0:
            problems.append("cancelled provider order %s is still billed %d cents" % (theirs["id"], theirs["amount_cents"]))

    for order in orders:
        if order["status"] == "cancelled" and order["charged"] != 0:
            problems.append("cancelled order %d has charged %s" % (order["order_id"], order["charged"]))

    owed: Counter = Counter()
    for order in confirmed:
        try:
            owed[order["customer_id"]] += to_cents(order["total"])
        except KeyError:
            pass
    billed: Counter = Counter()
    for theirs in at_provider.values():
        billed[theirs["customer_id"]] += theirs["amount_cents"]
    for customer in sorted(set(owed) | set(billed)):
        if billed[customer] != owed[customer]:
            problems.append("%s was billed %d cents for orders that cost %d" % (customer, billed[customer], owed[customer]))

    holds = call(provider.list_holds).body["holds"]
    if holds:
        problems.append("%d stock holds are left" % len(holds))

    connection = db.connect()
    for customer_id, total in connection.execute("SELECT customer_id, SUM(amount) FROM credits GROUP BY customer_id"):
        if round(total * 100) > db.MAX_CREDIT_CENTS:
            problems.append("%s holds %.2f of credit" % (customer_id, total))
    connection.close()
    return problems


# --- Putting it together --------------------------------------------------------------------------------

def repair() -> Counter:
    """Run every step. Returns how many of each kind of thing it changed (empty if there was nothing to do)."""
    db.init()  # creates the tables if the file is new
    changes: Counter = Counter()
    settle_purchases(changes)
    settle_provider_orders(changes)
    reprice_orders(changes)
    release_holds(changes)
    clamp_credit(changes)
    return changes


def main() -> int:
    print("Repairing %s and %s (log: %s)" % (config.orders_db(), config.provider_state(), config.service_log()))
    log.info("repair", "start")
    try:
        changes = repair()
        problems = find_problems()
    except RepairError as error:
        log.error("repair", "failed", reason=error)
        print("Repair stopped: %s" % error)
        return 1

    log.info("repair", "done", **dict(changes), problems=len(problems))
    if changes:
        for name, count in sorted(changes.items()):
            print("  %-34s %d" % (name, count))
    else:
        print("Nothing to repair.")
    for problem in problems:
        print("STILL WRONG: %s" % problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())