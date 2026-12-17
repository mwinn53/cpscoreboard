"""What drives the total score (#80) and the order teams worked the images in (#79)."""

import random
from datetime import UTC, datetime, timedelta

import pytest
from test_auth import make_admin, site  # noqa: F401 (fixture)

from app.analysis import round_report, round_summary
from app.analysis_charts import round_charts
from app.analysis_drivers import PLAY_TIME
from app.analysis_order import SEVERAL, order_text, start_text, steps
from app.analysis_stats import kruskal_wallis
from app.analysis_store import EMS, FINAL, LEGACY, AnalysisStore, ImageRow, Sample, TeamRow
from app.store import SnapshotStore

T0 = datetime(2026, 11, 15, 12, tzinfo=UTC)
ITEMS = {"Debian12": 30, "Server2022": 10}       # Debian has the wider spread, so it should separate teams the most
OURS = "19-0005"


def _round(n=60, round_key="r1", start_bonus=0, stray=0, together=False):
    """Random independent results, 3 points an item on Debian and 5 on the server. Even teams start with Debian
    (and find ``start_bonus`` more items there), odd ones with the server; ``stray`` teams also have a third image."""
    rng = random.Random(3)
    teams, images, timeline = [], [], []
    for k in range(n):
        num = f"19-{k:04d}"
        found = {"Debian12": rng.randint(0, 20) + 1 + (start_bonus if k % 2 == 0 else 0),
                 "Server2022": rng.randint(1, 4)}
        points = {"Debian12": found["Debian12"] * 3.0, "Server2022": found["Server2022"] * 5.0}
        teams.append(TeamRow(num, location="GA" if k % 3 else "TX", ccs_score=sum(points.values()), images=2,
                             grp=EMS if num == OURS else "", play_time=3 * 3600 + rng.randint(0, 3600)))
        begin = {"Debian12": 10, "Server2022": 10 if together else 70}
        if k % 2:
            begin = {"Debian12": begin["Server2022"], "Server2022": 10}
        for img, total in ITEMS.items():
            images.append(ImageRow(num, img, found=found[img], remaining=total - found[img], score=points[img]))
            timeline += [(num, img, T0, 0.0), (num, img, T0 + timedelta(minutes=begin[img]), points[img] / 2),
                         (num, img, T0 + timedelta(minutes=200), points[img])]
        if k < stray:
            images.append(ImageRow(num, "Mint21", found=1, remaining=9, score=2.0))
            timeline.append((num, "Mint21", T0 + timedelta(minutes=120), 2.0))
    teams.sort(key=lambda t: -t.score)
    for place, t in enumerate(teams, 1):
        t.place_division = place
    return Sample(season=19, round_key=round_key, division="Middle School", status=FINAL, source=LEGACY,
                  sampled_at=T0, teams=teams, images=images, timeline=timeline)


@pytest.fixture
def analysis():
    store = SnapshotStore("sqlite://")
    yield AnalysisStore(store)
    store.close()


def test_the_model_finds_what_separates_teams(analysis):
    r = round_report(analysis, analysis.save(_round()), "GA")
    d = r.drivers
    assert d.teams == 60 and d.r2 > 0.9
    assert sum(c.share for c in d.components) == pytest.approx(d.r2)
    assert d.components[0].name == "Debian12" and d.lead_sure
    for c in d.components:
        assert c.beta_ci[0] <= c.beta <= c.beta_ci[1]
    time = d.get("time")
    assert time.name == PLAY_TIME and abs(time.beta) < 0.1 and time.share < 0.1      # play time is random here
    assert d.margins[0].image == "Server2022" and d.margins[0].per_item == pytest.approx(5.0)
    debian = d.margins[1]
    assert debian.per_item == pytest.approx(3.0) and debian.points == pytest.approx(3 * debian.items)
    text = r.narrative["drivers"]
    assert text[1].startswith("Debian12 separated teams the most: ")
    assert any("worth the most on Server2022 (≈ 5.0 points each)" in s for s in text)
    assert any(s.startswith("What separated teams the most: Debian12 (") for s in r.narrative["summary"])
    assert set(round_summary(r).drivers) == {"Linux", "Windows Server", PLAY_TIME}


def test_no_model_for_a_small_field_and_images_never_opened_count_as_zero(analysis):
    assert round_report(analysis, analysis.save(_round(n=25)), "GA").drivers is None
    r = round_report(analysis, analysis.save(_round(round_key="r2", stray=6)), "GA")
    assert "Mint21" in [c.name for c in r.drivers.components]
    assert "Mint21" not in [m.image for m in r.drivers.margins]      # most of the field never had it


