## SEE the pdf file in the repo.
I am working on a 120-minute timed Python coding exercise. Act as my senior pairprogrammer,
not a code-dumping tool.
How I want us to work together:
1. Analyze first, code second: Before writing any implementation code, break
down the requirements, list key edge cases, and flag any ambiguities or
assumptions we need to make.
2. Propose a clean design: Outline a simple, modular structure (files,
classes/functions, data flow) and briefly explain the trade-offs. Wait for my
approval before generating code.
3. Idiomatic, readable Python: I'm a backend/full-stack developer, not primarily a
Python dev, so use clean, standard Python (type hints, clear naming, minimal
unnecessary dependencies) and briefly explain any Python-specific patterns
you use.
4. Build incrementally & test: Implement one logical piece at a time. Include unit
tests (e.g., pytest ) covering both the happy path and edge cases.
5. Be critical: If I suggest something with a flaw or edge case, push back and
explain why.
Opening an uploaded zip file.
I’ll unpack your exercise zip and read through the requirements before we plan anything.
Quick status: I’ve read the README, code, and complaints, and I’m now cross-checking our
DB against the provider export so the analysis rests on the actual data.
I’ve read the README, docs, complaints and all the code, and cross-checked orders.db
against the provider export and the log. No code yet, as agreed. I haven’t called the provider
sandbox yet either, so some points below are hypotheses to probe first.
Ran 5 commands

Updated memory, ran a command

