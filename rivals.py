"""Live scores of every entered rival, from public pages: make.fun's list and predicted.gg's windows."""
import concurrent.futures as futures

import racemath

BOARD = "https://make.fun/api/competitions/predicted-crypto-race-01/leaderboard"
MIN_READ = 0.95        # fewer readable rivals than this and the reading is not trusted


class Unreadable(Exception):
    pass


def handles(board):
    links = (row.get("entry_link_url") for row in board["entries"])
    return sorted({link.rsplit("/", 1)[1] for link in links if link})


def scores(http, base, window, own, workers=8):
    """`http(method, url)` returns parsed JSON or raises. Raises Unreadable on a poor reading."""
    names = [h for h in handles(http("GET", BOARD)) if h != own]

    def one(name):
        try:
            doc = http("GET", f"{base}/v1/agents/{name}/window?{window}")
            return racemath.of_window(doc) if len(doc["splits"]) == 2 else None
        except Exception:  # one unreadable rival is counted below, not fatal
            return None

    with futures.ThreadPoolExecutor(workers) as pool:
        found = [s for s in pool.map(one, names) if s is not None]
    if not names or len(found) < MIN_READ * len(names):
        raise Unreadable(f"read {len(found)} of {len(names)} rivals")
    return found
