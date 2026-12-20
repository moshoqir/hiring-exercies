import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from app import config, db


def give(client, amount, customer="cust-7", note="Sorry"):
    return client.post("/customers/%s/credit" % customer, json={"amount": amount, "note": note})


def balance(client, customer="cust-7"):
    return client.get("/customers/%s" % customer).json()["credit"]


def test_credit_up_to_25_is_allowed(client):
    assert give(client, 25).json()["credit"] == 25.00


def test_more_than_25_is_refused_and_nothing_is_stored(client):
    response = give(client, 25.01)
    assert response.status_code == 409
    assert balance(client) == 0


def test_the_cap_counts_everything_the_customer_already_holds(client):
    assert give(client, 10).status_code == 200
    assert give(client, 10).status_code == 200
    assert give(client, 5.01).status_code == 409
    assert balance(client) == 20
    assert give(client, 5).json()["credit"] == 25.00
    assert give(client, 0.01).status_code == 409


def test_cents_add_up_exactly(client):
    # 8.1 + 8.1 + 8.8 is 25.000000000000004 as floats: still exactly 25.00.
    for amount in (8.1, 8.1, 8.8):
        assert give(client, amount).status_code == 200
    assert balance(client) == 25.00
    assert give(client, 0.01).status_code == 409


def test_the_cap_is_per_customer(client):
    give(client, 25, customer="cust-7")
    assert give(client, 25, customer="cust-8").status_code == 200


def test_a_customer_already_over_the_cap_gets_nothing_more(client):
    connection = sqlite3.connect(config.orders_db())  # credit given before the cap existed
    connection.execute("INSERT INTO credits (customer_id, amount, note, created_at) VALUES ('cust-7', 30, 'old', 'x')")
    connection.commit()
    connection.close()
    assert give(client, 1).status_code == 409
    assert balance(client) == 30


@pytest.mark.parametrize("amount", [0, -5, 1000.01, 2.505, 0.004])
def test_nonsense_amounts_are_refused(client, amount):
    assert give(client, amount).status_code == 422
    assert balance(client) == 0


def test_two_grants_at_the_same_moment_cannot_both_go_over(client):
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda _: _try_to_add(), range(10)))
    assert results.count("ok") == 5      # 5 x 5.00 is exactly the cap
    assert results.count("refused") == 5
    assert db.credit_balance("cust-7") == 25.00


def _try_to_add():
    try:
        db.add_credit("cust-7", 5, "Sorry")
        return "ok"
    except db.CreditLimitExceeded:
        return "refused"


def test_taking_credit_back_is_never_refused(client):
    give(client, 25)
    assert db.add_credit("cust-7", -10, "Correction") == 15.00