Python timed coding exercise  Share  
12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 1/16
1. What’s actually wrong
# Complaint Root cause (evidence) Fix Repair
1,
2
Charged
2x / 4x
The docs say a timed-out create
was not processed. In the data it
sometimes was. All 54 extra live
provider orders have references
that the log shows as timeouts.
We retry with a fresh uuid4
reference, so each processed
timeout becomes a duplicate
bill. Order 1126 had 3 timeouts,
then a 503, then a user retry: 3
phantom orders plus 1 real one
is 4x.
Deterministic reference
per (customer,
request_id). Before each
attempt, find_order(
reference) .
Cancel the
extra
provider
orders and
refund them.
3 Totals off
by a cent
int(total * 100) truncates
(19.99 becomes 1998). That
accounts for 37 provider
mismatches. Floats also break
the “half a cent rounds up” rule:
4 coffee should be 4 × 6.21 =
24.84, not 24.82.
Integer-cent pricing. Reprice
stored orders,
then
set_amount
at the
provider.
4 Mug deal The code frees at most one mug,
from one line. The rule is units
// 3 free, taken from the
cheapest units across all mug
lines.
Unit-level pricing. Same as #3.
5 “Out of
stock”
There are 22 stuck holds
matching no order and no
timeout. Probably partial
reservations from 422 refusals,
since lines are reserved one by
one. We never call release .
release(reference)
after any refusal.
Release
orphan holds.
6 Lunchtime
failures
We ignore retry_after=30 .
We retry 3 times within 0.05 s
each, then return 503. The log
shows new requests being hit
with 30 s again, so the provider
seems to restart the wait when
we call early.
Global cooldown. A wait
of 2 s or less means sleep
and carry on. A longer
wait means an immediate
503 with Retry-After:
ceil(remaining) .
None.
7 Daily
report
orders_on doesn’t filter on
status.
Count confirmed only. None.
12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 2/16
Problems the complaints don’t name, but the README rules cover:
Idempotency gaps.
The same request with a different cart must return 409, but todayit silently returns the old order. In the data, 3 (customer, request_id) pairs have twoconfirmed orders each: 1022/1023, 1277/1278 and 1357/1358, created in the same second(a race).
Credit cap.
There is no 25.00 check.
cust-0114
holds 30 and
cust-0128
holds 40.Amounts are also floats.
Stray billed orders.
Of the 54 extras, 47 duplicate an order we do have. 7 belong torequests that never produced an order at all, so the customer was billed after seeing a503.
2. Edge cases to test
Pricing:
half-up at x.5 cents (green tea, filters), 3 or 6 mugs of mixed sizes, the sameSKU listed twice, spoons at 3/4/6, quantity 1 and 1000.
Merged quantities:
a SKU listed twice can total more than 1,000.
Timeouts:
timeout that was processed, then retry; all 3 time out; 503 then user retry(must not double-bill).
429:
2 s exactly versus 2.1 s;
Retry-After
rounding (0.4 s becomes 1); requestsarriving during the cooldown must not call the provider.
Partial refusal:
line 1 reserved, line 2 refused, nothing left held.
Credit:
exactly 25.00 is allowed, 25.01 is refused, and two concurrent grants can’t bothsqueak through.
Repair:
run twice with no further change, an already-clean DB, orders alreadycancelled, and no order-number assumptions.
3. Assumptions I’d make (tell me if you disagree)
1.
Stray billed orders (the 7):
cancel at the provider and refund. The customer was told“failed”, so we shouldn’t ship.
2.
Duplicate confirmed orders:
keep the earliest, cancel the later ones and refund (neverdelete).
3.
Repricing:
the order total becomes the price-list total, and
charged
and the provideramount follow it, even upward by a cent or two. Complaint 3 explicitly asks for theprovider’s 19.98 to become 19.99.
4.
Credit over the cap:
add a negative adjustment row (auditable, no deletes) to bring thecustomer to 25.00. This claws back credit support already promised, so I’d flag it in
NOTES.md
.
5.
Orphan matching:
map
reference
to (customer, request_id) from
service.log
, notby guessing from items. Heuristic fallback only if the log lacks the reference.
6.
A 429 of 2 s or less
doesn’t consume one of the 3 attempts, but total waiting is capped.
7.
Merged quantity above 1,000:
refuse with 422.
12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 3/16
4. Proposed design
Integer cents internally, floats only at the API edge. It’s simpler than Decimal here,
and half-up is (c * (100 - p) + 50) // 100 .
Deterministic reference (e.g. a hash of customer and request_id) makes retries safe
even after a crash between “provider created” and “DB saved”. Risk: the provider may
burn a reference on a 422, so I need to probe that.
Cooldown is in-process state behind a lock. It’s fine for one worker, and I’ll note that in
NOTES.md .
Repair order: dedupe requests, then handle strays via the log, then reprice and fix
provider amounts, then release holds, then clamp credit, then verify. Every step is
idempotent. After a cancel_order I also call set_amount(0) , because cancelling
alone doesn’t refund.
5. Probes to run first (about 10 min, in-memory sandbox only)
1. After a processed timeout, does find_order(reference) return the order, and does
reusing the reference give 409?
2. Is a reference burned by a 422?
3. Is the 429 global or per request, and does an early call reset the wait?
4. Does a 422 on line 2 leave line 1 held, and does release restore stock?
5. Do cancel_order , set_amount and release ever time out or 429 under a seed? That
decides how defensive the repair must be.
6. Proposed order (about 90 min of work)
Pricing (complaints 3 and 4) → provider client (1, 2, 5, 6) → report, credit cap and cart-409 (7
and the extras) → repair → NOTES.md → stretch: concurrent identical requests. I’ll give you
complete replacement files per module, each with its tests.
One reminder: the AI-LOG folder must be saved by hand, and this conversation counts.
app/pricing.py # rewrite: integer cents, unit-level mug deal,
half-up via ints
app/provider_client.py # deterministic ref, find-before-create, cooldown,
release on refusal
app/orders.py # cart-mismatch 409, per-key lock (stretch: partial
unique index)
app/db.py # confirmed-only report query, atomic credit cap,
repair helpers
app/main.py # 409 credit/cart, 503 + Retry-After
app/repair.py # small idempotent steps (+ log parser)
tests/ # test_pricing, test_provider_client, test_credit,
test_repair
12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 4/16
If you approve the design and the seven assumptions, or want changes, I’ll start with theprobes.
The solution design looks good. Let's start!
Approved, so I’m starting with the provider probes. They only call the sandbox in memoryand never touch
data/
.
The probes are done. Next I’m reading the current pricing tests and getting a baseline run,so the first piece extends what exists instead of clobbering it.
Pricing is done:
pricing.py
and
test_pricing.py
are complete replacement files, andthe suite is at 56 passed. The probes also settled the open questions about the provider.
Probe results
These are the provider’s real behaviours, and they differ from the docs in four places.
1.
A timed-out create is processed.
This held for a
"timeout"
plan step and for a
"slow"
reply that exceeded my timeout.
find_order(reference)
returned the orderafterwards.
2.
Reusing a reference returns 409
duplicate_reference
with the existing order inthe body.
So the deterministic reference does the whole job. We always call
create_order
with the same reference, and a 409 hands back the order we alreadycreated. No separate
find_order
is needed.
3.
A 422 does not burn the reference
, so the same request can be retried later after arestock. A 422 on line 2 does leave line 1 held (confirmed: 2 kettles stayed held), and
release(reference)
restores the stock. This confirms the cause of complaint 5.
4.
The rate limit is global, and an early call restarts the full wait.
With a 1.0 s wait, a callat 0.5 s was refused and the provider was still refusing at 1.2 s. This explains thelunchtime pile-up: our retries kept resetting the 30 s timer. The cooldown has to live inmodule state.
Two facts for the repair:
cancel_order
leaves the billed amount unchanged. You need
set_amount(id, 0)
afterwards, and that works on cancelled orders.
cancel_order
,
set_amount
,
find_order
and
list_holds
never misbehaved in myseeded run, so the repair can stay simple. I still check every status code.
One caveat: my seeded loop ignored the 429 waits and just hammered the provider, so Ididn’t see seeded timeouts. It doesn’t change the design.
Ran 3 commands

