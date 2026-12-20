# NOTES

Everything below was checked by running it: 125 tests pass, and `python -m app.repair`
on the week's data fixes it on the first run and changes nothing on the second.

## 1. What was wrong, and what I changed

### What the provider really does (the docs are wrong in four places)

I found these by calling the sandbox, not by reading `docs/provider-api.md`.

| Docs say | The provider does | Consequence |
|---|---|---|
| A call that timed out was not processed. | It **was** processed: the order exists and the customer is billed. `find_order(reference)` returns it. | Every retry with a fresh reference billed the customer again. |
| References are single-use, make a new one each time. | Reusing a reference answers 409 `duplicate_reference` **with the existing order in the body**. | One stable reference per purchase makes retries safe. We take the order from the 409. |
| A hold is removed as soon as its request is answered. | A 422 on line 2 leaves line 1 **held**. The reference is not burned by a 422. | Stock leaked away for good (complaint 5). |
| 429: wait `retry_after`, "per request". | The wait is **global**, and any call made early **restarts** it. | Our 3 retries 50 ms apart kept resetting the 30 s timer (complaint 6). |

Also: `cancel_order` does not give money back, `set_amount(id, 0)` does (documented, but easy to miss), and it
works on cancelled orders too.

### Root causes and fixes, by complaint

| # | Cause | Fix |
|---|---|---|
| 1, 2 Billed twice or four times | Fresh `uuid4` reference on every try, so each timed-out-but-processed try became another bill. | `provider_client.reference_for(customer, request_id)`: one reference per purchase. A 409 returns the order we already created and we adopt it. If we give up after 3 timeouts we cancel and refund that order and answer 503, so nobody is billed for a "failed" purchase. A later retry moves to generation 1, because a cancelled reference cannot be reused. |
| 3 Totals a cent off | Floats everywhere, and `int(total * 100)` truncates (19.99 becomes 1998). Percent deals were applied to the line, not rounded per unit. | `pricing.py` works in integer cents. Percent off rounds one unit half up, then multiplies. `to_cents` uses `round()`. |
| 4 Mug deal | Only one mug could ever be free, taken from one line. | Free units = `mugs // 3`, taken cheapest first across all mug lines. |
| 5 Out of stock | Holds left by refused orders were never released. | `release(reference)` after every 422. |
| 6 Lunchtime outage | 429s were treated as failures and retried within 50 ms. | Global cooldown in `provider_client`. A wait of 2 s or less is slept and carried on (it does not use up a try, at most 5 per request). A longer wait answers 503 at once with `Retry-After` in whole seconds, rounded up. Nothing calls the provider during the wait. |
| 7 Daily report | `orders_on` included cancelled orders. | Confirmed orders only. |

Rules from the README that no complaint named, also fixed:
- Same customer and `request_id` with a different cart now answers 409 (it silently returned the old order). Cart equality ignores order and line splitting, so `A:1 + A:2` equals `A:3`.
- Shop credit is capped at 25.00 (409), counted in cents inside one `BEGIN IMMEDIATE` transaction so two grants cannot both pass the check. Amounts with more than 2 decimals get 422.
- A product's merged quantity above 1,000 gets 422 (a SKU listed twice used to slip past the per-line limit).

### The repair (`app/repair.py`)

It reads `ORDERS_DB`, `PROVIDER_STATE` and `SERVICE_LOG` through `app/config.py`. It never uses order numbers or
the log's contents, only our DB and `provider.list_orders()`. Steps, each idempotent:

1. One purchase, one order: the lowest-numbered order of a (customer, request_id) is real, its repeats are cancelled.
2. Any live provider order that no confirmed order owns is cancelled. A confirmed order whose provider order is missing or cancelled is cancelled on our side.
3. Every cancelled provider order is set to 0, and every cancelled order of ours gets `charged = 0`.
4. Every confirmed order is re-priced from its stored lines. Our lines, total and `charged`, and the provider's amount, are set to the price list.
5. Every stock hold is released.
6. Credit above 25.00 is reduced by a negative adjustment row.

Then `find_problems()` re-checks the README's rules and the command exits 1 if any still fails.

Result on the real week: 57 provider orders cancelled and refunded (54 that no order of ours owned, plus 3 owned by repeats we cancelled),
3 repeat orders cancelled, 204 orders re-priced, 237 provider amounts corrected, 22 holds released, 2 customers' credit clamped.
I priced all 434 remaining confirmed orders independently with `Decimal` and found no difference.
After the repair the report for 3 Nov shows 71 orders and 1,428.03 (74 minus the 3 cancelled ones).

## 2. Decisions and why

