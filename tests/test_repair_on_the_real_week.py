"""Runs the real command, twice, on a copy of the week's data (data/original/) in its own process."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ORIGINAL = ROOT / "data" / "original"

pytestmark = pytest.mark.skipif(not ORIGINAL.exists(), reason="data/original/ is not here")


def run(args, env):
    return subprocess.run([sys.executable] + args, cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)


@pytest.fixture(scope="module")
def week(tmp_path_factory):
    folder = tmp_path_factory.mktemp("week")
    for name in ("orders.db", "provider-state.json", "service.log"):
        shutil.copy(ORIGINAL / name, folder / name)
    env = dict(os.environ, ORDERS_DB=str(folder / "orders.db"), PROVIDER_STATE=str(folder / "provider-state.json"),
               SERVICE_LOG=str(folder / "service.log"), PYTHONPATH=str(ROOT))
    first = run(["-m", "app.repair"], env)
    snapshot = {name: (folder / name).read_bytes() for name in ("orders.db", "provider-state.json")}
    second = run(["-m", "app.repair"], env)
    return {"folder": folder, "env": env, "first": first, "second": second, "snapshot": snapshot}


def test_the_first_run_repairs_and_finds_nothing_left_to_complain_about(week):
    assert week["first"].returncode == 0, week["first"].stdout + week["first"].stderr
    assert "STILL WRONG" not in week["first"].stdout
    assert "provider_orders_cancelled" in week["first"].stdout


def test_the_second_run_changes_nothing(week):
    assert week["second"].returncode == 0
    assert "Nothing to repair." in week["second"].stdout
    for name, before in week["snapshot"].items():
        assert (week["folder"] / name).read_bytes() == before


def test_the_complaints_are_put_right(week):
    code = """
import json, sqlite3, provider
import app
from app import reports
c = sqlite3.connect(app.config.orders_db()); c.row_factory = sqlite3.Row
orders = {r["id"]: dict(r) for r in c.execute("select * from orders")}
at = {o["id"]: o for o in provider.list_orders().body["orders"]}
def billed(customer):
    return sum(o["amount_cents"] for o in at.values() if o["customer_id"] == customer)
def owed(customer):
    return round(sum(o["total"] for o in orders.values() if o["customer_id"] == customer and o["status"] == "confirmed") * 100)
print(json.dumps({
    "c1_one_bill": billed("cust-0015") == owed("cust-0015"),
    "c2_one_bill": billed("cust-0027") == owed("cust-0027"),
    "c3_1017": orders[1017]["total"], "c3_1267_provider": at[orders[1267]["provider_order_id"]]["amount_cents"],
    "c4_1111": orders[1111]["total"],
    "c5_holds": provider.list_holds().body["holds"],
    "c7_report": reports.daily("2026-11-03")["orders"],
    "confirmed": sum(o["status"] == "confirmed" for o in orders.values()),
    "live_at_provider": sum(o["status"] == "live" for o in at.values()),
    "credit_over_25": [r[0] for r in c.execute("select customer_id from credits group by 1 having sum(amount) > 25.0001")],
}))
"""
    result = run(["-c", code], week["env"])
    assert result.returncode == 0, result.stderr
    facts = json.loads(result.stdout.strip().splitlines()[-1])
    assert facts["c1_one_bill"] and facts["c2_one_bill"]
    assert facts["c3_1017"] == 24.84
    assert facts["c3_1267_provider"] == 1999
    assert facts["c4_1111"] == 24.0
    assert facts["c5_holds"] == []
    assert facts["c7_report"] == 71   # 74 minus the 3 that were cancelled
    assert facts["confirmed"] == facts["live_at_provider"]
    assert facts["credit_over_25"] == []