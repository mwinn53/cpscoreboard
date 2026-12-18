"""Round report navigation and reading (#115): contents, section order, "How we know", highlights, report names."""

import re

from test_analysis import _synthetic
from test_auth import make_admin, site  # noqa: F401 (fixture)

from app.analysis import round_report
from app.analysis_narrative import BRIEF_MAX, how_we_know, plain
from app.analysis_store import AnalysisStore
from app.store import SnapshotStore

TEXT = ("GA's median (120) was higher than the rest's (100). A random GA team outscored a random other team 58% of "
        "the time (95% CI 52%–64%), and the difference in medians was +12 points (95% CI +3 to +20). That's a "
        "statistically significant difference (Mann–Whitney, p = 0.012). Penalties on Win10 (with so few of our "
        "teams, not a significant difference: p = 0.31). Trend (Kendall's τ = 0.30, p = 0.21, 4 rounds).")


def test_findings_lead_and_test_details_move_to_how_we_know():
    assert plain(TEXT) == (
        "GA's median (120) was higher than the rest's (100). A random GA team outscored a random other team 58% of "
        "the time, and the difference in medians was +12 points. That's a statistically significant difference. "
        "Penalties on Win10 (with so few of our teams, not a significant difference). Trend (4 rounds).")
    how = how_we_know(TEXT)
    assert len(how) == 4 and how[0].startswith("A random GA team") and "(95% CI 52%–64%)" in how[0]
    assert not any(s.startswith("GA's median") for s in how)  # plain numbers in brackets aren't test details
    assert plain("No tests here (12 teams).") == "No tests here (12 teams)." and how_we_know("No tests (12).") == []


def test_in_brief_is_grouped_and_short():
    store = SnapshotStore("sqlite://")
    a = AnalysisStore(store)
    n = round_report(a, a.save(_synthetic()), "GA").narrative
    store.close()
    assert n["summary_ours"][0].startswith("Best result:")
    assert len(n["summary_ours"]) <= BRIEF_MAX and len(n["summary_field"]) <= BRIEF_MAX
    assert n["summary"] == n["summary_ours"] + n["summary_field"]
    assert not any("not a statistically significant" in s or "no significant relation" in s for s in n["summary"])


def test_report_has_contents_and_puts_our_teams_first(site):  # noqa: F811
    admin = make_admin(site)
    info = admin.app.state.analysis.save(_synthetic())
    page = admin.get(f"/analysis/reports/{info.id}").text
    assert '<nav class="toc toc-side no-print" aria-label="Report contents">' in page
    assert '<details class="toc toc-jump no-print"><summary>Jump to</summary>' in page
    assert '<li><a href="#brief">In brief</a></li>' in page and '<li><a href="#notes">Coaches&#39; notes</a></li>' in page
    assert '<a href="#notes" class="no-print">Add notes</a>' in page
    assert "report_nav.js" in page
    order = [page.index(f'<h2 id="{s}"') for s in ("brief", "ours", "progress", "compare", "scores", "images", "top",
                                                     "state-teams", "notes")]
    assert order == sorted(order)
    assert page.index('id="field"') < page.index('<h2 id="compare"')
    assert "<h3>Our teams</h3>" in page
    assert '<details class="how"><summary>How we know</summary>' in page
    # Our teams' rows are orange like their chart marks; the state's row is blue; no more yellow "watched" rows.
    assert re.search(r'<tr class="ours" data-team="19-000\d">', page) and '<tr class="state-row">' in page
    assert 'class="watched"' not in page


def test_report_names_say_preliminary_or_final(site):  # noqa: F811
    admin = make_admin(site)
    info = admin.app.state.analysis.save(_synthetic())
    page = admin.get(f"/analysis?division={info.division}").text
    assert f'{info.title} <span class="muted">· {info.status}</span></a>' in page
    assert "<th>Collection</th>" in page and "<th>Scores</th>" not in page