Shared 2 files, ran 3 commands

12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 5/16
One design change from the probes
If a 409 duplicate_reference returns an order whose items or amount differ from what
we just priced, the customer reused a request_id with a different cart after an earlier
failure. I’ll refuse that with 409, same as the cart-mismatch rule, and not adopt the order.
Piece 1: pricing
Integer cents internally. to_cents uses round() , not int() . That one character is
the 1998 bug.
Half-up in pure integers. (cents * (100 - percent) + 50) // 100 . // is floor
division, so adding half the divisor first rounds .5 upward.
Mug deal at the unit level. sum(units) // 3 * 1 free units are taken cheapest-first
across all mug lines. This fixes complaint 4.
Other Python bits. divmod gives sets and remainder in one call, and sorted(...,
key=lambda ...) orders the mug lines. Dicts keep insertion order, so lines stay in cart
order.
Tests. The tests cover each complaint value (coffee ×4 = 24.84, six mediums = 24.00),
the round-trip to_cents(to_money(c)) == c over 200k values, free mugs spread over
several lines, and quantity 1000.
The API shape is unchanged, and catalog.py is untouched.
Next: provider client
I’ll rewrite provider_client.py with the deterministic reference, the 409 reuse, release
after a 422, and the global cooldown, plus Retry-After in main.py . Its tests will simulate
a timeout that was processed, the 429 rules, and partial refusals.
I’ll also fold in the pending decision from assumption 7 there: a merged quantity above
1,000 gets a 422. Say if you’d rather I split that out, or go ahead and I’ll start.

Pricing
Code · PY

Test pricing
Code · PY
Download all
Done! Let's do provider client
Before writing the client I’m probing one thing the design depends on: what the sandbox
does when the same reference times out three times in a row.
Planning a clean-up path for abandoned reservations

