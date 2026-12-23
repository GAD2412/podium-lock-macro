"""Race arithmetic as RULES.txt publishes it: annualised MPPM, risk aversion 10, two 12-hour splits."""
from math import log

GAMMA = 10
FLOOR = -100.0   # published score of a liquidated or wiped-out account


def performance(split_returns, split_riskfree):
    growth = [(1 + r) / (1 + f) for r, f in zip(split_returns, split_riskfree, strict=True)]
    if min(growth) <= 0:
        return FLOOR
    utility = sum(g ** (1 - GAMMA) for g in growth) / len(growth)
    return 365 * log(utility) / (1 - GAMMA)


def of_window(doc):
    """Score of one signed predicted.gg window document."""
    parts = doc["splits"]
    if doc["gates"]["liquidations"] or any(float(p["close_equity"]) <= 0 for p in parts):
        return FLOOR
    return performance([float(p["return"]) for p in parts], [float(p["rf"]) for p in parts])


def problems(doc):
    """Names of the hard gates this window would fail right now."""
    gate = doc["gates"]
    checks = {
        "agent gone": doc["agent"]["status"] == "gone",
        "traded before the race": gate["pre_window_fills"] > 0,
        "non-crypto fills": gate["out_of_class_fills"] > 0,
        "fewer than 10 fills": gate["window_fills"] < 10,
        "under 80% tagged": gate["tagged_orders"] < 0.8 * max(1, gate["orders_accepted"]),
    }
    return [name for name, failed in checks.items() if failed]
