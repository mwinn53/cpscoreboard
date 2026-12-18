"""The Analysis tab: data sets and their reports (coaches and admins).

* ``/analysis``: pick a division; its reports (one per data set, by season); the
  collection status (teams collected, waiting, still playing, ETA), refreshed every
  30 seconds; for admins, the throttle (teams fetched at once), the divisions to
  collect and the legacy import.
* ``/analysis/reports/{id}``: a round's report (app/analysis.py,
  app/analysis_narrative.py, app/analysis_charts.py), its name and the coaches' notes;
  ``?state=`` reads it for another state (ours stay highlighted);
  ``/analysis/reports/{id}/charts/{name}?lo=&hi=``: one chart zoomed to an x range.
* ``POST /analysis/choices``: the coach's comparisons for a division (teams to follow,
  another state, the top N; app/analysis_choices.py), used by the reports and the
  season pages.
* ``/analysis/seasons``: season over season; ``/analysis/seasons/{season}``: a
  season's rounds; ``/analysis/compare?a=&b=``: any two reports side by side
  (app/analysis_compare.py).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from .analysis_collector import MAX_CONCURRENCY, RUN_AFTER
from .analysis_legacy import import_files
from .analysis_store import FINAL, LIVE, PRELIMINARY, ROUND_CHOICES
from .auth import NotAllowed, _page, require_coach, same_origin
from .devices import Device

log = logging.getLogger(__name__)

router = APIRouter(prefix="/analysis")
MAX_UPLOAD = 60 * 1024 * 1024  # all legacy files together are about 16 MB
TOP_CHOICES = (10, 25, 50, 100)
COMPARE_TOP = (0, 10, 25, 50, 100)


def _state(request: Request):
    store, collector = request.app.state.analysis, request.app.state.collector
    if store is None:
        raise NotAllowed(404, "Analysis is off here.")
    return store, collector


def _home_state(request: Request) -> str:
    return request.app.state.board.default_state or "GA"


def _admin(device: Device) -> None:
    if not device.is_admin:
        raise NotAllowed(403, "Only the admin can change this.")


def _done(path: str, notice: str) -> RedirectResponse:
    sep = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{sep}notice={quote(notice)}", status_code=303)


def _board_divisions(request: Request) -> list[str]:
    poller = request.app.state.poller
    return sorted({t.division for t in poller.full_board if t.division}, key=str.casefold)


def _division(request: Request, store, collector, division: str) -> tuple[str, list[str]]:
    sampled = store.divisions()
    configured = collector.divisions() if collector else []
    choices = sorted(set(sampled) | set(configured) | set(_board_divisions(request)), key=str.casefold)
    return division or (configured[0] if configured else (sampled[0] if sampled else "")), choices


def _season_states(request: Request, store) -> dict:
    """season -> SeasonState (open or closed; app/analysis_seasons.py), from every division's data sets."""
    from datetime import UTC, datetime

    from .analysis_seasons import season_states
    return season_states(request.app.state.board, store.rounds(), datetime.now(UTC))


async def _get_round(store, round_id: int):
    info = await asyncio.to_thread(store.get, round_id)
    if info is None:
        raise NotAllowed(404, "No such report.")
    return info


def _collection(request: Request, collector, division: str) -> dict:
    return {"collector": collector, "division": division,
            "configured": collector.divisions() if collector else [],
            "status": collector.status.get(division) if collector else None,
            "max_concurrency": MAX_CONCURRENCY, "round_choices": ROUND_CHOICES, "run_after": RUN_AFTER}


@router.get("", response_class=HTMLResponse)
async def analysis_home(request: Request, division: str = "", me: Device = Depends(require_coach)):
    store, collector = _state(request)
    division, choices = await asyncio.to_thread(_division, request, store, collector, division)
    rounds = await asyncio.to_thread(store.rounds, division) if division else []
    seasons: dict[int, list] = {}
    for r in rounds:
        seasons.setdefault(r.season, []).append(r)
    return _page(request, "analysis.html", me=me, choices=choices, rounds=rounds, seasons=seasons,
                 season_states=await asyncio.to_thread(_season_states, request, store),
                 on_board=_board_divisions(request), notice=request.query_params.get("notice"),
                 **_collection(request, collector, division))


