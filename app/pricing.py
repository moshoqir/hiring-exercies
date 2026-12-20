"""Works out what a cart costs, applying the deals in catalog.py.

All the arithmetic is done in whole cents (plain ints), never in floats.
Floats cannot hold most prices exactly (19.99 * 100 is 1998.9999999999998),
which is what made totals and provider amounts drift by a cent. Money only
becomes a float again at the very end, for the API (to_money).
"""

from typing import Any

from app.catalog import DEALS, PRODUCTS, find_deal

Item = dict[str, Any]


def to_cents(amount: float) -> int:
    """19.99 -> 1999. round(), not int(): int() would cut 1998.9999999999998 down to 1998."""
    return round(amount * 100)


def to_money(cents: int) -> float:
    """1999 -> 19.99"""
    return cents / 100


def price_cart(items: list[Item]) -> dict[str, Any]:
    """Price a cart.

    items is a list of {"sku": ..., "quantity": ...}.
    Returns {"lines": [...], "total": ...} with one line per product:
    {"sku", "quantity", "unit_price", "line_total"}.
    """
    quantities = merge_quantities(items)
    unit_cents = {sku: to_cents(PRODUCTS[sku]["price"]) for sku in quantities}
    line_cents = {sku: line_cost(sku, quantity, unit_cents[sku]) for sku, quantity in quantities.items()}

    for deal in DEALS:
        if deal["type"] == "buy_get_free":
            apply_buy_get_free(quantities, unit_cents, line_cents, deal)

    lines = [
        {
            "sku": sku,
            "quantity": quantity,
            "unit_price": to_money(unit_cents[sku]),
            "line_total": to_money(line_cents[sku]),
        }
        for sku, quantity in quantities.items()
    ]
    return {"lines": lines, "total": to_money(sum(line_cents.values()))}


def merge_quantities(items: list[Item]) -> dict[str, int]:
    """Add up the quantity per product, in case a product is listed twice.

    A dict remembers the order its keys were added in, so lines keep the cart's order.
    """
    quantities: dict[str, int] = {}
    for item in items:
        quantities[item["sku"]] = quantities.get(item["sku"], 0) + item["quantity"]
    return quantities


def line_cost(sku: str, quantity: int, unit_cents: int) -> int:
    """What one product's units cost after its own deal (mug deals are applied later)."""
    deal = find_deal(sku)
    if deal is not None and deal["type"] == "percent_off":
        return percent_off(unit_cents, quantity, deal["percent"])
    if deal is not None and deal["type"] == "multi_buy":
        return multi_buy(unit_cents, quantity, deal["quantity"], to_cents(deal["price"]))
    return unit_cents * quantity


def percent_off(unit_cents: int, quantity: int, percent: int) -> int:
    """Discount ONE unit, round to the cent (half a cent up), then multiply.

    (cents * (100 - percent) + 50) // 100 is "round half up" in pure integer maths:
    // is floor division, so adding half of the divisor first rounds .5 upwards.
    """
    unit_after_deal = (unit_cents * (100 - percent) + 50) // 100
    return unit_after_deal * quantity


def multi_buy(unit_cents: int, quantity: int, deal_quantity: int, deal_cents: int) -> int:
    """e.g. 3 for 3.00: full sets cost the deal price, the rest the normal price."""
    sets, left_over = divmod(quantity, deal_quantity)  # divmod(7, 3) == (2, 1)
    return sets * deal_cents + left_over * unit_cents


def apply_buy_get_free(quantities: dict[str, int], unit_cents: dict[str, int],
                       line_cents: dict[str, int], deal: dict[str, Any]) -> None:
    """Mix and match across the deal's products, e.g. buy 2, get 1 free.

    For every (buy + free) units in the whole order, `free` units cost nothing,
    and they are the cheapest units, which can be spread over several lines.
    Changes line_cents in place.
    """
    in_deal = [sku for sku in quantities if sku in deal["skus"]]
    sets = sum(quantities[sku] for sku in in_deal) // (deal["buy"] + deal["free"])
    free_units = sets * deal["free"]

    for sku in sorted(in_deal, key=lambda sku: unit_cents[sku]):  # cheapest product first
        given = min(free_units, quantities[sku])
        line_cents[sku] -= given * unit_cents[sku]
        free_units -= given