"""Which teams are ours or the district's, kept in step with the board settings (Analysis tab).

Each data set stores its teams' group and name, so old reports keep the teams of their
day. The watchlist and district schools can change after a team was collected, so
``sync_groups`` copies them onto the **current season's** live data sets (including
those whose report has run) at startup and whenever the board settings change.

Left alone: groups a coach corrected by hand (``analysis_group_overrides``), legacy
imports, earlier seasons, and a closed season, so clearing the watchlist in the
off-season doesn't empty last season's reports.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from .analysis_seasons import season_states
from .analysis_store import DISTRICT, EMS, LIVE, AnalysisStore
from .board_config import BoardConfig

log = logging.getLogger(__name__)


def board_groups(board: BoardConfig) -> dict[str, tuple[str, str]]:
    """team -> (name, group) from the watchlist (ours) and the district schools."""
    schools = board.schools
    out = {n: (schools.get(n, ""), DISTRICT) for n in board.aliases}
    for n in board.watchlist:
        out[n] = (schools.get(n, "") or board.watch_school, EMS)
    return out


def sync_groups(store: AnalysisStore, board: BoardConfig, now: datetime | None = None) -> int:
    """Regroup the current season's live data sets from the board settings. Returns rows changed."""
    rounds = store.rounds()
    if not rounds:
        return 0
    season = max(r.season for r in rounds)
    if season_states(board, rounds, now or datetime.now(UTC))[season].closed:
        return 0
    groups = board_groups(board)
    changed = sum(store.sync_groups(r.id, groups) for r in rounds if r.season == season and r.source == LIVE)
    if changed:
        log.info("Regrouped %d team rows in CP-%d's data sets from the board settings", changed, season)
    return changed