@router.get("/partials/collection", response_class=HTMLResponse)
async def collection_partial(request: Request, division: str = "", me: Device = Depends(require_coach)):
    _, collector = _state(request)
    return _page(request, "_analysis_collection.html", me=me, **_collection(request, collector, division))


@router.post("/settings", dependencies=[Depends(same_origin)])
async def settings(request: Request, me: Device = Depends(require_coach),
                   divisions: Annotated[list[str] | None, Form()] = None, division: Annotated[str, Form()] = ""):
    _admin(me)
    _, collector = _state(request)
    if collector is None:
        raise NotAllowed(400, "Collection is off here (replay).")
    await asyncio.to_thread(collector.set_divisions, [d.strip() for d in divisions or [] if d.strip()])
    back = f"/analysis?division={quote(division)}" if division else "/analysis"
    return _done(back, "Saved the divisions to collect.")


@router.post("/throttle", response_class=HTMLResponse, dependencies=[Depends(same_origin)])
async def throttle(request: Request, me: Device = Depends(require_coach),
                   concurrency: Annotated[str, Form()] = "1", division: Annotated[str, Form()] = ""):
    """The slider: save, then return the refreshed status (htmx) or go back to the page."""
    _admin(me)
    _, collector = _state(request)
    if collector is None:
        raise NotAllowed(400, "Collection is off here (replay).")
    try:
        await asyncio.to_thread(collector.set_concurrency, int(concurrency))
    except ValueError:
        raise NotAllowed(400, "The throttle must be a whole number.") from None
    await asyncio.to_thread(collector.plan)
    if request.headers.get("HX-Request"):
        return _page(request, "_analysis_collection.html", me=me, **_collection(request, collector, division))
    return _done(f"/analysis?division={quote(division)}", "Saved the throttle.")


@router.post("/round", dependencies=[Depends(same_origin)])
async def set_round(request: Request, me: Device = Depends(require_coach), round_key: Annotated[str, Form()] = "",
                    division: Annotated[str, Form()] = ""):
    """The round being collected; the division's current live data set moves to it too, unless its report
    has run: a final data set stays as it is, and the next team collected starts a new one."""
    _admin(me)
    store, collector = _state(request)
    if collector is None:
        raise NotAllowed(400, "Collection is off here (replay).")
    if round_key and round_key not in dict(ROUND_CHOICES):
        raise NotAllowed(400, "Unknown round.")
    await asyncio.to_thread(collector.set_round, round_key)
    notice = f"Collecting as {dict(ROUND_CHOICES)[round_key]}." if round_key else "Taking the round from image names."
    st = collector.status.get(division)
    if round_key and st and st.round_id:
        info = await asyncio.to_thread(store.get, st.round_id)
        if info and info.final:
            notice += f" CP-{info.season} {info.label}'s report has run, so it stays as it is; the next team " \
                      f"collected starts a new {dict(ROUND_CHOICES)[round_key]} data set."
        elif info and info.round_key != round_key:
            try:
                await asyncio.to_thread(store.update_round, info.id, round_key=round_key)
                notice += f" Moved the data set CP-{info.season} {info.label} to {dict(ROUND_CHOICES)[round_key]}."
            except Exception:
                notice += f" There's already a CP-{info.season} {dict(ROUND_CHOICES)[round_key]} data set, so " \
                          "the current one wasn't moved; fix it on its report."
    log.info("Device %d set the collected round to %s", me.id, round_key or "auto")
    return _done(f"/analysis?division={quote(division)}", notice)