12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 6/16
77 passed. A green run proves little unless the tests can fail, so I’m breaking the client inthree ways to check that they catch it.
The provider client is done, with 77 tests passing (56 from before, 21 new). To check thetests can fail, I broke the client three ways (fresh uuid references, no release after a 422,ignoring the cooldown), and each break made a test fail.
Files
Replace these five with the complete versions:
provider_client.py
(the main change)
orders.py
(passes
request_id
, handles the new exceptions)
main.py
tests/conftest.py
tests/test_provider_client.py
(new)
Complaints covered
Complaints 1 and 2 (double billing):
Each purchase has one reference, built from a SHA-256 hash of (customer,request_id). Every retry reuses it, so the provider answers 409 with the order italready has and we adopt that order.
The hash input is length-prefixed, so
("a:b","c")
can’t collide with
("a","b:c")
.
Complaint 5 (stock):
release(reference)
after any 422.
Complaint 6 (lunchtime failures):
The cooldown is global module state.
Every request first calls
wait_out_cooldown()
.
A wait of 2 s or less is slept. A longer one raises
ProviderBusy
, which
main.py
turns into a 503 with
Retry-After: ceil(remaining)
.
429s are not counted as failed tries, but at most 5 short waits are sat through perrequest.
Quantity rule:
a merged quantity above 1,000 now returns 422, as in assumption 7.
Provider billed amount:
it now uses
to_cents(total)
instead of the truncating
int(total*100)
.
Decisions to check
1.
Giving up after 3 timeouts, I cancel and refund the provider’s order and answer 503.
The probe showed the provider has the order by then. Leaving it live would bill acustomer who was told “failed”, which is the 7 strays all over again.
Ran 3 commands

Shared 5 files, ran 2 commands

12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 7/16
The alternative is to return 201, since the order really exists. That is nicer for the
customer, but it breaks the README’s “then answer 503” and the existing
test_the_provider_keeps_timing_out .
A cancelled reference can’t be reused, so a later retry moves to
reference_for(..., generation=1) . That is exactly the “pressed Buy again”
flow, and there is a test for it.
2. A 409 whose order has a different cart or amount raises RequestConflict , which
the API answers with 409. Case: the provider already holds this request_id with
another cart.
3. The cooldown uses clock.now() , not time.monotonic() . The repo says the clock is
injectable for tests. The cost is that a clock jump could confuse it.
Python patterns
global _blocked_until is needed to assign to a module-level variable. Reading
doesn’t need it.
with lock: releases the lock even if an exception is raised.
class ProviderBusy(ProviderUnavailable) keeps old except
ProviderUnavailable code working. In main.py the more specific except must
come first.
The client fixture now resets the cooldown. Without that, a 30 s wait in one test
would make every later test return 503.
Worries (for NOTES.md )
In-process state: with several uvicorn workers each would keep its own cooldown. A
single worker is fine.
cancel_and_refund still ignores reply statuses, and a failure in the middle would
leave the provider cancelled but billed. The repair has to double-check amounts
anyway, so I’ll look at it there.
Race on identical simultaneous requests: both would adopt the same provider order,
but we could still insert two DB rows. No double billing any more, but this is the stretch
item (lock plus unique index).
Next piece
Next is the small DB and API work: the daily report counts confirmed orders only, the credit
cap is enforced atomically (409), and a reused request_id with a different cart gets 409
from our own DB. I’d do these three together, because they all touch db.py , orders.py
and main.py . Go ahead?

Provider client
Code · PY
12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 8/16

Orders
Code · PY

Main
Code · PY

Conftest
Code · PY

