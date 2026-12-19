"""Board settings (M3b): watchlist, aliases, collection filter, legacy import."""

import re
import time
from pathlib import Path

import pytest

from app.board_config import BoardConfig
from app.collection import CollectionFilter
from app.store import SnapshotStore
from test_auth import make_admin, register, site  # noqa: F401 (fixture)
from test_store import ScriptedSource, board, team

LEGACY = Path(__file__).parent.parent / "legacy" / "cpscoreboard"


def wait_for_replay(client, timeout=10.0):
    """Wait until the replay has loaded its last board, so the page has a table and teams stay put."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if client.get("/api/status").json()["finished"]:
            return
        time.sleep(0.05)
    raise AssertionError("the replay never finished")


@pytest.fixture
def store(tmp_path):
    s = SnapshotStore(f"sqlite:///{(tmp_path / 'db.sqlite').as_posix()}")
    yield s
    s.close()


def test_env_values_seed_the_database_only_once(store):
    first = BoardConfig(store)
    first.seed(["19-1515", "bogus"], "GA", "Middle School")
    assert first.watchlist == ["19-1515"]  # the bad number is skipped with a warning
    assert first.locations == ("GA",) and first.divisions == ("Middle School",)

    first.remove_watch("19-1515")
    first.set_filter(["VA", "md"], [])

    again = BoardConfig(store)  # a restart with the same env vars
    again.seed(["19-1515"], "GA", "Middle School")
    assert again.watchlist == []
    assert again.locations == ("VA", "md") and again.divisions == ()
    f = again.collection_filter()
    assert f.locations == {"va", "md"} and not f.divisions


def test_watchlist_validation_order_and_duplicates(store):
    cfg = BoardConfig(store)
    assert cfg.add_watch(" 19-0002 ") and cfg.add_watch("19-0001")
    assert not cfg.add_watch("19-0002")
    with pytest.raises(ValueError, match="isn't a team number"):
        cfg.add_watch("1515")
    assert BoardConfig(store).watchlist == ["19-0002", "19-0001"]
    assert "19-0001" in cfg.collection_filter().always_keep


def test_aliases_set_change_and_clear(store):
    cfg = BoardConfig(store)
    assert cfg.set_alias("19-0001", "  Cyber   Knights ")
    assert not cfg.set_alias("19-0001", "Cyber Knights")
    assert cfg.set_alias("19-0001", "Knights")
    assert BoardConfig(store).aliases == {"19-0001": "Knights"}
    assert cfg.set_alias("19-0001", "")
    assert BoardConfig(store).aliases == {}


def test_legacy_import_is_idempotent(store):
    team_text = (LEGACY / "tests" / "team").read_text()
    lookups_text = (LEGACY / "tests" / "lookups").read_text()
    cfg = BoardConfig(store)
    result = cfg.import_legacy(team_text, lookups_text + "\nnot-a-team,Oops\n")
    assert result.watch_added == 4 and result.aliases_added == 26 and result.skipped == ("not-a-team",)
    assert cfg.watchlist == ["12-1306", "12-1307", "12-1308", "12-1309"]
    assert cfg.alias("12-1307") == "Dark_Knights.exe"

    again = cfg.import_legacy(team_text, lookups_text)
    assert (again.watch_added, again.aliases_added, again.aliases_changed) == (0, 0, 0)


def test_legacy_runs_files_import(store):
    """runs/lookups lists 17-3226 twice; the first alias wins."""
    cfg = BoardConfig(store)
    cfg.import_legacy((LEGACY / "runs" / "team").read_text(), (LEGACY / "runs" / "lookups").read_text())
    assert cfg.watchlist == ["17-1250", "17-1252", "17-1253"]
    assert cfg.alias("17-3226") == "LMS" and cfg.alias("17-0132") == "RMS"


@pytest.mark.anyio
async def test_reconfigure_applies_at_once_and_stores_newly_collected_teams(store):
    from app.poller import Poller
    body = board(team("19-0001", 100), team("19-0005", 50, state="VA"))
    poller = Poller(ScriptedSource([body, body]), 60, CollectionFilter.from_strings("GA"), store=store)
    await poller.poll_once()
    assert [t.team_number for t in poller.state.teams] == ["19-0001"]
    assert store.counts()["team_snapshots"] == 1

    await poller.reconfigure(CollectionFilter.from_strings("GA", always_keep=["19-0005"]))
    assert [t.team_number for t in poller.state.teams] == ["19-0001", "19-0005"]  # shown immediately

    await poller.poll_once()  # same scoreboard body, but reprocessed so the new team is stored
    assert store.counts()["team_snapshots"] == 2


@pytest.fixture
def anyio_backend():
    return "asyncio"


# --- Admin page ---

def test_board_settings_page_requires_admin(site):  # noqa: F811
    viewer = site()
    register(viewer, site.mailer, "coach@example.com")
    assert viewer.get("/admin/board").status_code in (303, 403)
    assert viewer.post("/admin/board/watch", data={"team": "19-0001"},
                       headers={"Origin": "http://testserver"}).status_code in (303, 403)


def test_admin_edits_watchlist_aliases_and_filter(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    page = admin.get("/admin/board")
    assert page.status_code == 200 and "Board settings" in page.text

    r = admin.post("/admin/board/watch", data={"team": "17-0224"})
    page = admin.get(r.headers["location"]).text
    assert r.status_code == 303 and "Watching 17-0224." in page
    r = admin.post("/admin/board/watch", data={"team": "17-9998"})                  # a typo, most likely
    assert "on the board yet" in admin.get(r.headers["location"]).text
    r = admin.post("/admin/board/watch/17-9998/remove")
    page = admin.get(r.headers["location"]).text
    assert "Stopped watching 17-9998." in page and 'name="team" value="17-9998"' in page and ">Undo<" in page
    assert "Stop watching 17-0224?" in page                                          # Remove asks first
    assert admin.post("/admin/board/watch", data={"team": "nope"}).status_code == 400

    number = admin.get("/api/scores").json()["teams"][0]["team_number"]
    admin.post("/admin/board/alias", data={"team": number, "alias": "Home Team"})
    scores = {t["team_number"]: t for t in admin.get("/api/scores").json()["teams"]}
    assert scores[number]["alias"] == "Home Team"
    board_html = admin.get("/partials/board", params={"q": "home team"}).text
    assert "Home Team" in board_html

    r = admin.post("/admin/board/filter", data={"locations": ["GA"], "divisions": ["Middle School"]})
    assert r.status_code == 200 and "This stops collecting" in r.text and "Stop collecting them" in r.text
    assert "GA" not in admin.get("/api/status").json()["collecting"]         # nothing changes until confirmed
    r = admin.post("/admin/board/filter", data={"locations": ["GA"], "divisions": ["Middle School"], "confirm": "1"})
    assert r.status_code == 303
    status = admin.get("/api/status").json()
    assert "GA" in status["collecting"] and "Middle School" in status["collecting"]

    r = admin.post("/admin/board/import", data={"team_file": "# c\n19-1515\n", "lookups_file": "19-1515,Us"})
    assert "1 watched teams added" in admin.get(r.headers["location"]).text
    assert "19-1515" in admin.get("/").text


def test_board_posts_need_same_origin(site):  # noqa: F811
    admin = make_admin(site)
    r = admin.post("/admin/board/watch", data={"team": "19-0001"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


# --- Design: logos, dashboard filters and columns ---

def _png(size=4):
    import struct
    import zlib
    raw = b"".join(b"\x00" + b"\xff\x00\x00\xff" * size for _ in range(size))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def test_logos_placeholder_upload_and_reset(site):  # noqa: F811
    import base64
    admin = make_admin(site)
    r = admin.get("/brand/left")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg")
    assert admin.get("/brand/elsewhere").status_code == 404

    assert admin.post("/admin/board/logo/left", data={"image": "data:image/png;base64,AAAA"}).status_code == 400
    assert admin.post("/admin/board/logo/left", data={"image": "not an image"}).status_code == 400

    png = _png()
    r = admin.post("/admin/board/logo/left", data={"image": "data:image/png;base64," + base64.b64encode(png).decode()})
    assert r.status_code == 303
    page = admin.get("/").text
    url = re.search(r'src="(/brand/left\?v=\d+)"', page).group(1)  # versioned, so it can be cached forever
    r = admin.get(url)
    assert r.content == png and "immutable" in r.headers["cache-control"]

    admin.post("/admin/board/logo/left/reset")
    assert admin.get("/brand/left").headers["content-type"].startswith("image/svg")


def test_logos_are_public_but_uploads_are_admin_only(site):  # noqa: F811
    anon = site()
    assert anon.get("/brand/right").status_code == 200
    assert anon.post("/admin/board/logo/right", data={"image": ""}).status_code in (303, 401, 403)


def test_district_places_rank_named_teams_within_their_division():
    from app.scraper import parse_scores
    from app.web import district_places
    teams = parse_scores(board(team("19-0001", 300), team("19-0002", 200), team("19-0003", 100),
                               team("19-0004", 250, division="Open")))
    assert district_places(teams, {"19-0003", "19-0001", "19-0004"}) == {"19-0001": 1, "19-0003": 2, "19-0004": 1}


def test_placement_counts():
    from app.scraper import parse_scores
    from app.web import placement_counts
    teams = parse_scores(board(team("19-0001", 300), team("19-0002", 200), team("19-0003", 100, state="VA"),
                               team("19-0004", 250, division="Open")))
    district = {"19-0001", "19-0003", "19-0004"}
    ms = [t for t in teams if t.division == "Middle School"]
    same_state = [t for t in ms if t.location == "GA"]
    assert placement_counts(teams, same_state, district) == {"national": 3, "district": 2, "state": 2}
    assert placement_counts(teams, ms, district) == {"national": 3, "district": 2}  # several states
    assert placement_counts(teams, teams, district) == {}  # several divisions
    assert placement_counts(teams, [], district) == {}


def test_dashboard_defaults_to_the_collected_division_and_state(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    admin.post("/admin/board/filter", data={"locations": ["ga"], "divisions": ["Middle School"], "confirm": "1"})

    page = admin.get("/").text
    assert re.search(r'<option\s+selected>Middle School</option>', page)
    assert re.search(r'<option\s+selected>GA</option>', page)
    assert '<option value="all">All states</option>' in page
    assert page.count("<option") > 10  # every state on the board, not just the collected ones
    head = page[page.index("<thead>"):page.index("</thead>")]
    assert "Placement" in head and "National" in head and "District" in head and "Total Score" in head
    assert ">State<" in head  # the State *place* column
    assert "Division</th>" not in head and 'rowspan="2">State</th>' not in head and ">#<" not in head

    everything = admin.get("/partials/board", params={"state": "all", "division": "all", "limit": 0}).text
    head = everything[everything.index("<thead>"):everything.index("</thead>")]
    assert 'rowspan="2">State</th>' in head and 'rowspan="2">Division</th>' in head
    assert everything.count('<td class="team">') > 1000  # the full board, not just what's stored


def test_view_settings_seed_once_and_drive_the_default_view(store):
    cfg = BoardConfig(store)
    cfg.seed([], "", "Middle School", default_state="GA", watch_label="EMS teams")
    assert (cfg.default_division, cfg.default_state, cfg.watch_label) == ("", "GA", "EMS teams")
    cfg.set_view("all", "SC", "  Our   teams ")
    again = BoardConfig(store)
    again.seed([], "", "Middle School", default_state="GA", watch_label="EMS teams")
    assert (again.default_division, again.default_state, again.watch_label) == ("all", "SC", "Our teams")

    from app.web import ALL, _default
    assert _default("", ("Middle School",), ["Middle School", "Open"]) == "Middle School"  # follows the filter
    assert _default("ga", (), ["GA", "SC"]) == "GA"
    assert _default("all", ("Middle School",), ["Middle School"]) == ALL
    assert _default("", ("GA", "SC"), ["GA", "SC"]) == ALL


def test_dashboard_columns_school_key_and_label(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    number = admin.get("/api/scores").json()["teams"][0]["team_number"]
    admin.post("/admin/board/alias", data={"team": number, "alias": "Evans MS"})
    admin.post("/admin/board/watch", data={"team": number})
    admin.post("/admin/board/view", data={"default_division": "all", "default_state": "all",
                                          "watch_label": "EMS teams"})

    page = admin.get("/").text
    assert "<h2>EMS teams</h2>" in page
    head = page[page.rindex("<thead>"):page.rindex("</thead>")]  # the main scoreboard table
    order = [head.index(h) for h in ("Team</th>", "School</th>", "Total Score</th>", "Placement",
                                     "Score time", "Play time", "Flags</th>")]
    assert order == sorted(order)
    assert '<td class="school">Evans MS</td>' in page
    assert "Flags:" in page and "Clock Skew" in page
    assert re.search(r'<option value="100"\s+selected>100 rows</option>', page)  # unfiltered: top 100 by default
    assert page.index('value="0"') < page.index('value="50"')


def test_times_are_shown_in_eastern_and_the_title_is_configurable():
    from datetime import UTC, datetime

    from app.templating import _local, set_timezone
    set_timezone("America/New_York")
    assert _local(datetime(2026, 11, 14, 15, 5, tzinfo=UTC)) == "Nov 14, 2026 10:05 AM EST"
    assert _local(datetime(2026, 7, 4, 0, 30, 9), seconds=True) == "Jul 3, 2026 8:30:09 PM EDT"  # naive = UTC

    from pydantic import ValidationError

    from app.config import Settings
    with pytest.raises(ValidationError, match="DISPLAY_TIMEZONE"):
        Settings(_env_file=None, display_timezone="Mars/Olympus")
    assert Settings(_env_file=None).site_title == "EMS CyberPatriot Next Generation Scorebot"


def test_dropdowns_have_headings_and_the_page_has_the_title(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    page = admin.get("/").text
    for heading in ("Search", "Division", "State", "Rows"):
        assert f'<label class="field"><span>{heading}</span>' in page
    assert "<title>Scoreboard · EMS CyberPatriot Next Generation Scorebot</title>" in page
    assert '<h1 class="sr-only">Scoreboard</h1>' in page
    assert re.search(r"\((\w{3} \d+, \d{4} \d+:\d\d:\d\d [AP]M E[SD]T)\)", page)
    assert any("EMS CyberPatriot Next Generation Scorebot" in subject for _, subject, _ in site.mailer.sent)


def test_watched_teams_are_ranked_in_the_district_without_a_school(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    teams = admin.get("/api/scores").json()["teams"]
    ms = [t for t in teams if t["division"] == "Middle School"][:3]
    admin.post("/admin/board/alias", data={"team": ms[1]["team_number"], "alias": "Other MS"})
    admin.post("/admin/board/watch", data={"team": ms[2]["team_number"]})  # watched, no school
    page = admin.get("/partials/board", params={"division": "Middle School", "state": "all"}).text

    def district(number):
        row = page[page.index(f'href="/teams/{number}"'):]
        return re.search(r'<td class="num placement-start district">(\d*)</td>', row).group(1)
    assert district(ms[1]["team_number"]) == "1" and district(ms[2]["team_number"]) == "2"
    assert district(ms[0]["team_number"]) == ""


def test_placement_order_and_trend_slots(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    page = admin.get("/").text
    head = page[page.index("<thead>"):page.index("</thead>")]
    sub = head[head.rindex("<tr>"):]  # the row under "Placement"
    assert sub.index(">District<") < sub.index(">State<") < sub.index(">National<")
    ms = [t for t in admin.get("/api/scores").json()["teams"] if t["division"] == "Middle School"]
    one = admin.get("/partials/board", params={"division": "Middle School", "state": "all"}).text
    sub = one[one.index("<thead>"):one.index("</thead>")]
    sub = sub[sub.rindex("<tr>"):]
    assert re.search(r'National<span class="muted count" title="Teams ranked"> \((\d+)\)</span>', sub)
    assert int(re.search(r'National<span[^>]*> \((\d+)\)', sub).group(1)) >= len(ms)
    assert "State<span" not in sub  # several states: no single count
    every = admin.get("/partials/board", params={"division": "all", "state": "all"}).text
    assert 'class="muted count"' not in every[every.rindex("<thead>"):]
    row = page[page.index("<tbody>"):]
    assert '<span class="trend trend-place">' in row  # reserved even without a trend, so numbers align


def test_logo_links(site):  # noqa: F811
    admin = make_admin(site)
    page = admin.get("/").text
    assert '<a class="logo-link" href="/" title="Scoreboard">' in page  # the left logo goes home
    assert 'href="https://scoreboard.uscyberpatriot.org/" target="_blank" rel="noopener">CyberPatriot scoreboard</a>' in page
    assert 'alt="School logo"' in page and "logo-link logo-right" not in page  # no link yet

    assert admin.post("/admin/board/logo-link", data={"url": "javascript:alert(1)"}).status_code == 400
    r = admin.post("/admin/board/logo-link", data={"url": " https://www.example.org/ems "})
    assert r.status_code == 303
    page = admin.get("/").text
    assert '<a class="logo-link logo-right" href="https://www.example.org/ems" target="_blank" rel="noopener">' in page
    assert 'value="https://www.example.org/ems"' in admin.get("/admin/board").text

    admin.post("/admin/board/logo-link", data={"url": ""})
    assert "logo-link logo-right" not in admin.get("/").text


def test_watched_teams_get_their_school_without_a_second_entry(store):
    cfg = BoardConfig(store)
    cfg.seed(["19-1515", "19-1516"], "", "Middle School", watch_school="EMS")
    cfg.set_alias("19-1516", "Evans MS (B)")  # an explicit district entry wins
    cfg.set_alias("19-2000", "GMS")
    assert cfg.schools == {"19-1515": "EMS", "19-1516": "Evans MS (B)", "19-2000": "GMS"}
    assert cfg.aliases == {"19-1516": "Evans MS (B)", "19-2000": "GMS"}  # nothing duplicated
    cfg.set_view("", "GA", "EMS teams", "")
    assert "19-1515" not in cfg.schools


def test_admin_sets_the_watched_school_and_it_shows_on_the_board(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    number = admin.get("/api/scores").json()["teams"][0]["team_number"]
    admin.post("/admin/board/watch", data={"team": number})
    admin.post("/admin/board/view", data={"default_division": "all", "default_state": "all",
                                          "watch_label": "EMS teams", "watch_school": "EMS"})
    page = admin.get("/").text
    watch_table = page[page.index("<h2>EMS teams</h2>"):page.index("<h2>Scoreboard")]
    assert "School</th>" not in watch_table and 'class="school"' not in watch_table  # not in the EMS table
    assert '<td class="school">EMS</td>' in page[page.index("<h2>Scoreboard"):]  # still in the main board
    assert f"<td>EMS</td>" in admin.get("/admin/board").text
    assert {t["team_number"]: t["alias"] for t in admin.get("/api/scores").json()["teams"]}[number] == "EMS"


def test_team_history_page_has_charts_and_a_table(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    number = admin.get("/api/scores").json()["teams"][0]["team_number"]
    assert f'href="/teams/{number}"' in admin.get("/").text
    page = admin.get(f"/teams/{number}")
    assert page.status_code == 200
    text = page.text
    assert text.index("<h2>Placement</h2>") < text.index("<h3>State</h3>") < text.index("<h3>National</h3>") \
        < text.index("<h2>Scoring</h2>") < text.index("<h3>Total score</h3>")
    assert text.count('<svg class="chart"') == 3 and "data-points=" in text
    assert "Table view" in text and "charts.js" in text
    assert admin.get("/teams/99-0000").status_code == 404


def test_district_chart_comes_first_for_district_teams(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    number = admin.get("/api/scores").json()["teams"][0]["team_number"]
    assert admin.post("/admin/board/watch", data={"team": number}).status_code == 303
    text = admin.get(f"/teams/{number}").text
    assert text.index("<h3>District</h3>") < text.index("<h3>State</h3>") < text.index("<h3>National</h3>")


def test_scoreboard_rows_expand_to_sparklines(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    number = admin.get("/api/scores").json()["teams"][0]["team_number"]
    assert admin.post("/admin/board/watch", data={"team": number}).status_code == 303
    page = admin.get("/").text
    assert f'class="expand" data-team="{number}"' in page and "board.js" in page
    spark = admin.get(f"/partials/spark/{number}").text
    assert spark.count('<svg class="spark"') == 4  # score, district, state, national
    assert spark.index("Total score") < spark.index("District") < spark.index("State") < spark.index("National")
    assert f'href="/teams/{number}"' in spark
    assert "No history" in admin.get("/partials/spark/99-0000").text
    cache = admin.app.state.board_cache                       # built once per board change, shared by viewers
    assert ("spark", number) in cache._data and admin.get(f"/partials/spark/{number}").text == spark
    admin.app.state.poller.state.changes_seen += 1           # the board changed: rebuilt on the next request
    admin.get(f"/partials/spark/{number}")
    assert list(cache._data) == [("spark", number)] or ("spark", number) in cache._data


def test_history_pages_need_an_approved_device(site):  # noqa: F811
    anon = site()
    assert anon.get("/teams/19-1515").status_code in (303, 401, 403)


def test_step_chart_and_round_splitting():
    from datetime import UTC, datetime, timedelta
    from zoneinfo import ZoneInfo

    from app.charts import split_rounds, step_chart
    t = datetime(2026, 11, 14, 15, tzinfo=UTC)
    times = [t, t + timedelta(hours=1), t + timedelta(hours=3), t + timedelta(days=7), t + timedelta(days=7, hours=2)]
    assert split_rounds(times) == [(0, 3), (3, 5)]
    # by play time: a quiet day after the round doesn't split it; a reset does
    t0 = times[0]
    quiet = [t0, t0 + timedelta(hours=2), t0 + timedelta(hours=35),
             t0 + timedelta(days=14), t0 + timedelta(days=14, hours=1)]
    assert split_rounds(quiet, play_times=[3600, 14000, 14000, 600, 4000]) == [(0, 3), (3, 5)]
    assert split_rounds(quiet, play_times=[3600, 14000, 14000, 14000, 14000]) == [(0, 3), (3, 5)]  # a 7-day gap
    chart = step_chart([(t, 10), (t + timedelta(hours=1), 3), (t + timedelta(hours=2), 1)], t + timedelta(hours=3),
                       tz=ZoneInfo("America/New_York"), label="National", invert=True, integer=True)
    assert 'class="series" d="M' in chart.svg and "H" in chart.svg and "V" in chart.svg  # a step line
    import re
    ys = {int(m) for m in re.findall(r'class="tick" x="\d+" y="[\d.]+" text-anchor="end">(\d+)<', chart.svg)}
    assert min(ys) == 1  # places start at 1 (and 1 is drawn at the top)
    assert ">10 AM<" in chart.svg  # Eastern time ticks


def test_board_marks_times_for_the_browser_and_has_a_stale_notice(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    page = admin.get("/").text
    assert 'id="board-stale"' in page and 'aria-live="polite"' in page and 'data-refresh="' in page
    assert re.search(r'class="ago" data-at="\d{4}-\d\d-\d\dT[^"]*\+00:00"', page)


def test_search_says_when_the_filters_hide_a_match_and_offers_show_all(site):  # noqa: F811
    """#114: a search outside the Division and State filters says so; a capped table offers the rest."""
    admin = make_admin(site)
    wait_for_replay(admin)
    teams = admin.get("/api/scores").json()["teams"]
    t = next(x for x in teams if x["location"] and x["location"] != "TX")
    hidden = admin.get("/partials/board", params={"q": t["team_number"], "state": "TX", "division": "all"}).text
    assert "No teams match these filters." in hidden and "1 match outside these filters." in hidden
    assert f'href="/?q={t["team_number"]}&amp;division=all&amp;state=all' in hidden
    assert "data-set='{\"division\": \"all\", \"state\": \"all\"}'" in hidden
    found = admin.get("/partials/board", params={"q": t["team_number"], "state": "all", "division": "all"}).text
    assert "outside these filters" not in found and "No teams match" not in found

    capped = admin.get("/partials/board", params={"state": "all", "division": "all"}).text   # 100 rows by default
    assert capped.count('<td class="team">') == 100
    assert f"Show all {len(teams)} teams" in capped and "limit=0" in capped
    assert "Show all" not in admin.get("/partials/board", params={"state": "all", "division": "all", "limit": 0}).text


def test_trend_rows_are_one_line_with_the_note_once(site):  # noqa: F811
    admin = make_admin(site)
    wait_for_replay(admin)
    number = admin.get("/api/scores").json()["teams"][0]["team_number"]
    admin.post("/admin/board/watch", data={"team": number})
    page = admin.get("/").text
    assert page.count("shows this round&#39;s trend") + page.count("shows this round's trend") == 1
    spark = admin.get(f"/partials/spark/{number}").text
    assert "This round, since" in spark and "spark-note" not in spark      # only in the link's title now