@router.post("/collect-all", response_class=HTMLResponse, dependencies=[Depends(same_origin)])
async def collect_all(request: Request, me: Device = Depends(require_coach), division: Annotated[str, Form()] = ""):
    """Fetch every remaining team in the division now, at the usual throttle."""
    _admin(me)
    _, collector = _state(request)
    if collector is None:
        raise NotAllowed(400, "Collection is off here (replay).")
    if division not in collector.divisions():
        raise NotAllowed(400, f"{division or 'That division'} isn't collected.")
    collector.collect_all(division)
    await asyncio.to_thread(collector.plan)
    log.info("Device %d asked to collect all %s teams now", me.id, division)
    if request.headers.get("HX-Request"):
        return _page(request, "_analysis_collection.html", me=me, **_collection(request, collector, division))
    return _done(f"/analysis?division={quote(division)}", f"Collecting all {division} teams now.")


@router.post("/import", response_class=HTMLResponse, dependencies=[Depends(same_origin)])
async def import_legacy(request: Request, me: Device = Depends(require_coach),
                        files: Annotated[list[UploadFile], File()] = None):
    _admin(me)
    store, _ = _state(request)
    uploads, total = [], 0
    for f in files or []:
        data = await f.read()
        total += len(data)
        if total > MAX_UPLOAD:
            raise NotAllowed(413, "That's more than 60 MB; upload the round files in smaller batches.")
        uploads.append((f.filename or "", data))
    result = await asyncio.to_thread(import_files, uploads)
    saved = []
    for sample in result.samples:
        info = await asyncio.to_thread(store.save, sample)
        saved.append(info)
    log.info("Device %d imported %d legacy data sets", me.id, len(saved))
    return _page(request, "analysis_import.html", me=me, result=result, saved=saved)


# --- reports ---

@router.get("/rounds/{round_id}")
async def old_round_link(round_id: int):
    return RedirectResponse(f"/analysis/reports/{round_id}", status_code=301)


def _report_state(request: Request, store, info, state: str) -> str:
    """The state a report is read for: ``state`` when the data set has teams there, else the home state."""
    home = _home_state(request)
    state = state.strip().upper()
    if state and state != home and any(t.location == state for t in store.teams(info.id)):
        return state
    return home


@router.get("/reports/{round_id}", response_class=HTMLResponse)
async def report_page(request: Request, round_id: int, top: int = 25, state: str = "", narrative: str = "",
                      me: Device = Depends(require_coach)):
    from .analysis import cached_report
    from .analysis_charts import (advance_legend, compare_strips, follow_legend, progress_legend, round_charts,
                                  team_legend)
    from .analysis_choices import comparison
    from .analysis_compare import round_context
    store, collector = _state(request)
    info = await _get_round(store, round_id)
    choices = _choices(request, info.division)

    def build():
        st = _report_state(request, store, info, state)
        report = cached_report(store, info, st)
        cmp = comparison(report, choices)
        charts = round_charts(report)
        # Our teams stand out in every row (orange), so the chart has no row of their own; the table keeps one.
        charts["compare"] = compare_strips(report, [(g.label, g.teams, g.key == "state") for g in cmp.groups
                                                    if g.key != "ours"], choices.teams)
        return st, report, charts, round_context(store, info, st), cmp
    state, report, charts, context, cmp = await asyncio.to_thread(build)
    status = None
    if collector and info.source == LIVE:
        st = collector.status.get(info.division)
        status = st if st and st.round_id == info.id else None
    top = top if top in TOP_CHOICES else 25
    others = [r for r in await asyncio.to_thread(store.rounds, info.division) if r.id != info.id]
    ai = await asyncio.to_thread(_ai_view, request, info, report, narrative, me)
    return _page(request, "analysis_round.html", me=me, info=info, report=report, charts=charts, context=context,
                 ai=ai, narrative=ai["narrative"] if ai else None,
                 round_choices=ROUND_CHOICES,
                 legend=team_legend(state), bar_legend=team_legend(state, toggles=False), progress_legend=progress_legend(report),
                 advance_legend=advance_legend(report), status=status, top=top,
                 top_choices=TOP_CHOICES, others=others, notice=request.query_params.get("notice"),
                 home_state=_home_state(request), cmp=cmp, compare_top=COMPARE_TOP, follow_legend=follow_legend(),
                 states=sorted({t.location for t in report.teams if t.location}))


