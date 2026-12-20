"""Everything we ask of the fulfilment provider goes through here.

The provider reserves the stock, ships the order and bills the customer the
amount we send. docs/provider-api.md describes its API, but it is out of date.
What the provider really does (found by calling it):

* A create_order that times out HAS usually been processed: the order exists
  and the customer is billed. Retrying with a new reference bills them again.
* So a purchase gets ONE reference, made from (customer, request_id). Sending it
  again answers 409 duplicate_reference with the existing order in the body, and
  we simply take that order.
* An order refused with 422 can leave the lines before the refused one reserved.
  We release them.
* When it says 429 it means "nobody calls me for retry_after seconds". Calling
  early restarts the wait, and the wait applies to every request, not one.
"""

import hashlib
import math
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import provider
from app import clock, config, log
from app.pricing import to_cents

MAX_SHORT_WAIT = 2.0    # seconds: a wait up to this long is waited out, a longer one answers 503
MAX_BUSY_WAITS = 5      # short waits we sit through for one request before giving up
MAX_GENERATIONS = 10    # references we use up for one purchase (see reference_for)


class OutOfStock(Exception):
    pass


class ProviderUnavailable(Exception):
    pass


class ProviderBusy(ProviderUnavailable):
    """The provider asked us to wait. retry_after is in whole seconds, rounded up."""

    def __init__(self, retry_after: int):
        super().__init__("provider busy, retry after %d s" % retry_after)
        self.retry_after = retry_after


class RequestConflict(Exception):
    """This customer already made this request_id at the provider, with a different cart."""


# --- The provider's "please wait" ------------------------------------------------------

_cooldown_lock = threading.Lock()
_blocked_until: datetime | None = None  # nobody may call the provider before this moment


def start_cooldown(seconds: float) -> None:
    """The provider asked us to wait. Never shortens a wait that is already running."""
    global _blocked_until  # `global` is needed to ASSIGN to a module-level variable
    until = clock.now() + timedelta(seconds=seconds)
    with _cooldown_lock:  # a `with` block takes the lock and always lets it go again
        if _blocked_until is None or until > _blocked_until:
            _blocked_until = until


def reset_cooldown() -> None:
    """Forget any wait. Only for tests."""
    global _blocked_until
    with _cooldown_lock:
        _blocked_until = None


def cooldown_remaining() -> float:
    with _cooldown_lock:
        if _blocked_until is None:
            return 0.0
        return (_blocked_until - clock.now()).total_seconds()


def wait_out_cooldown() -> None:
    """Call before every create_order. A short wait is slept, a long one raises ProviderBusy."""
    remaining = cooldown_remaining()
    if remaining <= 0:
        return
    if remaining > MAX_SHORT_WAIT:
        raise ProviderBusy(math.ceil(remaining))
    time.sleep(remaining)


# --- Placing an order -----------------------------------------------------------------

def reference_for(customer_id: str, request_id: str, generation: int = 0) -> str:
    """The provider reference of a purchase: the same customer and request_id always give the same one.

    The length in front keeps ("a:b", "c") apart from ("a", "b:c").
    A reference whose order we had to cancel can never be used again, so a later
    try of the same purchase moves on to generation 1, 2, ...
    """
    key = "%d:%s:%s" % (len(customer_id), customer_id, request_id)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return digest if generation == 0 else "%s-%d" % (digest, generation + 1)


