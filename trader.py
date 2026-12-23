"""Paper trader for the race. Standard library only.

    CT_API_KEY=... COMMIT=<8 hex> python3 trader.py trade     trade until the race ends
    CT_API_KEY=... python3 trader.py report                   score, gates and account

The journal (journal.jsonl, append-only) is the only state. Every order is written to it as an "intent"
before it is sent and as a "result" once final. After a crash an intent without a result is sent again
under the same id, and the venue answers with the first order, so nothing executes twice.

Phases, all read back from the journal: enter (spend the cash), hold (watch third place), leave (sell all).
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import racemath
import rivals
import strategy

VENUE = "https://api.predicted.gg"   # a paper venue; the program knows no other place to send an order
TICKER = f"https://api.kraken.com/0/public/Ticker?pair={strategy.COIN}USD"
SYMBOL = f"{strategy.COIN}-USD"
START, STOP_AT = "2026-12-22T12:00:00Z", "2026-12-23T12:00:00Z"
WINDOW = f"from={START}&to={STOP_AT}&class=crypto"
DEADLINE = dt.datetime.fromisoformat(STOP_AT).timestamp() - 20
STEP = 100_000                       # the coin trades in units of 1/STEP
MIN_QTY = 200.0                      # and in orders of at least this many coins
SMALLEST, LARGEST = 40.0, 5_000.0    # dollars per order
SETTLED = ("filled", "cancelled", "rejected", "expired")


class Denied(Exception):
    """The server understood the request and said no."""

    def __init__(self, status, text):
        super().__init__(f"{status} {text[:160]}")
        self.status = status


class Offline(Exception):
    """No usable answer; a sent order may or may not exist."""


def call(method, url, payload=None, key=None):
    headers = {"content-type": "application/json", "user-agent": "race-bot"}
    if key:
        headers["authorization"] = f"Bearer {key}"
    raw = None if payload is None else json.dumps(payload).encode()
    wait = 1.0
    for _ in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, raw, headers, method=method), timeout=12) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as problem:
            text = problem.read().decode(errors="replace")
            if problem.code != 429 and problem.code < 500:
                raise Denied(problem.code, text) from None
            wait = max(wait, float(problem.headers.get("Retry-After") or 0))
        except (OSError, ValueError):
            pass
        time.sleep(min(wait, 20))
        wait *= 2
    raise Offline(url.partition("?")[0])


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.lines = [json.loads(x) for x in self.path.read_text().splitlines()] if self.path.exists() else []

    def write(self, kind, **facts):
        line = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "kind": kind, **facts}
        with self.path.open("a") as out:
            out.write(json.dumps(line) + "\n")
            out.flush()
            os.fsync(out.fileno())
        self.lines.append(line)
        print(json.dumps(line), flush=True)

    def has(self, kind):
        return any(x["kind"] == kind for x in self.lines)

    def unanswered(self):
        """The body of an order that was announced but never settled."""
        done = {x["id"] for x in self.lines if x["kind"] == "result"}
        return next((x["order"] for x in self.lines if x["kind"] == "intent" and x["order"]["client_order_id"] not in done), None)

    def next_number(self):
        return 1 + sum(x["kind"] == "intent" for x in self.lines)


class Trader:
    def __init__(self, journal, commit, venue, touch, field, clock=time.time, nap=time.sleep):
        if len(commit) != 8 or set(commit) - set("0123456789abcdef"):
            raise SystemExit("COMMIT must be the first 8 hex digits of the submitted commit")
        for line in journal.lines:
            if line["kind"] == "intent" and line["order"]["client_order_id"].split(".")[1] != commit:
                raise SystemExit("this journal was written under another commit")
        self.journal, self.commit = journal, commit
        self.venue, self.touch, self.field = venue, touch, field   # functions, so tests can stand in for the network
        self.clock, self.nap = clock, nap
        self.appetite = 1.0     # share of the displayed size to take; shrinks when the venue refuses
        self.checked = 0.0

    def account(self):
        book = self.venue("GET", "/v1/account")
        drift = abs(dt.datetime.fromisoformat(book["as_of"]).timestamp() - self.clock())
        if drift > 30:
            raise Offline(f"local clock is {drift:.0f} s off")
        coins = sum(float(p["qty"]) for p in self.venue("GET", "/v1/positions")["items"] if p["symbol"] == SYMBOL)
        return float(book["cash"]), float(book["equity"]) / float(book["starting_cash"]) - 1, float(book["starting_cash"]), coins

    def settle(self, order):
        """Send an announced order, wait for its end state and write that down."""
        name = order["client_order_id"]
        try:
            seen = self.venue("POST", "/v1/orders", order)["order"]
            for _ in range(30):
                if seen["status"] in SETTLED:
                    break
                self.nap(0.4)
                seen = self.venue("GET", f"/v1/orders/{seen['id']}")
                seen = seen.get("order", seen)
            else:
                return      # still open: it stays unanswered and is looked up again on the next turn
        except Denied as no:
            if no.status in (401, 403):
                raise
            seen = {"status": "denied", "reason": str(no)}
        filled = float(seen.get("filled_qty") or 0)
        self.appetite = min(1.0, self.appetite * 1.5) if filled else max(0.1, self.appetite / 2)
        self.journal.write("result", id=name, status=seen["status"], reason=seen.get("reason"), qty=filled,
                           price=seen.get("avg_fill_price"), fees=seen.get("fees"))

    def announce(self, side, coins):
        units = int(coins * STEP)
        order = {"client_order_id": f"mf1.{self.commit}.{self.journal.next_number()}", "symbol": SYMBOL, "asset_class": "crypto",
                 "side": side, "type": "market", "time_in_force": "gtc", "qty": f"{units // STEP}.{units % STEP:05d}"}
        self.journal.write("intent", order=order)
        self.settle(order)

    def bite(self, price, shown):
        """Coins to trade now: what is displayed at the best price, within fixed dollar limits."""
        return max(MIN_QTY, min(LARGEST, max(SMALLEST, shown * price * self.appetite)) / price)

    def enter(self, cash, start):
        spare = cash - strategy.RESERVE * start
        ask, shown = self.touch()["ask"]
        if spare < 1.5 * MIN_QTY * ask:
            self.journal.write("entered", cash=round(cash, 2))
        else:
            self.announce("buy", min(self.bite(ask, shown), spare / ask))

    def leave(self, coins):
        if coins < MIN_QTY:
            return False
        bid, shown = self.touch()["bid"]
        part = self.bite(bid, shown)
        self.announce("sell", coins if coins - part < 2 * MIN_QTY else part)
        return True

    def watch(self, gain):
        """Once per 5 minutes: is third place beaten?"""
        if self.clock() - self.checked < 300:
            return
        self.checked = self.clock()
        third = None
        if gain >= strategy.LOOK_FROM:
            field = self.field()
            third = sorted(field)[-3] if len(field) >= 3 else None
            if strategy.ahead(gain, field):
                self.journal.write("leave", gain=round(gain, 5), third=third)
                return
        self.journal.write("hold", gain=round(gain, 5), score=round(strategy.own_score(gain), 2), third=third)

    def turn(self):
        """One action. Returns the seconds to rest before the next one."""
        waiting = self.journal.unanswered()
        if waiting:
            self.settle(waiting)
            return 1
        cash, gain, start, coins = self.account()
        if self.journal.has("leave"):
            return 1 if self.leave(coins) else 30
        if not self.journal.has("entered"):
            self.enter(cash, start)
            return 1
        self.watch(gain)
        return 15

    def run(self):
        while self.clock() < DEADLINE:
            if self.journal.path.with_name("STOP").exists():
                self.nap(15)
                continue
            try:
                rest = self.turn()
            except (Offline, rivals.Unreadable, KeyError, ValueError) as trouble:
                self.journal.write("trouble", what=f"{type(trouble).__name__}: {trouble}")
                rest = 10
            self.nap(rest)
        self.journal.write("over", orders=self.journal.next_number() - 1)


def kraken_touch():
    row = next(iter(call("GET", TICKER)["result"].values()))
    return {"ask": (float(row["a"][0]), float(row["a"][2])), "bid": (float(row["b"][0]), float(row["b"][2]))}


def report(venue):
    handle = venue("GET", "/v1/me")["agent"]["handle"]
    window, book = venue("GET", f"/v1/agents/{handle}/window?{WINDOW}"), venue("GET", "/v1/account")
    print(json.dumps({"agent": handle, "equity": book["equity"], "cash": book["cash"], "fees": book.get("fees_total"),
                      "score": racemath.of_window(window), "splits": window["splits"], "gates": window["gates"],
                      "problems": racemath.problems(window)}, indent=1))


def main():
    key, verb = os.environ.get("CT_API_KEY", "").strip(), sys.argv[1:]
    if not key or verb not in (["trade"], ["report"]):
        raise SystemExit(__doc__)

    def venue(method, path, payload=None):
        return call(method, VENUE + path, payload, key)

    if verb == ["report"]:
        return report(venue)
    me = venue("GET", "/v1/me")["agent"]["handle"]
    folder = Path(os.environ.get("RUN_DIR", "."))
    Trader(Journal(folder / "journal.jsonl"), os.environ.get("COMMIT", ""), venue, kraken_touch,
           lambda: rivals.scores(call, VENUE, WINDOW, own=me)).run()


if __name__ == "__main__":
    main()