def _ai_view(request: Request, info, report, choice: str, me: Device) -> dict | None:
    """The AI-written narrative's state on a report (#64): whether there is one, which is shown, who can write it."""
    from .analysis_ai import merged
    ai = getattr(request.app.state, "ai", None)
    if ai is None or report.state != _home_state(request):
        return None
    settings = ai.settings
    gen = ai.latest(info.id, info.revision, report.state)
    # Admins are told what's missing; coaches see nothing until it's ready.
    missing = [] if ai.ready() else (["switch on \"Coaches can write narratives with AI\""] if not settings.enabled else []) + \
        (["save an Anthropic API key"] if not ai.key.saved else [])
    if gen is None and not settings.enabled and not me.is_admin:
        return None
    show = gen is not None and (choice == "ai" or (choice != "template" and settings.default_ai))
    return {"gen": gen, "show": show, "narrative": merged(report.narrative, gen) if show else None,
            "can_write": ai.ready(), "running": info.id in ai.running, "error": ai.last_error(info.id),
            "missing": missing if me.is_admin else []}


def _choices(request: Request, division: str):
    from .analysis_choices import load
    return load(request.app.state.board, division)


@router.post("/choices", dependencies=[Depends(same_origin)])
async def save_choices(request: Request, me: Device = Depends(require_coach), division: Annotated[str, Form()] = "",
                       teams: Annotated[str, Form()] = "", state: Annotated[str, Form()] = "",
                       top: Annotated[int, Form()] = 25, back: Annotated[str, Form()] = ""):
    """Save a division's comparisons (any coach), then go back to the page they came from."""
    from .analysis_choices import MAX_TEAMS, TEAM_RE, Choices, parse_teams, save
    _state(request)
    if not division:
        raise NotAllowed(400, "Pick a division first.")
    picked = parse_teams(teams)
    state = state.strip().upper()
    if state and not (len(state) == 2 and state.isalpha()):
        raise NotAllowed(400, "A state is two letters, e.g. TX.")
    ch = Choices(picked, state, top if top in COMPARE_TOP else 25)
    await asyncio.to_thread(save, request.app.state.board, division, ch)
    back = back if back.startswith("/analysis") and "//" not in back else f"/analysis?division={quote(division)}"
    back = back.split("#")[0]
    over = f" (the first {MAX_TEAMS})" if len(set(TEAM_RE.findall(teams))) > MAX_TEAMS else ""
    n = len(picked)
    note = f"Saved the comparisons for {division}: {n} team{'' if n == 1 else 's'} followed{over}."
    sep = "&" if "?" in back else "?"
    return RedirectResponse(f"{back}{sep}notice={quote(note)}#compare", status_code=303)


@router.get("/reports/{round_id}/charts/{name}", response_class=HTMLResponse)
async def report_chart(request: Request, round_id: int, name: str, lo: float, hi: float, state: str = "",
                       me: Device = Depends(require_coach)):
    """One chart zoomed to an x range (the brush in static/analysis_charts.js); 404 for an unknown chart."""
    from .analysis import cached_report
    from .analysis_charts import ZOOMABLE, zoomed_chart
    if name not in ZOOMABLE:
        return HTMLResponse("", status_code=404)
    store, _ = _state(request)
    info = await _get_round(store, round_id)

    def build():
        return zoomed_chart(cached_report(store, info, _report_state(request, store, info, state)), name, lo, hi)
    return HTMLResponse(await asyncio.to_thread(build))