def place_order(customer_id: str, request_id: str, priced: dict[str, Any]) -> dict[str, Any]:
    """Ask the provider to create the order, trying again if it fails. Returns the provider's order."""
    items = [{"sku": line["sku"], "quantity": line["quantity"]} for line in priced["lines"]]
    amount_cents = to_cents(priced["total"])
    generation = 0
    attempts = 0     # tries that failed: timeouts and odd answers
    busy_waits = 0   # "please wait" answers: these are not failures, so they do not use up a try

    while attempts < config.MAX_ATTEMPTS:
        reference = reference_for(customer_id, request_id, generation)
        wait_out_cooldown()
        log.info("provider", "create_order", attempt=attempts + 1, reference=reference,
                 customer=customer_id, request_id=request_id, amount_cents=amount_cents)
        try:
            reply = provider.create_order(reference, customer_id, items, amount_cents,
                                          timeout=config.PROVIDER_TIMEOUT)
        except provider.ProviderTimeout:
            log.warn("provider", "timeout", reference=reference)
            attempts += 1
            time.sleep(config.RETRY_PAUSE)
            continue

        if reply.status == 200:
            log.info("provider", "reply", status=200, provider_order=reply.body["order"]["id"])
            return reply.body["order"]

        if reply.status == 409 and reply.body.get("error") == "duplicate_reference" and reply.body.get("order"):
            existing = reply.body["order"]
            log.info("provider", "reply", status=409, error="duplicate_reference", provider_order=existing["id"])
            if existing["status"] == "live":
                return adopt(existing, items, amount_cents)
            generation += 1  # that order was cancelled and refunded: the reference is used up
            if generation >= MAX_GENERATIONS:
                raise ProviderUnavailable()
            continue

        if reply.status == 422:
            log.info("provider", "reply", status=422, error=reply.body.get("error"), sku=reply.body.get("sku"))
            release(reference)
            if reply.body.get("error") == "insufficient_stock":
                raise OutOfStock(reply.body.get("sku"))
            raise ProviderUnavailable()  # the provider refused the request itself: our bug, not the customer's

        if reply.status == 429:
            retry_after = reply.retry_after or 1.0
            log.warn("provider", "reply", status=429, retry_after=retry_after)
            start_cooldown(retry_after)
            busy_waits += 1
            if busy_waits > MAX_BUSY_WAITS:
                raise ProviderBusy(math.ceil(retry_after))
            continue  # the next round sleeps the wait out, or raises ProviderBusy if it is long

        log.warn("provider", "reply", status=reply.status)
        attempts += 1
        time.sleep(config.RETRY_PAUSE)

    abandon(reference)
    raise ProviderUnavailable()


def adopt(existing: dict[str, Any], items: list[dict[str, Any]], amount_cents: int) -> dict[str, Any]:
    """The provider already has this purchase (an earlier try timed out but was processed). Take it."""
    same_items = sorted((i["sku"], i["quantity"]) for i in existing["items"]) == \
        sorted((i["sku"], i["quantity"]) for i in items)
    if not same_items or existing["amount_cents"] != amount_cents:
        log.warn("provider", "conflict", provider_order=existing["id"])
        raise RequestConflict()
    return existing


def release(reference: str) -> None:
    """Give back the stock held under a reference (a refused order can leave some held)."""
    try:
        reply = provider.release(reference)
        log.info("provider", "release", reference=reference, status=reply.status)
    except provider.ProviderTimeout:
        log.error("provider", "release_failed", reference=reference)


def abandon(reference: str) -> None:
    """We give up on a request, but the provider may have processed it anyway.

    Nobody will get an order for it, so cancel it and give the money back.
    """
    try:
        reply = provider.find_order(reference)
        if reply.status == 200 and reply.body["order"]["status"] == "live":
            log.warn("provider", "abandon", reference=reference, provider_order=reply.body["order"]["id"])
            cancel_and_refund(reply.body["order"]["id"])
    except provider.ProviderTimeout:
        log.error("provider", "abandon_failed", reference=reference)


def cancel_and_refund(provider_order_id):
    """Cancel an order at the provider (the stock goes back) and give the customer their money back."""
    reply = provider.cancel_order(provider_order_id)
    log.info("provider", "cancel_order", provider_order=provider_order_id, status=reply.status)
    reply = provider.set_amount(provider_order_id, 0)
    log.info("provider", "set_amount", provider_order=provider_order_id, amount_cents=0, status=reply.status)


def stock_levels(skus):
    """Units of each product the provider can still sell."""
    return {sku: provider.stock(sku) for sku in skus}