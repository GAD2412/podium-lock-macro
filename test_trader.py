"""python3 -m unittest test_trader"""
import datetime as dt
import io
import math
import random
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import racemath
import rivals
import strategy
import trader

BOARD = [13.0, 11.9, 9.7, 9.5, 2.0]


class Exchange:
    """A paper venue in memory. `flaky` drops that share of replies, after or before the order took effect."""

    def __init__(self, flaky=0.0):
        self.now = dt.datetime.fromisoformat("2026-12-23T07:30:00Z").timestamp()
        self.price, self.cash, self.coins, self.book, self.rng = 0.0556, 100_000.0, 0.0, {}, random.Random(5)
        self.flaky, self.shown, self.skew = flaky, 20_000.0, 0

    def __call__(self, method, path, order=None):
        if self.rng.random() < self.flaky / 2:
            raise trader.Offline("request lost")
        answer = self.fill(order) if method == "POST" else self.read(path)
        if self.rng.random() < self.flaky / 2:
            raise trader.Offline("reply lost")
        return answer

    def read(self, path):
        if path == "/v1/account":
            stamp = dt.datetime.fromtimestamp(self.now + self.skew, dt.timezone.utc).isoformat()
            return {"cash": self.cash, "equity": self.cash + self.coins * self.price, "starting_cash": 100_000, "as_of": stamp}
        return {"items": [{"symbol": "STRK-USD", "qty": self.coins}] if self.coins else []}

    def fill(self, order):
        name, qty = order["client_order_id"], float(order["qty"])
        if name not in self.book:
            assert qty >= 200 and len(order["qty"].split(".")[1]) == 5, "breaks the venue's lot rules"
            ok = qty <= self.shown * 1.001 or qty * self.price < 100
            if ok:
                sign = 1 if order["side"] == "buy" else -1
                self.cash -= sign * qty * self.price * (1 + sign * 0.001)
                self.coins += sign * qty
                assert self.cash >= 0 and self.coins >= -1e-6, "spent or sold more than it had"
            self.book[name] = {"id": name, "status": "filled" if ok else "rejected", "filled_qty": qty if ok else 0}
        return {"order": self.book[name]}

    def touch(self):
        return {"ask": (self.price, self.shown), "bid": (self.price, self.shown)}

    def nap(self, seconds):
        self.now += seconds


class Trading(unittest.TestCase):
    def setUp(self):
        room = tempfile.TemporaryDirectory()
        self.addCleanup(room.cleanup)
        self.file, self.board, self.reads = Path(room.name) / "journal.jsonl", list(BOARD), 0

    def field(self):
        self.reads += 1
        if not self.board:
            raise rivals.Unreadable("read 3 of 900")
        return self.board

    def start(self, market, commit="0123abcd"):
        return trader.Trader(trader.Journal(self.file), commit, market, market.touch, self.field, lambda: market.now, market.nap)

    def play(self, market, minutes):
        """Run a fresh process for some minutes, as after a restart."""
        bot, end = self.start(market), market.now + 60 * minutes
        with redirect_stdout(io.StringIO()):
            while market.now < end:
                try:
                    market.nap(bot.turn())
                except (trader.Offline, rivals.Unreadable):
                    market.nap(10)

    def test_spends_the_cash_once_and_ignores_a_fall(self):
        m = Exchange()
        self.play(m, 20)
        self.assertLess(m.cash, 2_020)
        self.assertGreaterEqual(len(m.book), 10)
        self.assertTrue(all(name.startswith("mf1.0123abcd.") for name in m.book))
        orders, m.price = len(m.book), m.price * 0.8
        self.play(m, 60)
        self.assertEqual((len(m.book), self.reads), (orders, 0))

    def test_leaves_completely_when_ahead_of_third_and_never_returns(self):
        m = Exchange()
        self.play(m, 20)
        m.price *= 1.055
        self.play(m, 11)
        self.assertGreater(m.coins, 1_000_000)
        self.assertGreater(self.reads, 0)
        m.price *= 1.03
        self.play(m, 20)
        self.assertLess(m.coins, 200)
        self.assertGreater(m.cash, 107_000)
        orders, m.price = len(m.book), m.price / 2
        self.play(m, 30)
        self.assertEqual(len(m.book), orders)

    def test_holds_when_the_field_cannot_be_read(self):
        m = Exchange()
        self.play(m, 20)
        self.board, m.price = [], m.price * 1.3
        self.play(m, 30)
        self.assertGreater(m.coins, 1_000_000)

    def test_lost_messages_and_restarts_never_double_an_order(self):
        m = Exchange(flaky=0.3)
        for _ in range(60):
            self.play(m, 1.5)
        self.assertLess(m.cash, 2_020)      # overspending would have failed inside the exchange
        sent = [x["order"]["client_order_id"] for x in trader.Journal(self.file).lines if x["kind"] == "intent"]
        self.assertEqual(len(sent), len(set(sent)))

    def test_thin_market_is_entered_in_small_orders(self):
        m = Exchange()
        m.shown = 900.0
        self.play(m, 240)
        self.assertLess(m.cash, 2_020)

    def test_refuses_bad_clock_foreign_journal_and_late_orders(self):
        m = Exchange()
        m.skew = 300
        with self.assertRaises(trader.Offline):
            self.start(m).turn()
        self.assertFalse(m.book)
        m.skew = 0
        self.play(m, 1)
        for commit in ("ffffffff", "nothex!!"):
            with self.assertRaises(SystemExit):
                self.start(m, commit)
        orders, m.now = len(m.book), trader.DEADLINE + 1
        with redirect_stdout(io.StringIO()):
            self.start(m).run()
        self.assertEqual(len(m.book), orders)


class Scores(unittest.TestCase):
    def test_official_rows(self):
        self.assertAlmostEqual(racemath.performance([0.1149, -0.0080], strategy.RISK_FREE), 13.0, delta=0.02)
        self.assertAlmostEqual(strategy.own_score(0.08554297), 12.3, delta=0.05)

    def test_third_place_rule(self):
        level = (2 * math.exp(-9 * (9.7 + strategy.MARGIN) / 365) - 1) ** (-1 / 9) - 1
        self.assertEqual([strategy.ahead(level + d, BOARD) for d in (-0.001, 0.001)], [False, True])
        self.assertFalse(strategy.ahead(0.5, BOARD[:2]))

    def test_partial_reading_is_refused(self):
        page = {"entries": [{"entry_link_url": f"https://predicted.gg/a/r{i}"} for i in range(10)] + [{"entry_link_url": None}]}
        fine = {"splits": [{"return": "0.01", "rf": "0", "close_equity": "1"}] * 2, "gates": {"liquidations": 0}}

        def web(down):
            def get(method, url):
                if url != rivals.BOARD and any(f"/r{i}/" in url for i in range(down)):
                    raise OSError
                return page if url == rivals.BOARD else fine
            return get

        self.assertEqual(len(rivals.scores(web(0), "https://x", "w", own="r3")), 9)
        with self.assertRaises(rivals.Unreadable):
            rivals.scores(web(2), "https://x", "w", own=None)


if __name__ == "__main__":
    unittest.main()
