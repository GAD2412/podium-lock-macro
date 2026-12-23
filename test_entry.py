"""python3 -m unittest test_entry"""
import datetime as dt
import json
import math
import os
import tempfile
import unittest
from unittest import mock

import live
import rivals
import scorer
import strategy

UTC = dt.timezone.utc
FIELD = [13.0, 11.9, 9.7, 9.5, 2.0]


class Rules(unittest.TestCase):
    def test_score_matches_the_official_board(self):
        # Mauza on the board, 23 Dec 07:12 UTC: +11.49% then -0.80%, shown as 13.0.
        self.assertAlmostEqual(scorer.mppm([0.1149, -0.0080], strategy.RISK_FREE), 13.0, delta=0.02)
        # Our own final row in race 02: 0% then +8.554297%, shown as 12.3.
        self.assertAlmostEqual(strategy.own_score(0.08554297), 12.3, delta=0.05)

    def test_sells_only_when_ahead_of_third(self):
        need = 9.7 + strategy.MARGIN
        gain = (2 * math.exp(-9 * need / 365) - 1) ** (-1 / 9) - 1
        self.assertFalse(strategy.ahead(gain - 0.001, FIELD))
        self.assertTrue(strategy.ahead(gain + 0.001, FIELD))
        self.assertFalse(strategy.ahead(0.5, FIELD[:2]))  # too few rivals read: never sell on it

    def test_bad_reading_of_rivals_is_refused(self):
        board = {"entries": [{"entry_link_url": f"https://predicted.gg/a/r{i}"} for i in range(10)] + [{"entry_link_url": None}]}
        good = {"splits": [{"return": "0.01", "rf": "0", "close_equity": "1"}] * 2, "gates": {"liquidations": 0}}

        def http(method, url, broken=0):
            if url == rivals.BOARD:
                return board
            if any(f"/r{i}/" in url for i in range(broken)):
                raise OSError("down")
            return good

        self.assertEqual(len(rivals.scores(http, "https://x", "w", own="r3")), 9)
        with self.assertRaises(rivals.Unreadable):
            rivals.scores(lambda m, u: http(m, u, broken=2), "https://x", "w", own=None)


class FakeVenue:
    def __init__(self, clock, cap=1500.0):
        self.clock, self.cap, self.price = clock, cap, 0.0556
        self.cash, self.qty, self.orders, self.sent, self.lose = 100000.0, 0.0, {}, 0, 0

    def get(self, path):
        if path == "/v1/account":
            return {"equity": str(self.cash + self.qty * self.price), "starting_cash": "100000", "cash": str(self.cash),
                    "as_of": self.clock().isoformat()}
        if path == "/v1/positions":
            return {"items": [{"symbol": "STRK-USD", "qty": str(self.qty)}] if self.qty > 0 else []}
        return next(o for o in self.orders.values() if path.endswith(o["id"]))

    def order(self, body):
        self.sent += 1
        key = body["client_order_id"]
        if key not in self.orders:
            assert len(body.get("qty", "0").partition(".")[2]) <= 5, "finer than the venue's step"
            qty = float(body["qty"]) if "qty" in body else float(body["notional"]) / self.price
            order = {"id": f"ord_{len(self.orders)}", "side": body["side"], "status": "filled", "filled_qty": str(qty)}
            if qty * self.price > self.cap:
                order.update(status="rejected", reason="volume_cap", filled_qty="0")
            elif body["side"] == "buy":
                assert qty * self.price * 1.001 <= self.cash + 1e-6, "venue is cash only"
                self.cash -= qty * self.price * 1.001
                self.qty += qty
            else:
                assert qty <= self.qty + 1e-6, "venue has no shorts"
                self.cash += qty * self.price * 0.999
                self.qty = max(0.0, self.qty - qty)
            self.orders[key] = order
        if self.lose:
            self.lose -= 1
            raise live.Unknown("reply lost")
        return {"order": self.orders[key], "receipt": {"body_hash": "x"}}


class LiveBot(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.time = dt.datetime(2026, 12, 23, 7, 30, 3, tzinfo=UTC)
        self.venue = FakeVenue(lambda: self.time)
        self.prices = mock.Mock(bid=lambda c: self.venue.price)
        self.field = mock.Mock(return_value=FIELD)
        quiet = mock.patch("builtins.print")
        quiet.start()
        self.addCleanup(quiet.stop)
        self.bot = self.make()

    def make(self, commit="0123abcd"):
        return live.Bot(self.venue, self.prices, commit, self.folder, field=self.field, now=lambda: self.time, sleep=self.sleep)

    def sleep(self, seconds):
        self.time += dt.timedelta(seconds=seconds)

    def drive(self, minutes):
        until = self.time + dt.timedelta(minutes=minutes)
        while self.time < until and self.bot.step():
            self.sleep(0.5)

    def test_buys_once_then_rests_whatever_the_price_does(self):
        self.drive(30)
        self.assertAlmostEqual(self.venue.qty * 0.0556 / 100000, 0.98, delta=0.004)
        self.assertTrue(all(k.startswith("mf1.0123abcd.") for k in self.venue.orders))
        self.assertGreaterEqual(len(self.venue.orders), 10)
        count = len(self.venue.orders)
        self.venue.price *= 0.85
        self.drive(120)
        self.assertEqual(len(self.venue.orders), count)
        self.field.assert_not_called()

    def test_sells_everything_once_ahead_of_third_and_stays_out(self):
        self.drive(30)
        self.venue.price *= 1.055   # about +5.3%: rivals are read, not enough to sell
        self.drive(20)
        self.assertGreater(self.venue.qty, 0)
        self.field.assert_called()
        self.venue.price *= 1.03
        self.drive(30)
        self.assertLess(self.venue.qty * self.venue.price, 0.01)
        self.assertGreater(self.venue.cash, 107000)
        count = self.venue.sent
        self.venue.price *= 0.5
        self.bot = self.make()      # a restart must not buy back
        self.drive(60)
        self.assertEqual(self.venue.sent, count)

    def test_keeps_holding_when_rivals_cannot_be_read(self):
        self.drive(30)
        self.field.side_effect = rivals.Unreadable("half of them")
        self.venue.price *= 1.2
        self.drive(30)
        self.assertGreater(self.venue.qty, 0)

    def test_lost_reply_never_doubles_an_order(self):
        self.venue.lose = 1
        with self.assertRaises(live.Unknown):
            self.bot.step()
        self.bot = self.make()      # crash and restart from disk
        self.bot.step()
        self.assertEqual((self.venue.sent, len(self.venue.orders)), (2, 1))
        self.assertIsNone(self.bot.state["pending"])

    def test_stop_file_deadline_clock_and_commit(self):
        open(self.bot.stopfile, "w").close()
        self.assertTrue(self.bot.step())
        os.remove(self.bot.stopfile)
        self.venue.clock = lambda: self.time - dt.timedelta(minutes=5)
        with self.assertRaises(live.Unknown):
            self.bot.step()
        self.time = live.END - dt.timedelta(seconds=10)
        self.assertFalse(self.bot.step())
        self.assertEqual(self.venue.sent, 0)
        self.bot.save()
        for bad in ("ffffffff", "not-hex!"):
            with self.assertRaises(ValueError):
                self.make(bad)

    def test_log_is_json_and_holds_no_key(self):
        self.bot.step()
        with open(self.bot.logfile) as f:
            self.assertEqual([json.loads(line)["event"] for line in f][0], "bar")
        self.assertNotIn("authorization", json.dumps(self.bot.state).lower())


if __name__ == "__main__":
    unittest.main()
