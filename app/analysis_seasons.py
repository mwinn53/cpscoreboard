"""Whether a season's report is open (still taking rounds) or closed (Analysis tab).

A season is **closed automatically** when any of these is true:

* a later season has a data set in any division (the next season has started);
* one of its Semifinal or National Finals data sets is final (its report has run);
* nothing has been collected into it for ``IDLE_DAYS`` days (the off-season).

The admin can override this per season (close it early, or keep it open); the override
is an app setting (``analysis_seasons``, JSON ``{"19": "open" | "closed"}``), and
**Automatic** clears it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from .analysis_store import RoundInfo
from .board_config import BoardConfig

SEASONS_KEY = "analysis_seasons"
OPEN, CLOSED = "open", "closed"
LAST_ROUNDS = {"sf", "nf"}
IDLE_DAYS = 120


@dataclass(frozen=True)
class SeasonState:
    season: int
    closed: bool
    reason: str          # why, in a few words
    override: str = ""   # "open", "closed" or "" (automatic)

    @property
    def title(self) -> str:
        return f"CP-{self.season} Season Report"


def overrides(board: BoardConfig) -> dict[str, str]:
    try:
        raw = json.loads(board.get_value(SEASONS_KEY) or "{}")
    except ValueError:
        return {}
    return {str(k): v for k, v in raw.items() if v in (OPEN, CLOSED)} if isinstance(raw, dict) else {}


def set_override(board: BoardConfig, season: int, value: str) -> None:
    """Close or open a season by hand; "" goes back to automatic."""
    current = overrides(board)
    if value in (OPEN, CLOSED):
        current[str(season)] = value
    else:
        current.pop(str(season), None)
    board.set_value(SEASONS_KEY, json.dumps(current, sort_keys=True))


def auto_closed(season: int, rounds: list[RoundInfo], now: datetime) -> tuple[bool, str]:
    """The automatic rule, from every division's data sets."""
    if any(r.season > season for r in rounds):
        return True, f"CP-{season + 1} has started"
    mine = [r for r in rounds if r.season == season]
    last = [r for r in mine if r.round_key in LAST_ROUNDS and r.final]
    if last:
        return True, f"the {last[0].label} report has run"
    latest = max((r.sampled_at for r in mine), default=None)
    if latest and now - latest >= timedelta(days=IDLE_DAYS):
        return True, f"nothing collected for {IDLE_DAYS} days"
    return False, "the season is under way"


def season_states(board: BoardConfig, rounds: list[RoundInfo], now: datetime) -> dict[int, SeasonState]:
    """season -> its state, for every season with a data set (``rounds``: all divisions)."""
    over = overrides(board)
    out = {}
    for season in sorted({r.season for r in rounds}):
        closed, reason = auto_closed(season, rounds, now)
        o = over.get(str(season), "")
        if o:
            closed, reason = o == CLOSED, f"{'closed' if o == CLOSED else 'kept open'} by the admin"
        out[season] = SeasonState(season, closed, reason, o)
    return out
