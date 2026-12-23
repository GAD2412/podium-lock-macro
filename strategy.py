"""The whole decision: hold one volatile coin, and sell it only once third place is beaten.

Pure functions: no clock and no network. `gain` is equity over starting cash minus one.
"""
import scorer

COIN = "STRK"
GROSS = 0.98           # share of equity put into the coin
LOOK_FROM = 0.04       # below this gain third place is out of reach, so rivals are not even read
MARGIN = 0.5           # score points to be ahead of third place before selling
RISK_FREE = (0.0000586, 0.0000353)


def own_score(gain):
    """The race score if the race ended now: nothing in the first split, `gain` in the second."""
    return scorer.mppm([0.0, gain], RISK_FREE)


def ahead(gain, rivals):
    """True when selling now would beat the third best rival by the margin."""
    if len(rivals) < 3:
        return False
    return own_score(gain) >= sorted(rivals, reverse=True)[2] + MARGIN


def target(locked):
    return {} if locked else {COIN: GROSS}
