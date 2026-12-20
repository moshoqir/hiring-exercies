import pytest

from app.pricing import price_cart, to_cents, to_money


def price(client, items):
    cart = [{"sku": sku, "quantity": quantity} for sku, quantity in items.items()]
    response = client.post("/price", json={"items": cart})
    assert response.status_code == 200
    return response.json()


def priced(items):
    """Price a cart given as {"KETTLE": 1, ...} without going through the API."""
    return price_cart([{"sku": sku, "quantity": quantity} for sku, quantity in items.items()])


def total(items):
    return priced(items)["total"]


def line_totals(items):
    return {line["sku"]: line["line_total"] for line in priced(items)["lines"]}


# --- Existing behaviour (through the API) -------------------------------------------

def test_a_single_item_costs_its_price(client):
    assert price(client, {"KETTLE": 1})["total"] == 19.99


def test_items_without_a_deal_add_up(client):
    assert price(client, {"KETTLE": 1, "TEA-BLACK": 2, "GRINDER": 1})["total"] == 62.49


def test_percent_off(client):
    assert price(client, {"TEAPOT": 1})["total"] == 21.60


def test_three_teaspoons_for_three(client):
    assert price(client, {"SPOON": 3})["total"] == 3.00


def test_a_fourth_teaspoon_costs_the_normal_price(client):
    assert price(client, {"SPOON": 4})["total"] == 4.20


def test_buy_two_mugs_get_the_cheapest_free(client):
    priced_cart = price(client, {"MUG-LARGE": 2, "MUG-SMALL": 1})
    assert priced_cart["total"] == 17.00


def test_two_mugs_are_not_enough_for_the_deal(client):
    assert price(client, {"MUG-LARGE": 1, "MUG-MEDIUM": 1})["total"] == 14.50


def test_the_total_is_the_sum_of_the_lines(client):
    priced_cart = price(client, {"KETTLE": 1, "TEAPOT": 2, "SPOON": 5})
    assert priced_cart["total"] == round(sum(line["line_total"] for line in priced_cart["lines"]), 2)


def test_a_product_listed_twice_becomes_one_line(client):
    response = client.post("/price", json={"items": [{"sku": "TEA-BLACK", "quantity": 1},
                                                    {"sku": "TEA-BLACK", "quantity": 2}]})
    assert response.json()["lines"] == [
        {"sku": "TEA-BLACK", "quantity": 3, "unit_price": 3.80, "line_total": 11.40}
    ]


def test_an_unknown_product_is_refused(client):
    response = client.post("/price", json={"items": [{"sku": "SAMOVAR", "quantity": 1}]})
    assert response.status_code == 422


# --- Money in cents ----------------------------------------------------------------

def test_cents_survive_the_trip_to_money_and_back():
    # int(19.99 * 100) is 1998, which is how the provider ended up billing a cent too little.
    assert all(to_cents(to_money(cents)) == cents for cents in range(0, 200_000))


def test_one_kettle_is_exactly_1999_cents():
    assert to_cents(total({"KETTLE": 1})) == 1999


# --- Percent off: round ONE unit half up, then multiply ------------------------------

@pytest.mark.parametrize("sku, quantity, expected", [
    ("TEA-GREEN", 1, 4.01),   # 4.45 less 10% is 4.005, half a cent rounds up
    ("TEA-GREEN", 3, 12.03),  # 3 x 4.01, not 3 x 4.005 rounded
    ("COFFEE", 1, 6.21),      # 6.205 rounds up
    ("COFFEE", 4, 24.84),     # complaint 3: was 24.82
    ("FILTERS", 1, 1.58),     # 1.575 rounds up
    ("FILTERS", 2, 3.16),
    ("TEAPOT", 1, 21.60),
])
def test_percent_off_rounds_the_unit_price_half_up(sku, quantity, expected):
    assert total({sku: quantity}) == expected


# --- 3 for 3.00 ------------------------------------------------------------------------

@pytest.mark.parametrize("quantity, expected", [(1, 1.20), (2, 2.40), (3, 3.00), (4, 4.20), (6, 6.00), (7, 7.20)])
def test_teaspoon_sets(quantity, expected):
    assert total({"SPOON": quantity}) == expected


# --- Buy 2, get 1 free ----------------------------------------------------------------

@pytest.mark.parametrize("items, expected", [
    ({"MUG-MEDIUM": 6}, 24.00),                                # complaint 4: two free, not one
    ({"MUG-MEDIUM": 3}, 12.00),
    ({"MUG-MEDIUM": 4}, 18.00),                                # 4 mugs: still only one free
    ({"MUG-LARGE": 5}, 34.00),
    ({"MUG-SMALL": 7}, 22.50),
    ({"MUG-LARGE": 2, "MUG-MEDIUM": 2, "MUG-SMALL": 2}, 29.00),  # the two cheapest (both small) are free
    ({"MUG-SMALL": 4, "MUG-LARGE": 1}, 22.00),
    ({"MUG-SMALL": 3, "KETTLE": 1}, 28.99),                    # other products do not count as mugs
    ({"MUG-SMALL": 1000}, 3001.50),                            # 333 free
])
def test_every_third_mug_is_free(items, expected):
    assert total(items) == expected


def test_the_free_mugs_can_come_from_several_lines():
    # Six mugs: two free. The cheapest is the single small one, then one of the large ones.
    assert line_totals({"MUG-SMALL": 1, "MUG-LARGE": 5}) == {"MUG-SMALL": 0, "MUG-LARGE": 34.00}


def test_the_free_mugs_are_taken_from_the_cheapest_line_first():
    assert line_totals({"MUG-LARGE": 2, "MUG-MEDIUM": 2, "MUG-SMALL": 2}) == {
        "MUG-LARGE": 17.00, "MUG-MEDIUM": 12.00, "MUG-SMALL": 0,
    }


def test_mugs_listed_on_separate_lines_count_together():
    cart = [{"sku": "MUG-SMALL", "quantity": 1}, {"sku": "MUG-SMALL", "quantity": 2}]
    assert price_cart(cart)["total"] == 9.00


# --- Whole orders ---------------------------------------------------------------------

def test_lines_keep_the_order_of_the_cart():
    assert [line["sku"] for line in priced({"TEAPOT": 1, "KETTLE": 1, "SPOON": 3})["lines"]] == [
        "TEAPOT", "KETTLE", "SPOON"]


def test_the_biggest_orders_are_exact():
    assert total({"KETTLE": 1000}) == 19990.00
    assert total({"COFFEE": 1000}) == 6210.00