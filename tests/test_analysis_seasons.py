"""Season reports: open until the season ends (automatic), with the admin's override."""

import dataclasses
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote

from test_analysis import T0, _synthetic
from test_auth import make_admin, site  # noqa: F401 (fixture)

from app.analysis_seasons import auto_closed, season_states, set_override
from app.analysis_store import FINAL, LIVE, PRELIMINARY, RoundInfo


def _info(season, round_key="r1", status=PRELIMINARY, source=LIVE, run=None, at=T0):
    return RoundInfo(1, season, round_key, round_key.upper(), "Middle School", status, source, at, 1, 10, (), "",
                     None, run)


def test_a_season_closes_automatically():
    now = T0 + timedelta(days=1)
    assert auto_closed(19, [_info(19)], now) == (False, "the season is under way")
    assert auto_closed(19, [_info(19), _info(20)], now)[0]                           # the next season started
    assert not auto_closed(19, [_info(19, "sf")], now)[0]                            # semifinal still collecting
    assert auto_closed(19, [_info(19, "sf", run=now)], now)[0]                       # ...its report has run
    assert auto_closed(19, [_info(19, "nf", status=FINAL, source="legacy")], now)[0]
    assert auto_closed(19, [_info(19)], T0 + timedelta(days=121))[0]                 # the off-season


def test_the_admin_overrides_a_season(site):  # noqa: F811
    admin = make_admin(site)
    app = admin.app
    board, store = app.state.board, app.state.analysis
    now = datetime.now(UTC)
    store.save(dataclasses.replace(_synthetic(19, "r1"), sampled_at=now))
    store.save(dataclasses.replace(_synthetic(19, "r2", status=PRELIMINARY), sampled_at=now))
    states = season_states(board, store.rounds(), now)
    assert not states[19].closed and states[19].title == "CP-19 Season Report"
    set_override(board, 19, "closed")
    assert season_states(board, store.rounds(), now)[19].closed

    home = admin.get("/analysis?division=Middle+School").text
    assert "CP-19 Season Report" in home and "badge-closed" in home
    assert home.index("Compare two reports") < home.index('href="/analysis/seasons?division=Middle%20School"')

    r = admin.post("/analysis/seasons/19/state", data={"state": "open", "division": "Middle School"},
                   follow_redirects=False)
    assert r.status_code == 303 and "kept open" in unquote(r.headers["location"])
    page = admin.get("/analysis/seasons/19?division=Middle+School").text
    assert "CP-19 Season Report" in page and "Open until the season ends" in page and "Back to automatic" in page
    admin.post("/analysis/seasons/19/state", data={"state": "auto", "division": "Middle School"})
    s = season_states(board, store.rounds(), now)[19]
    assert (s.closed, s.override) == (False, "")
    assert admin.post("/analysis/seasons/19/state", data={"state": "bogus"}).status_code == 400


def test_preliminary_header_is_a_caution_box(site):  # noqa: F811
    admin = make_admin(site)
    a = admin.app.state.analysis
    prelim = a.save(_synthetic(19, "r2", status=PRELIMINARY))
    final = a.save(_synthetic(19, "r1"))
    page = admin.get(f"/analysis/reports/{prelim.id}").text
    assert 'class="caution"' in page and "⚠" in page and "<strong>Preliminary scores</strong>" in page
    assert 'class="caution"' not in admin.get(f"/analysis/reports/{final.id}").text