- **Re-price upward, to the price list.** The README says the price list also applies to existing orders and that the provider's 19.98 for a 19.99 kettle is wrong, so the repair does not only fix our own rows: it also raises what the provider bills. 185 orders go up by at most 4 cents each (2.48 in total), and 19 mug-deal orders go down (135.00 in total, refunded). I followed the rule as written (see section 3 for the business question).
- **Credit claw-back as negative rows.** `cust-0114` and `cust-0128` held 30.00 and 40.00. The repair adds a row of -5.00 and -15.00 (note: "Correction: credit above the 25.00 limit"). Nothing is deleted, so what support granted stays visible and the balance is auditable. The service's own API still refuses negative amounts. `db.add_credit` accepts them only so the repair can use it, and never refuses a reduction.
- **Cancel the repeats of a cancelled purchase.** If the real order of a purchase was cancelled by the customer, its confirmed repeats are cancelled too. Otherwise the customer cancels once and is still billed for the repeat.
- **A confirmed order that lost its provider order is cancelled.** It cannot ship, and it is the only way "one live provider order per confirmed order" can hold.
- **Give up after 3 timeouts by cancelling and refunding, not by returning 201.** The provider usually has the order by then, so returning 201 would be kinder to the customer. I kept the README's "try 3 times, then 503" and made it safe (nobody billed for a failed purchase).
- **No log parsing in the repair.** The log was only going to tell a duplicate from a stray, and both get the same treatment. Matching "the request line before" would also break if requests interleave, which a second week of data may well do. The repair writes to the log (an audit trail) but never reads it.
- **Release every hold.** With the service stopped during the repair, no hold can be legitimate. This is stated in the module docstring.
- **Integer cents, not `Decimal`.** Simpler for a shop with one currency and four deal types. Half-up is `(cents * (100 - p) + 50) // 100`. Floats appear only at the API edge and in SQLite's REAL columns, and `to_cents` uses `round()`.
- **A stable per-purchase reference instead of a lookup before every create.** It also makes a crash between "provider answered" and "we saved the order" recoverable: the next request adopts the existing provider order.

## 3. What I still worry about, and what I left

**Left on purpose (the stretch item)**
- **Two identical requests at the same moment can still create two DB rows.** Both adopt the same provider order, so nobody is billed twice, but our DB would hold two confirmed orders for one purchase. The data shows this already happened three times (orders 1022/1023, 1277/1278, 1357/1358, created in the same second), and the repair cleans it up. The service does not yet prevent it. Fix: a unique index on (customer_id, request_id), with the insert handling the conflict by returning the existing order, plus a per-key lock around the provider call. A unique index cannot be added to a database that still holds duplicates, so it would go in after the repair.

**Known weak spots**
- **The repair is not one transaction across the DB and the provider.** There is no way to make it atomic. Instead each step reads the current state and does only what is still wrong, with the provider changed before our DB. If it dies half-way, the next run finishes the job. I tested the second run being a no-op, but not killing the process mid-run.
- **Credit refusals are not logged.** A grant refused by the 25.00 cap answers 409 but writes nothing to the `credit` area of the service log, so support cannot see refusals there. Cheap to add.
- **`orders.cancel_order` still ignores the provider's reply codes.** If `cancel_order` works and `set_amount(0)` fails, the order stays billed. The repair would catch that (step 3), but the service does not retry it.
- **The cooldown lives in one process.** With several uvicorn workers each would keep its own wait and could still call the provider early. One worker is fine.
- **The cooldown uses `clock.now()`**, which tests can fake, not a monotonic clock. A wall-clock jump during a 30 s wait could confuse it.
- **Run the repair with the service stopped.** Because it releases all holds, running it against a live service could release a hold that is legitimately in flight.
- **Only a slice of the sandbox's random misbehaviour was explored.** My seeded run showed 429s only. The repair and the client tolerate timeouts and 429s on every call, but I did not run a long seeded soak test.
- **The second week of data is untested.** I tested the same kinds of problems in different orders and with order numbers shifted to 7000, but not that data itself.

**A business call that is not mine to make**
- **Charging a few cents more versus writing them off.** Re-pricing moves money in both directions, and the sizes are very different:
  - **185 orders go up**, by 2.48 in total across all of them and at most 4 cents on any one order. These were under-billed by the truncation and rounding bugs. The repair raises what we record and what the provider bills.
  - **19 orders go down**, by 135.00 in total and up to 17.00 on one order. These are the mug-deal orders, which were over-billed. They are refunded in every option below, because the rule "nobody ends up having paid more than their orders cost" requires it.
  - The open question is only the 185 small increases: bill the price list (what the repair does), keep the lower amount for orders already charged, or write off differences below some threshold. 2.48 is trivial money, but a customer may notice an extra cent on a statement, so finance should choose before the warehouse ships. Changing the repair means skipping the upward case in `reprice_orders` (and the matching check in `find_problems`), plus tests.