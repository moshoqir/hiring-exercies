import provider
from tests.conftest import place


def test_the_same_request_id_with_another_cart_is_refused(client):
    first = place(client, {"KETTLE": 1})
    second = place(client, {"KETTLE": 2})
    assert second.status_code == 409
    assert client.get("/orders/%d" % first.json()["order_id"]).json() == first.json()  # untouched
    assert len(provider.list_orders().body["orders"]) == 1                              # nothing new at the provider


def test_a_different_product_with_the_same_request_id_is_refused(client):
    place(client, {"KETTLE": 1})
    assert place(client, {"TEAPOT": 1}).status_code == 409


def test_the_same_cart_in_another_form_is_the_same_purchase(client):
    first = place(client, {"TEAPOT": 1, "TEA-BLACK": 3})
    cart = [{"sku": "TEA-BLACK", "quantity": 1}, {"sku": "TEAPOT", "quantity": 1}, {"sku": "TEA-BLACK", "quantity": 2}]
    second = client.post("/orders", json={"customer_id": "cust-1", "request_id": "req-1", "items": cart})
    assert second.status_code == 200
    assert second.json()["order_id"] == first.json()["order_id"]


def test_two_customers_may_use_one_request_id_for_different_carts(client):
    place(client, {"KETTLE": 1}, customer_id="cust-1", request_id="abc")
    assert place(client, {"TEAPOT": 2}, customer_id="cust-2", request_id="abc").status_code == 201


def test_a_cancelled_order_is_still_the_answer_to_its_request(client):
    order = place(client, {"KETTLE": 1}).json()
    client.post("/orders/%d/cancel" % order["order_id"])
    again = place(client, {"KETTLE": 1})
    assert again.status_code == 200
    assert again.json()["status"] == "cancelled"