@router.post("/reports/{round_id}", dependencies=[Depends(same_origin)])
async def report_update(request: Request, round_id: int, me: Device = Depends(require_coach),
                        label: Annotated[str, Form()] = "", notes: Annotated[str, Form()] = "",
                        status: Annotated[str, Form()] = "", round_key: Annotated[str, Form()] = ""):
    store, _ = _state(request)
    info = await _get_round(store, round_id)
    values = {"label": label.strip()[:100] or info.label, "notes": notes.strip()[:20000]}
    if status in (PRELIMINARY, FINAL):
        values["status"] = status
    if round_key in dict(ROUND_CHOICES):
        values["round_key"] = round_key
    try:
        await asyncio.to_thread(store.update_round, round_id, **values)
    except Exception:
        raise NotAllowed(400, "There's already a data set of that round with that status.") from None
    return _done(f"/analysis/reports/{round_id}", "Saved.")


@router.post("/reports/{round_id}/run", dependencies=[Depends(same_origin)])
async def report_run(request: Request, round_id: int, me: Device = Depends(require_coach)):
    """Run the report now: the data set is final (nothing more is collected into it)."""
    from datetime import UTC, datetime
    store, collector = _state(request)
    info = await _get_round(store, round_id)
    if info.source != LIVE:
        raise NotAllowed(400, "Imported data sets are already final.")
    ran = await asyncio.to_thread(store.run_report, round_id, datetime.now(UTC))
    if collector:
        await asyncio.to_thread(collector.plan)
    log.info("Device %d ran the report for %s %s", me.id, info.title, info.division)
    back = request.headers.get("HX-Request") and f"/analysis?division={quote(info.division)}"
    return _done(back or f"/analysis/reports/{round_id}",
                 f"Ran the report for {info.title}; its data set is final." if ran else "That report had already run.")


@router.post("/reports/{round_id}/reopen", dependencies=[Depends(same_origin)])
async def report_reopen(request: Request, round_id: int, me: Device = Depends(require_coach)):
    """Undo a run (admin): collection into the data set resumes."""
    _admin(me)
    store, collector = _state(request)
    info = await _get_round(store, round_id)
    await asyncio.to_thread(store.reopen, round_id)
    if collector:
        await asyncio.to_thread(collector.plan)
    log.warning("Device %d reopened the data set %s %s", me.id, info.title, info.division)
    return _done(f"/analysis/reports/{round_id}", f"Reopened {info.title}: collection into it resumes.")


@router.post("/reports/{round_id}/group", dependencies=[Depends(same_origin)])
async def report_group(request: Request, round_id: int, me: Device = Depends(require_coach),
                       team_number: Annotated[str, Form()] = "", grp: Annotated[str, Form()] = "",
                       name: Annotated[str, Form()] = ""):
    """Correct a team's group in this data set (e.g. a district team the import didn't recognize)."""
    from .analysis_store import DISTRICT, EMS
    store, _ = _state(request)
    await _get_round(store, round_id)
    team_number = team_number.strip()
    if grp not in (EMS, DISTRICT, ""):
        raise NotAllowed(400, "Unknown group.")
    ok = await asyncio.to_thread(store.set_team_group, round_id, team_number, grp, name.strip()[:100] or None)
    if not ok:
        return _done(f"/analysis/reports/{round_id}#groups", f"No team {team_number} in this data set.")
    label = {EMS: "one of our teams", DISTRICT: "a district team", "": "neither ours nor district"}[grp]
    log.info("Device %d set %s to %s in data set %d", me.id, team_number, grp or "none", round_id)
    return _done(f"/analysis/reports/{round_id}#groups", f"{team_number} is now {label} in this report.")


@router.post("/reports/{round_id}/delete", dependencies=[Depends(same_origin)])
async def report_delete(request: Request, round_id: int, me: Device = Depends(require_coach)):
    _admin(me)
    store, _ = _state(request)
    info = await _get_round(store, round_id)
    await asyncio.to_thread(store.delete_round, round_id)
    log.warning("Device %d deleted the data set %s (%s)", me.id, info.title, info.division)
    return _done(f"/analysis?division={quote(info.division)}", f"Deleted {info.title} ({info.status}).")


# --- comparisons ---

@router.get("/seasons", response_class=HTMLResponse)
async def seasons_page(request: Request, division: str = "", me: Device = Depends(require_coach)):
    from .analysis_compare import history_view
    store, collector = _state(request)
    division, choices = await asyncio.to_thread(_division, request, store, collector, division)
    view = await asyncio.to_thread(history_view, store, division, _home_state(request))
    return _page(request, "analysis_seasons.html", me=me, view=view, division=division, choices=choices)