Test provider client
Code · PY
Download all
Done!
Let's do the next task!
Three small changes this round: confirmed-only report, atomic credit cap, and cartmismatch
409 from our own DB. First I’m patching db.py , orders.py and main.py .
This piece is done: 99 tests pass (77 before, 22 new). I broke the code three ways to check the
tests catch it (report counting cancelled orders, no write lock on credit, no cart check), and
each break made one of them fail.
Files
Replace db.py , orders.py and main.py with the complete versions, and add the three
new test files: test_daily_report.py , test_credit.py , test_requests.py . orders.py
and main.py also contain last round’s changes, so take these versions over the earlier ones.
What changed
Complaint 7, the daily report: orders_on now filters status = 'confirmed' , so
cancelled orders drop out of orders , revenue and units_sold . A cancel two days
later also removes the order from the day it was placed, because the report asks “what
was really sold”.
Credit cap, 409: add_credit works in whole cents inside an explicit BEGIN
IMMEDIATE transaction.
The write lock makes two grants for one customer take turns instead of both
reading the old balance.
The threaded test fires 10 grants of 5.00 and exactly 5 succeed.
Planning the new test files and the report filter

Shared 6 files, ran 4 commands

12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 9/16
The test also covers the float case: 8.1 + 8.1 + 8.8 sums to 25.000000000000004 as
floats, but is exactly 25.00 in cents.
A customer already over the cap, as the 30 and 40 balances in the data are, gets
nothing more.
Negative amounts bypass the cap. The API still refuses them ( gt=0 ), but the
repair needs this to claw back the overage.
Same request_id with a different cart, 409: same_cart compares {sku:
quantity} dicts. Equal dicts mean the same cart whatever the order or splitting, so
A:1 + A:2 equals A:3 . It reuses the RequestConflict exception from the client
piece. A cancelled order still counts as the answer to its request.
New assumptions to confirm
1. Credit amounts with more than 2 decimals get 422, for example 2.505 or 0.004. The
alternative is silently rounding to the cent, but that hides client bugs with someone’s
money.
2. The cap refuses the whole grant when it would go over, with no partial credit. That
matches the README’s “refused”.
Worries (for NOTES.md )
A grant that fails the cap check isn’t logged in the credit area. Support can’t see
refusals in the service log. Cheap to add if you want it.
Two identical order requests at the same moment can still produce two DB rows
pointing at the same provider order. That is the stretch item.
Next: the repair
The repair is the largest piece, so here is the plan before I code it, since you asked to approve
designs:
1. Read the log and map each reference to its (customer, request_id), using the
request line before the create_order lines.
2. Dedupe confirmed DB orders that share a (customer, request_id): keep the earliest,
cancel and refund the rest.
3. Find provider orders that are live but not linked to any of our confirmed orders (our
54). Cancel and refund them, then set_amount(0) .
4. Reprice every confirmed order from its stored lines with price_cart . Update the
lines, the total and the charged amount, and set_amount at the provider to the exact
cents.
5. Release every hold whose reference has no live order.
6. Clamp credit above 25.00 with a negative adjustment row.
7. Check at the end that the invariants hold, and print what changed.
Every step must be idempotent, and none may depend on order numbers.
Go ahead on that plan?
12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 10/16

Db
Code
·
PY

Orders
Code
·
PY

Main
Code
·
PY

Test daily report
Code
·
PY

Test credit
Code
·
PY

Test requests
Code
·
PY

Download all
Looks good overall, go ahead with
app/repair.py
, with three adjustments:
1.
In Step 3, also check already-cancelled provider orders: if any cancelledprovider order still has
amount_cents > 0
, call
set_amount(id, 0)
so nocustomer is left out of pocket (and ensure
charged = 0
for cancelled DBorders).
2.
Do we actually need Step 1 (log parsing)? Matching "the request line before"could break if requests were interleaved in the hidden test week. If Steps 2–3work directly from the DB +
provider.list_orders()
, let's skip log parsing.
3.
In Step 5, release all lingering holds from
list_holds()
since no requestsare in flight during repair.
Make sure
repair.py
reads
ORDERS_DB
,
PROVIDER_STATE
, and
SERVICE_LOG
via
app/config.py
, and let's test running it twice in a row (verifying the second runis a no-op and all invariants hold).
Before coding, two replies to your adjustments.
Skipping the log: agreed, and it’s better than my plan.
The log was only there to tell aduplicate from a stray, and both get the same treatment (cancel and refund). A live providerorder that no confirmed DB order owns is cancelled, whatever its origin. This also removes
Writing the problem checks for the order records