def test_components_that_rank_teams_identically_share_the_credit(analysis):
    sample = _round()
    score = {t.team_number: t.score for t in sample.teams}
    sample.images = [ImageRow(n, img, found=int(s), remaining=200 - int(s), score=s / 2)
                     for n, s in score.items() for img in ITEMS]
    d = round_report(analysis, analysis.save(sample), "GA").drivers
    a, b = (next(c for c in d.components if c.name == img) for img in ITEMS)
    assert a.share == pytest.approx(b.share) and not d.lead_sure and d.r2 == pytest.approx(1, abs=0.01)


def test_steps_group_images_started_within_one_check():
    assert steps({"a": 30, "b": 0, "c": 5}) == [["b", "c"], ["a"]]
    assert steps({"a": 10, "b": 0, "c": 5}) == [["b", "c"], ["a"]]       # two checks apart: not a chain
    order = steps({"a": 30, "b": 0, "c": 5})
    assert order_text(order) == "b + c → a" and start_text(order) == SEVERAL and start_text([["a"], ["b"]]) == "a"


def test_image_order_against_the_score(analysis):
    r = round_report(analysis, analysis.save(_round(start_bonus=9)), "GA")
    o = r.order
    assert (o.teams, o.timed, o.order_count) == (60, 60, 2)
    by = {g.label: g for g in o.starts}
    assert set(by) == {"Debian12", "Server2022"} and by["Debian12"].share == 0.5
    assert by["Debian12"].score.median > by["Server2022"].score.median and by["Debian12"].top_share > 0.5
    assert o.start_p < 0.05 and 0 < o.start_test.eps2 < 1
    assert [(x.team, x.order) for x in o.ours] == [(OURS, "Server2022 → Debian12")]
    text = r.narrative["order"]
    assert any("differ more than chance would explain" in s for s in text)
    assert text[-1].startswith("This shows what went together, not what caused it")
    assert any(s.startswith("Teams that started with Debian12 scored the highest median") for s in r.narrative["summary"])


def test_image_order_without_a_difference_or_a_history(analysis):
    r = round_report(analysis, analysis.save(_round()), "GA")
    assert r.order.start_p > 0.05 and any("within what chance produces" in s for s in r.narrative["order"])
    assert not any("started with" in s for s in r.narrative["summary"])
    r = round_report(analysis, analysis.save(_round(round_key="r2")), "GA", timeline=False)
    assert r.order is None and r.narrative["order"] == [] and r.drivers is not None
    r = round_report(analysis, analysis.save(_round(round_key="r3", together=True)), "GA")
    assert [g.label for g in r.order.starts] == [SEVERAL] and r.order.start_test is None and r.narrative["order"]


def test_a_stray_image_does_not_shrink_the_comparison(analysis):
    o = round_report(analysis, analysis.save(_round(stray=6)), "GA").order
    assert o.images == ["Debian12", "Server2022"] and o.teams == 60


def test_kruskal_wallis():
    low, high = [1.0, 2, 3, 4, 5], [11.0, 12, 13, 14, 15]
    t = kruskal_wallis([low, high])
    assert (t.n, t.groups) == (10, 2) and t.p < 0.05 and t.eps2 > 0.5
    assert kruskal_wallis([low]) is None and kruskal_wallis([low, high[:4]]) is None
    assert kruskal_wallis([[1.0] * 5, [1.0] * 5]) is None


def test_on_the_report_and_season_pages(site):  # noqa: F811
    admin = make_admin(site)
    analysis = admin.app.state.analysis
    info = analysis.save(_round(start_bonus=9))
    analysis.save(_round(round_key="r2"))
    page = admin.get(f"/analysis/reports/{info.id}").text
    assert 'id="drivers"' in page and "Share of the spread in scores" in page and "What the next items were worth" in page
    assert 'id="order"' in page and "Score by first image" in page and "Full order" not in page   # two images
    charts = round_charts(round_report(analysis, info, "GA"))
    assert 'class="ci"' in charts["drivers"] and "60 teams" not in charts["starts"] and "30 teams" in charts["starts"]
    season = admin.get("/analysis/seasons/19?division=Middle%20School").text
    assert "What separated teams, by round" in season
    assert "Linux separated teams the most in all 2 rounds modeled." in season
