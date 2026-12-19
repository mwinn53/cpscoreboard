"""What it takes to advance (app/analysis_advance.py): Middle School, CP-19 rules."""

from datetime import UTC, datetime

import pytest

from app.analysis import round_report
from app.analysis_advance import model
from app.analysis_charts import advance_chart, advance_legend, cutoff_chart, cutoff_legend
from app.analysis_store import EMS, FINAL, LEGACY, AnalysisStore, Sample, TeamRow
from app.store import SnapshotStore
from test_auth import site  # noqa: F401 (fixture)

T0 = datetime(2026, 11, 15, 12, tzinfo=UTC)
MS = "Middle School"
HIGH, LOW = "19-0020", "19-0080"      # our teams: well above and well below the 60% line


def _sample(season, round_key, scores, division=MS):
    """One team per score, by index: 19-0000 … ; every fourth team is in GA, and so are ours."""
    teams = []
    for k, score in enumerate(scores):
        num = f"{season}-{k:04d}"
        ours = num in (HIGH, LOW) and season == 19
        teams.append(TeamRow(num, location="GA" if k % 4 == 0 or ours else "TX", ccs_score=score,
                             grp=EMS if ours else "", images=3, place_division=k + 1))
    return Sample(season=season, round_key=round_key, division=division, status=FINAL, source=LEGACY,
                  sampled_at=T0, teams=teams)


INTRO = [300.0 - 2 * k for k in range(100)]          # 300 … 102


@pytest.fixture
def analysis():
    store = SnapshotStore("sqlite://")
    yield AnalysisStore(store)
    store.close()


def _history(analysis):
    """CP-17: the State Round scored 1.5× Round 2 in the same order, and the last 10 teams didn't come back."""
    analysis.save(_sample(17, "r2", INTRO))
    analysis.save(_sample(17, "state", [1.5 * s if k < 90 else 0.0 for k, s in enumerate(INTRO)]))


def test_the_model_learns_from_past_seasons(analysis):
    _history(analysis)
    m = model(analysis, MS, 19)
    assert m.seasons == [17] and m.pairs == 90 and m.rho == pytest.approx(0.99)
    assert m.ratio == pytest.approx(1.5 * 211 / 201, rel=0.01) and m.played == pytest.approx(0.9)
    assumed = model(analysis, MS, 17)                   # its own season doesn't count
    assert assumed.assumed and assumed.rho == 0.6 and assumed.ratio == 1.0 and assumed.played == 1.0


def test_the_projection_after_the_introductory_round(analysis):
    _history(analysis)
    r = round_report(analysis, analysis.save(_sample(19, "r2", INTRO)), "GA", timeline=False)
    a = r.advance
    assert a.stage == "projection" and a.n == 100 and a.line_rank == 60
    by = {p.team.team_number: p for p in a.projections}
    high, low = by[HIGH], by[LOW]
    assert high.intro == 260 and low.intro == 140
    assert high.semis.median < high.expected and high.semis.chance > 0.8
    assert low.semis.median > low.expected and low.semis.chance < 0.2
    assert high.semis.lo <= high.semis.median <= high.semis.hi
    assert high.award and high.award.median > high.semis.median      # top 3 in GA is the harder line
    n = r.narrative["advance"]
    assert n[0].startswith("Under the CP-19 Rules Book, the top 60% of Middle School teams advance")
    assert n[1].startswith("The projection learns from CP-17 (90 teams in both rounds)")
    assert any(s.startswith(f"{HIGH}, 260 points. The Semifinals: ") and "A top-3 GA award: about" in s
               for s in r.narrative["advance_teams"])
    assert any(s.startswith("State Round points needed for the Semifinals (projected):") for s in r.narrative["summary"])
    chart = advance_chart(r)
    assert "data-projection" in chart and 'class="need s1"' in chart and 'class="need s3"' in chart
    assert "Needed for a top-3 GA award" in advance_legend(r)


def test_without_history_the_projection_says_what_it_assumes(analysis):
    r = round_report(analysis, analysis.save(_sample(19, "r2", INTRO)), "GA", timeline=False)
    assert r.advance.model.assumed
    assert any(s.startswith("No past season in the data has both") for s in r.narrative["advance"])


def test_the_line_with_the_state_round_in(analysis):
    analysis.save(_sample(19, "r2", INTRO))
    r = round_report(analysis, analysis.save(_sample(19, "state", [100.0] * 100)), "GA", timeline=False)
    a = r.advance
    assert a.stage == "state" and a.n == 100 and a.line_rank == 60 and a.cut == 282   # 60th: 182 + 100
    assert a.award_cut == 384                          # GA: 19-0000 400, 19-0004 392, 19-0008 384
    by = {s.team.team_number: s for s in a.standings}
    assert by[HIGH].total == 360 and by[HIGH].margin == 360 - 282 and by[LOW].margin == 240 - 282
    assert by[HIGH].state_place is not None
    n = r.narrative["advance_teams"]
    assert any(s.startswith(f"{LOW}: 240 combined (140 + 100), 42 points below the line") for s in n)
    assert any(s.startswith("Semifinal line 282 combined points:") for s in r.narrative["summary"])