12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 11/16
the interleaving risk you flagged. The log is then only written to (an audit trail of what therepair did).
Holds:
releasing all of them is right under the stated precondition that the service isstopped during repair, which the README confirms. I’ll document that in the module.
Two corner cases come out of this design that I’d rather handle than ignore:
Canonical order per purchase:
the canonical order for a (customer, request_id) is thelowest-id row, whatever its status. That matches what
find_order
returns today. If it’scancelled, its repeats are cancelled too, otherwise the customer cancels one order andis still billed for the repeat.
Orders that lost their provider order:
a confirmed order whose provider order ismissing or cancelled gets cancelled on our side. Otherwise the “one live provider ordereach” rule can never hold.
Now the code.
Ran 3 commands

continue
The safety check didn’t review that last call, so I’m repeating the identical call once.
All five mutations were caught. The last check runs the real command with default paths(no env vars) on a copy of the project, twice, then uses the API on the repaired data as yourgraders will.
app/repair.py
is done and the full suite passes (125 tests). On the week’s data, the firstrun repairs it and the second run changes nothing: both
data/orders.db
and
data/provider-state.json
come out byte-identical.
The sandbox had been reset since the last round, so I rebuilt the workspace from your zipand the files I’d already delivered. Nothing from earlier changed. I also hadn’t copied thefirst
repair.py
out, so I recreated it. This version includes all three of your adjustments.
Your three adjustments
1.
Already-cancelled provider orders:
Every cancelled provider order with
amount_cents > 0
is set to 0, whether theold service cancelled it or this run did.
Fix combined repair test, add real-week subprocess test, run full suite
Failed

Ran 6 commands

Shared 3 files, ran 2 commands

12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 12/16
charged
is zeroed on every cancelled DB order.
If I disable either behaviour, a test fails.
2.
No log parsing:
The repair works only from the DB and
provider.list_orders()
, and the log isonly written to.
The rule is that a live provider order no confirmed order of ours owns getscancelled and refunded, whatever its origin.
A test builds the same broken world after pushing the order-number sequence to7000, and it still repairs.
3.
Holds:
every hold from
list_holds()
is released. The module docstring says to runthe repair while the service is stopped.
The repair reads
ORDERS_DB
,
PROVIDER_STATE
and
SERVICE_LOG
through
app/config.py
and
app/db.py
, so no paths are hard-coded.
What it did to the real week
Step
Count
Provider orders cancelled andrefunded
57 (the 54 I counted earlier, plus 3 that belong to the repeatsbelow)
Duplicate DB orders cancelled
3 (the same-second races: 1022/1023, 1277/1278, 1357/1358)
Orders repriced
204
Provider amounts fixed
237
Stock holds released
22
Credit clamped to 25.00
2 (
cust-0114
and
cust-0128
)
Pricing check:
I priced all 434 remaining confirmed orders with an independent
Decimal
implementation, and there were no mismatches.
Complaints, through the API after the repair:
Order 1017 is 24.84 and order 1111 is 24.00.
Order 1267 is 19.99 at both our end and the provider’s.
cust-0015
and
cust-0027
are each billed exactly once for what they own.
The report for 3 Nov shows 71 orders and 1,428.03.
A grinder order for
cust-0137
now succeeds (201).
cust-0114
can’t be given even 0.01 more credit (409).
Two decisions to check
A cancelled purchase’s repeats are cancelled too.
If the lowest-numbered order of a(customer, request_id) was cancelled, its confirmed repeats are cancelled as well.
12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 13/16
Otherwise the customer cancels one order and is still billed for its repeat.
A confirmed order whose provider order is missing or cancelled gets cancelled onour side.
This is the only way “one live provider order per confirmed order” can hold.
Worries for
NOTES.md
Repricing upward:
some customers now owe a cent or two more, because the oldtruncation under-billed them. I applied the README rule that the price list is thetruth. Say so in the notes, since someone may prefer to write those cents off.
Credit claw-back:
the credit clamp takes back 5.00 and 15.00 that support alreadypromised. The correction is a separate negative row, so the original grants stay visible.
Stopping part-way:
the repair isn’t one transaction across the provider and the DB. If itdies half-way, it finishes on the next run, because each step re-reads the current state.
Remaining pieces
1.
NOTES.md
(the plan was to write it once the code was done).
2.
The stretch item:
a lock plus a unique index so two identical simultaneous requestscan’t create two DB rows. The repair already cleans up after that case, but the servicedoesn’t prevent it yet.
3.
A final review pass
over the whole diff for anything outside the scope you set.
If time is short,
NOTES.md
should come before the stretch item. Which do you want next?