@router.get("/seasons/{season}", response_class=HTMLResponse)
async def season_page(request: Request, season: int, division: str = "", me: Device = Depends(require_coach)):
    from .analysis_compare import season_view
    store, collector = _state(request)
    division, _ = await asyncio.to_thread(_division, request, store, collector, division)
    choices = _choices(request, division)
    view = await asyncio.to_thread(season_view, store, division, season, _home_state(request), choices)
    if not view.summaries:
        raise NotAllowed(404, f"No CP-{season} reports for {division}.")
    states = await asyncio.to_thread(_season_states, request, store)
    return _page(request, "analysis_season.html", me=me, view=view, division=division, choices=choices,
                 compare_top=COMPARE_TOP, season_state=states.get(season),
                 notice=request.query_params.get("notice"))


@router.post("/seasons/{season}/state", dependencies=[Depends(same_origin)])
async def season_state(request: Request, season: int, me: Device = Depends(require_coach),
                       state: Annotated[str, Form()] = "", division: Annotated[str, Form()] = ""):
    """Close or reopen a season's report by hand (admin); "auto" goes back to the automatic rule."""
    from .analysis_groups import sync_groups
    from .analysis_seasons import CLOSED, OPEN, set_override
    _admin(me)
    _state(request)
    if state not in (OPEN, CLOSED, "auto"):
        raise NotAllowed(400, "Unknown season state.")
    await asyncio.to_thread(set_override, request.app.state.board, season, state)
    await asyncio.to_thread(sync_groups, request.app.state.analysis, request.app.state.board)  # reopened: catch up
    log.info("Device %d set CP-%d's season report to %s", me.id, season, state)
    note = {OPEN: "kept open", CLOSED: "closed", "auto": "back to automatic"}[state]
    return _done(f"/analysis/seasons/{season}?division={quote(division)}", f"CP-{season} Season Report: {note}.")


@router.get("/compare", response_class=HTMLResponse)
async def compare_page(request: Request, a: int, b: int, me: Device = Depends(require_coach)):
    from .analysis_compare import pair_view
    store, _ = _state(request)
    ia, ib = await _get_round(store, a), await _get_round(store, b)
    if ia.division != ib.division:
        raise NotAllowed(400, "Pick two reports from the same division.")
    if ia.id == ib.id:
        raise NotAllowed(400, "Pick two different reports.")
    view = await asyncio.to_thread(pair_view, store, ia, ib, _home_state(request))
    return _page(request, "analysis_compare.html", me=me, view=view, division=ia.division)


@router.post("/reports/{round_id}/ai", dependencies=[Depends(same_origin)])
async def report_ai(request: Request, round_id: int, me: Device = Depends(require_coach)):
    """Have Claude write this report's narrative (#64), in the background: it takes a minute or two."""
    from .analysis import cached_report
    store, _ = _state(request)
    info = await _get_round(store, round_id)
    ai = request.app.state.ai
    path = f"/analysis/reports/{round_id}"
    if round_id in ai.running:
        return _done(path, "Claude is already writing this narrative; reload in a minute.")
    if why := await asyncio.to_thread(ai.over_cap):
        return _done(path, why)
    ai.running.add(round_id)

    def write():
        try:
            ai.generate(cached_report(store, info, _home_state(request)), info)
        except Exception:
            log.exception("AI narrative for report %d failed", round_id)
        finally:
            ai.running.discard(round_id)
    tasks = request.app.state.__dict__.setdefault("_ai_tasks", set())
    task = asyncio.create_task(asyncio.to_thread(write), name=f"ai-narrative-{round_id}")
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    log.info("Device %d asked Claude to write report %d's narrative", me.id, round_id)
    return _done(path + "?narrative=ai", "Claude is writing the narrative. It takes a minute or two; reload to see it.")