def test_other_divisions_and_old_seasons_are_left_out(analysis):
    old = round_report(analysis, analysis.save(_sample(14, "r2", INTRO)), "GA", timeline=False)
    open_ = round_report(analysis, analysis.save(_sample(19, "r2", INTRO, division="Open")), "GA", timeline=False)
    assert old.advance is None and open_.advance is None


def test_the_national_finals_line_after_the_semifinal(analysis):
    r = round_report(analysis, analysis.save(_sample(19, "sf", INTRO)), "GA", timeline=False)
    a = r.advance
    assert a.stage == "semifinal" and a.line_rank == 3 and a.cut == 296
    assert {s.team.team_number: s.margin for s in a.standings} == {HIGH: 260 - 296, LOW: 140 - 296}
    assert r.narrative["advance"][0].endswith("the third-highest score was 296.")
    assert r.narrative["advance"][1].startswith("Our teams share a school, so only the best of them can advance")


def test_the_report_marks_who_made_the_cutoff(site):  # noqa: F811
    from test_auth import make_admin
    admin = make_admin(site)
    store = admin.app.state.analysis
    store.save(_sample(19, "r2", INTRO))
    info = store.save(_sample(19, "state", [100.0] * 100))
    page = admin.get(f"/analysis/reports/{info.id}").text
    assert ">Semifinals Cutoff (282 points)</th>" in page and "/info.js" in page and ">Points to State Award</th>" in page
    assert '<td class="num made">+78</td>' in page and '<td class="num missed">−42</td>' in page
    assert "To the line" not in page and "To a state award" not in page


def test_the_cutoff_chart_shows_the_whole_field(analysis):
    _history(analysis)
    intro = round_report(analysis, analysis.save(_sample(19, "r2", INTRO)), "GA", timeline=False)
    a = intro.advance
    assert len(a.pool) == 100 and a.hunt and a.hunt[0] < a.hunt[1]
    chances = {d.team.team_number: d.chance for d in a.pool}
    assert chances["19-0000"] > 0.9 and chances["19-0099"] < 0.1          # the top is in, the bottom out
    assert all(a.hunt[0] <= d.value <= a.hunt[1] for d in a.pool if 0.1 <= d.chance <= 0.9)
    chart = cutoff_chart(intro)
    assert 'class="hunt"' in chart and "In the hunt · " in chart and "Likely in" in chart
    assert chart.count("<circle") == 100 and "% chance of the Semifinals" in chart
    state = round_report(analysis, analysis.save(_sample(19, "state", [100.0] * 100)), "GA", timeline=False)
    chart = cutoff_chart(state)
    assert 'class="ref cut"' in chart and "Cutoff: 282 points" in chart and "60 teams proceed to the Semifinals" in chart
    assert "40 teams below" in chart
    assert f"{HIGH}" in chart and "+78 vs the cutoff" in chart and "−42 vs the cutoff" in chart
    semis = round_report(analysis, analysis.save(_sample(19, "sf", INTRO)), "GA", timeline=False)
    assert "3 teams proceed to the National Finals" in cutoff_chart(semis)


def test_the_top_three_in_each_state_after_the_state_round(site):  # noqa: F811
    """AFA State Awards: green on the cutoff chart (ringed in our state), and a collapsed table by state."""
    from test_auth import make_admin
    admin = make_admin(site)
    store = admin.app.state.analysis
    store.save(_sample(19, "r2", INTRO))
    info = store.save(_sample(19, "state", [100.0] * 100))
    r = round_report(store, info, "GA", timeline=False)
    a = r.advance
    assert list(a.awards) == ["GA", "TX"]                                    # our state first
    assert [d.team.team_number for d in a.awards["GA"]] == ["19-0000", "19-0004", "19-0008"]
    assert [d.team.team_number for d in a.awards["TX"]] == ["19-0001", "19-0002", "19-0003"]
    chart = cutoff_chart(r)
    assert chart.count('class="award-dot"') == 3 and chart.count('class="award-ring"') == 3
    assert chart.count('<circle class="dot ') == 100                  # every team keeps its own dot under the layer
    assert "top 3 in TX" in chart and "top 3 in GA" in chart
    page = admin.get(f"/analysis/reports/{info.id}").text
    assert "Top 3 in each state (AFA State Awards) · 2 states" in page and "Top 3 in another state" in page
    legend = cutoff_legend(r)                       # filterable, our state's first
    assert 'data-toggle=".award-ring"' in legend and 'data-toggle=".award-dot"' in legend
    assert legend.index("Top 3 in GA") < legend.index("Top 3 in another state")
    table = page[page.index('<details class="table-view awards">'):]
    table = table[:table.index("</details>")]
    assert table.index("19-0000") < table.index("19-0001") and '<td class="num made">+118</td>' in table


def test_no_awards_before_the_state_round(analysis):
    _history(analysis)
    intro = round_report(analysis, analysis.save(_sample(19, "r2", INTRO)), "GA", timeline=False)
    assert intro.advance.awards == {} and "award" not in cutoff_chart(intro)