Repair
Code
·
PY

Test repair
Code
·
PY

Test repair on the real week
Code
·
PY

Download all
Both decisions make sense—let's keep them.
Skip the concurrency stretch item for now and write
NOTES.md
next. Makesure it clearly covers:
1.
What was wrong (including the undocumented provider behaviors wefound) and what we changed.
2.
Key decisions and why (repricing upward to match the price list, creditclaw-back via negative adjustment rows, cancelling repeats of cancelledpurchases, skipping brittle log parsing in repair).
12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 14/16
3.
What we'd still worry about / left for later (simultaneous identical requestscreating duplicate DB rows, repair not being a single atomic transactionacross DB + provider, credit cap refusals not logged, and the business callon charging customers a few extra cents vs. writing them off).
Writing
NOTES.md
now, using the numbers from the real-week run.
NOTES.md
is written and sent. It covers your three points, and every number in it comesfrom the real-week run.
What was wrong:
a table of the four places the provider differs from its docs, then eachcomplaint’s root cause and fix, plus the README rules no complaint named. It alsolists what the repair did on the real week.
Decisions:
the four you named (upward re-pricing, negative credit rows, cancellingrepeats of cancelled purchases, no log parsing). It also records the smaller calls: cancel-and-refund after 3 timeouts instead of returning 201, integer cents, a stable referenceper purchase, and releasing all holds.
Worries:
your four items, plus a few more I found (see the last bullet below).
One correction.
My first draft said the
“extra cents” mostly hit mug-deal orders. When Ichecked the data, that was backwards:
185 orders go up
, by 2.48 in total and at most 4 cents each. These were under-billed.
19 orders go down
, by 135.00 in total and up to 17.00 each. These are the mug-dealorders, and they are refunded whichever option finance picks.
So the open business question is only the small increases, and
NOTES.md
now says so.
Added beyond your list:
The service’s
cancel_order
still ignores the provider’s reply codes.
The cooldown lives in one process.
The repair has to run with the service stopped.
I only explored part of the sandbox’s random misbehaviour.
The second week of data is untested. I tested the same kinds of problems, but not thatdata.
The in-progress notes and a few earlier files are in the sandbox, so
NOTES.md
plus thedelivered
app/
and
tests/
files make up the whole submission.
Three things are left that only you can do:
1.
AI-LOG
folder.
Save this conversation by hand, as the README requires.
Checking figures against the earlier analysis

Shared a file, ran 3 commands

12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 15/16
2.
Final check.
Copy the delivered files into your repo, run
uv sync && uv run pytest
,and expect
125 passed
.
3.
The video.
Record it before the 2 hours run out.
I can do a last review pass over the whole diff for anything outside your scope, or theconcurrency stretch item if time allows. Which would you like?

NOTES
Document
·
MD
Give me the AI-LOG for this conversation please.
12/20/26, 7:58 PM Python timed coding exercise - Claude
https://claude.ai/chat/65c1e969-7348-3a87-92d4-43f842bece00 16/16