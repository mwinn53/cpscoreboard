"""Our teams and the district's in data sets follow the board settings (app/analysis_groups.py)."""

import dataclasses
from datetime import UTC, datetime

from sqlalchemy import create_engine, text
from test_analysis import T0, _synthetic
from test_auth import make_admin, site  # noqa: F401 (fixture)

from app.analysis_groups import sync_groups
from app.analysis_store import DISTRICT, EMS, LIVE, TeamRow
from app.store import SnapshotStore


def _groups(store, round_id):
    return {t.team_number: (t.name, t.grp) for t in store.teams(round_id)}


def test_watchlist_changes_reach_the_current_seasons_data_sets(site):  # noqa: F811
    admin = make_admin(site)
    board, store = admin.app.state.board, admin.app.state.analysis
    now = datetime.now(UTC)

    def add(season, key, source=LIVE):
        return store.save(dataclasses.replace(_synthetic(season, key), source=source, sampled_at=now)).id
    old, done, r2, legacy = add(18, "r1"), add(19, "r1"), add(19, "r2"), add(19, "r3", "legacy")
    store.run_report(done, now)                                     # a finished round is updated too
    team = "19-0003"
    before = {i: _groups(store, i) for i in (old, legacy)}
    store.set_team_group(r2, "19-0005", EMS, "By hand")

    page = "/analysis/seasons/19?division=Middle+School"
    admin.post("/admin/board/view", data={"watch_school": "EMS"})
    assert f"{team} (EMS)" not in admin.get(page).text
    admin.post("/admin/board/watch", data={"team": team})
    assert f"{team} (EMS)" in admin.get(page).text                  # the cached report is redone
    assert _groups(store, done)[team] == _groups(store, r2)[team] == ("EMS", EMS)
    assert {i: _groups(store, i) for i in (old, legacy)} == before
    assert _groups(store, r2)["19-0005"] == ("By hand", EMS)        # not on the watchlist, but corrected by hand

    revision = store.get(r2).revision
    assert sync_groups(store, board) == 0 and store.get(r2).revision == revision
    admin.post("/admin/board/alias", data={"team": "19-0004", "alias": "GTMS"})
    assert _groups(store, r2)["19-0004"] == ("GTMS", DISTRICT)

    admin.post("/analysis/seasons/19/state", data={"state": "closed"})
    admin.post(f"/admin/board/watch/{team}/remove")                 # off-season clean-up: the report keeps its teams
    assert _groups(store, r2)[team] == ("EMS", EMS)
    admin.post("/analysis/seasons/19/state", data={"state": "open"})
    assert _groups(store, r2)[team] == ("", "")
    assert _groups(store, r2)["19-0005"] == ("By hand", EMS)


def test_startup_catches_up_with_the_watchlist(site):  # noqa: F811
    first = site()
    store, board = first.app.state.analysis, first.app.state.board
    info = store.save(dataclasses.replace(_synthetic(19, "r1"), source=LIVE, sampled_at=datetime.now(UTC)))
    board.add_watch("19-0003")                                      # as if added before this feature existed
    assert _groups(store, info.id)["19-0003"][1] != EMS
    again = site()                                                  # a restart on the same database
    assert _groups(again.app.state.analysis, info.id)["19-0003"][1] == EMS


def test_collecting_a_team_again_keeps_a_hand_correction():
    from app.analysis_store import AnalysisStore
    snap = SnapshotStore("sqlite://")
    store = AnalysisStore(snap)
    row = TeamRow("19-0001", ccs_score=10)
    info = store.save_team(19, "r1", "Middle School", row, [], [], "10", T0)
    store.set_team_group(info.id, "19-0001", EMS, "Ours")
    store.save_team(19, "r1", "Middle School", dataclasses.replace(row, ccs_score=20), [], [], "20", T0)
    (team,) = store.teams(info.id)
    assert (team.ccs_score, team.name, team.grp) == (20, "Ours", EMS)
    snap.close()


def test_0006_keeps_corrections_made_before_they_were_recorded(tmp_path):
    from alembic import command

    from app.schema import _config
    url = f"sqlite:///{(tmp_path / 'groups.sqlite').as_posix()}"
    engine = create_engine(url)
    cfg = _config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0005")
        conn.execute(text("INSERT INTO watch_teams (team_number, position, added_at) "
                          "VALUES ('19-0001', 0, '2026-11-01')"))
        for i, source in ((1, "live"), (2, "legacy")):
            conn.execute(text("INSERT INTO analysis_rounds (id, season, round_key, label, division, status, source, "
                              f"sampled_at) VALUES ({i}, 19, 'r{i}', 'R', 'Middle School', 'final', '{source}', "
                              "'2026-11-01')"))
            conn.execute(text("INSERT INTO analysis_teams (round_id, team_number, grp) VALUES "
                              f"({i}, '19-0001', 'ems'), ({i}, '19-0002', 'ems'), ({i}, '19-0003', '')"))
    engine.dispose()
    store = SnapshotStore(url)
    with store.engine.connect() as conn:
        kept = conn.execute(text("SELECT round_id, team_number FROM analysis_group_overrides")).all()
    assert [tuple(r) for r in kept] == [(1, "19-0002")]
    store.close()
