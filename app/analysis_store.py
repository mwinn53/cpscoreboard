"""Data sets for the Analysis tab: one copy of a round's results per division.

A *data set* (a "round sample" in the code) is everything a report needs. Live
data sets fill in a team at a time as teams finish playing (app/analysis_collector.py);
legacy ones are imported from the old season files (app/analysis_legacy.py):

* ``analysis_rounds``: which season, round and division; when sampled; the
  coaches' notes. Season comes from team numbers / image names (``cp19`` = 19);
  the round key from image names (``r1``, ``r2``, ``state``, ``sf``…).
* ``analysis_teams``: every team's final row (score, challenge scores, play time,
  places within the division, and the local grouping: ``ems`` for our teams,
  ``district`` for other district schools).
* ``analysis_images``: every team's per-image results (found, remaining,
  penalties, score, time).
* ``analysis_timeline``: per team and image, the scoreboard's 5-minute score
  history for the round (in-round comparisons).
* ``analysis_collected``: for live data sets, which teams are in and the score
  they had when collected (a later score change collects the team again).
* ``analysis_group_overrides``: teams whose group a coach corrected by hand, so the
  board settings don't change it back (app/analysis_groups.py).

A live data set is final once its report is **run** (``report_run_at``): by hand
once it's complete, or 24 hours after it first was (``complete_at``). After that
nothing more is collected into it and places stop updating.

An imported data set doesn't change; importing again replaces its rows and bumps
``revision``. ``sampled_at`` is when a data set last changed.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import (Column, DateTime, Float, ForeignKey, Index, Integer, String, Table, Text, UniqueConstraint,
                        delete, func, insert, select, update)

from .store import SnapshotStore, _from_db, _to_db, metadata

PRELIMINARY, FINAL = "preliminary", "final"
LIVE, LEGACY = "live", "legacy"
EMS, DISTRICT = "ems", "district"

ROUND_LABELS = {"r1": "Round 1", "r2": "Round 2", "r3": "Round 3", "state": "State Round", "st": "State Round",
                "sf": "Semifinal", "semi": "Semifinal", "semis": "Semifinal", "nf": "National Finals",
                "final": "National Finals"}
ROUND_CHOICES = [("r1", "Round 1"), ("r2", "Round 2"), ("r3", "Round 3"), ("state", "State Round"),
                 ("sf", "Semifinal"), ("nf", "National Finals")]
ROUND_ORDER = {"r1": 1, "r2": 2, "r3": 3, "state": 4, "st": 4, "sf": 5, "semi": 5, "semis": 5, "nf": 6, "final": 6}

analysis_rounds = Table(
    "analysis_rounds", metadata,
    Column("id", Integer, primary_key=True),
    Column("season", Integer, nullable=False),
    Column("round_key", String(32), nullable=False),
    Column("label", String(100), nullable=False),
    Column("division", String(64), nullable=False),
    Column("status", String(16), nullable=False),     # preliminary / final
    Column("source", String(16), nullable=False),     # live / legacy
    Column("sampled_at", DateTime, nullable=False),   # UTC, naive
    Column("revision", Integer, nullable=False, server_default="1"),
    Column("team_count", Integer, nullable=False, server_default="0"),
    Column("images", String(500), nullable=False, server_default=""),  # comma-separated short names
    Column("notes", Text, nullable=False, server_default=""),
    Column("complete_at", DateTime),     # live: when every team that played was first collected
    Column("report_run_at", DateTime),   # live: when the report was run; the data set is final from then on
    UniqueConstraint("season", "round_key", "division", "status", name="uq_analysis_round"),
)

analysis_teams = Table(
    "analysis_teams", metadata,
    Column("id", Integer, primary_key=True),
    Column("round_id", Integer, ForeignKey("analysis_rounds.id", ondelete="CASCADE"), nullable=False),
    Column("team_number", String(32), nullable=False),
    Column("name", String(100), nullable=False, server_default=""),
    Column("grp", String(16), nullable=False, server_default=""),  # ems / district / ""
    Column("location", String(64), nullable=False, server_default=""),
    Column("tier", String(64), nullable=False, server_default=""),
    Column("images", Integer),
    Column("play_time", Integer),    # seconds
    Column("score_time", Integer),
    Column("ccs_score", Float),
    Column("challenge_1", Float),    # e.g. Cisco
    Column("challenge_2", Float),
    Column("adjustment", Float),
    Column("total", Float),
    Column("code", String(32), nullable=False, server_default=""),
    Column("place_division", Integer),
    Column("place_state_division", Integer),
    Index("ix_analysis_teams_round", "round_id"),
)

analysis_images = Table(
    "analysis_images", metadata,
    Column("id", Integer, primary_key=True),
    Column("round_id", Integer, ForeignKey("analysis_rounds.id", ondelete="CASCADE"), nullable=False),
    Column("team_number", String(32), nullable=False),
    Column("image", String(64), nullable=False),        # short name, e.g. Windows11
    Column("image_full", String(128), nullable=False, server_default=""),
    Column("found", Integer),
    Column("remaining", Integer),
    Column("penalties", Integer),
    Column("score", Float),
    Column("duration", Integer),   # seconds on the image
    Column("code", String(32), nullable=False, server_default=""),
    Index("ix_analysis_images_round", "round_id"),
)

analysis_timeline = Table(
    "analysis_timeline", metadata,
    Column("id", Integer, primary_key=True),
    Column("round_id", Integer, ForeignKey("analysis_rounds.id", ondelete="CASCADE"), nullable=False),
    Column("team_number", String(32), nullable=False),
    Column("image", String(64), nullable=False),
    Column("at", DateTime, nullable=False),
    Column("score", Float, nullable=False),
    Index("ix_analysis_timeline_round", "round_id"),
)

analysis_collected = Table(
    "analysis_collected", metadata,
    Column("id", Integer, primary_key=True),
    Column("round_id", Integer, ForeignKey("analysis_rounds.id", ondelete="CASCADE"), nullable=False),
    Column("team_number", String(32), nullable=False),
    Column("score_key", String(64), nullable=False),
    Column("collected_at", DateTime, nullable=False),
    UniqueConstraint("round_id", "team_number", name="uq_analysis_collected"),
    Index("ix_analysis_collected_team", "team_number"),
)

analysis_group_overrides = Table(
    "analysis_group_overrides", metadata,
    Column("id", Integer, primary_key=True),
    Column("round_id", Integer, ForeignKey("analysis_rounds.id", ondelete="CASCADE"), nullable=False),
    Column("team_number", String(32), nullable=False),
    UniqueConstraint("round_id", "team_number", name="uq_analysis_group_override"),
)

# --- names ---

_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
_SEASON_RE = re.compile(r"^cp([0-9]+|[ivxlc]+)$", re.IGNORECASE)
_ROUND_RE = re.compile(r"^(r\d+|sf|semis?|state|st|nf|final)$", re.IGNORECASE)


def roman(text: str) -> int:
    total, prev = 0, 0
    for ch in reversed(text.lower()):
        v = _ROMAN[ch]
        total += -v if v < prev else v
        prev = max(prev, v)
    return total


def parse_image_name(full: str) -> tuple[str, int | None, str | None]:
    """"Debian12_cp19_intro_r2_hsms" -> ("Debian12", 19, "r2"); "Win10_cpxii_sf_gsms" -> ("Windows10", 12, "sf")."""
    parts = full.split("_")
    for i, part in enumerate(parts):
        m = _SEASON_RE.match(part)
        if m and i > 0:
            short = "_".join(parts[:i])
            season = int(m.group(1)) if m.group(1).isdigit() else roman(m.group(1))
            rnd = next((p.lower() for p in parts[i + 1:] if _ROUND_RE.match(p)), None)
            break
    else:
        short, season, rnd = full, None, None
    short = re.sub(r"^Win(\d)", r"Windows\1", short)
    return short, season, rnd


def round_identity(image_names: Iterable[str], team_numbers: Iterable[str]) -> tuple[int | None, str | None]:
    """The most common season and round key across a round's images (season falls back to team numbers)."""
    seasons, rounds = Counter(), Counter()
    for full in image_names:
        _, season, rnd = parse_image_name(full)
        if season:
            seasons[season] += 1
        if rnd:
            rounds[rnd] += 1
    if not seasons:
        prefixes = Counter(n.split("-")[0] for n in team_numbers if "-" in n)
        if prefixes and prefixes.most_common(1)[0][0].isdigit():
            seasons[int(prefixes.most_common(1)[0][0])] = 1
    return (seasons.most_common(1)[0][0] if seasons else None,
            rounds.most_common(1)[0][0] if rounds else None)


def default_label(round_key: str) -> str:
    return ROUND_LABELS.get(round_key, round_key.upper())


# --- records ---

@dataclass
class TeamRow:
    team_number: str
    location: str = ""
    tier: str = ""
    name: str = ""
    grp: str = ""
    images: int | None = None
    play_time: int | None = None
    score_time: int | None = None
    ccs_score: float | None = None
    challenge_1: float | None = None   # Cisco quiz (live) or the combined Cisco score (legacy)
    challenge_2: float | None = None   # Cisco Packet Tracer (live)
    adjustment: float | None = None
    total: float | None = None
    code: str = ""
    place_division: int | None = None
    place_state_division: int | None = None

    @property
    def cisco(self) -> float | None:
        """Cisco Networking Challenge: quiz + Packet Tracer (live), or the one combined score (legacy files)."""
        parts = [v for v in (self.challenge_1, self.challenge_2) if v is not None]
        return sum(parts) if parts else None

    @property
    def score(self) -> float:
        """The ranked score: the official total when present, else the CCS score."""
        return self.total if self.total is not None else (self.ccs_score or 0.0)


@dataclass
class ImageRow:
    team_number: str
    image: str
    image_full: str = ""
    found: int | None = None
    remaining: int | None = None
    penalties: int | None = None
    score: float | None = None
    duration: int | None = None
    code: str = ""


@dataclass
class Sample:
    """A whole round sample, ready to store."""
    season: int
    round_key: str
    division: str
    status: str
    source: str
    sampled_at: datetime
    teams: list[TeamRow]
    images: list[ImageRow] = field(default_factory=list)
    timeline: list[tuple[str, str, datetime, float]] = field(default_factory=list)  # team, image, at, score
    label: str = ""


@dataclass(frozen=True)
class RoundInfo:
    id: int
    season: int
    round_key: str
    label: str
    division: str
    status: str
    source: str
    sampled_at: datetime
    revision: int
    team_count: int
    images: tuple[str, ...]
    notes: str
    complete_at: datetime | None = None
    report_run_at: datetime | None = None

    @property
    def final(self) -> bool:
        """Legacy data sets are final as imported; live ones once their report is run."""
        return self.source != LIVE or self.report_run_at is not None

    @property
    def order(self) -> tuple[int, int]:
        return self.season, ROUND_ORDER.get(self.round_key, 9)

    @property
    def title(self) -> str:
        return f"CP-{self.season} {self.label}"


def _info(r) -> RoundInfo:
    return RoundInfo(r.id, r.season, r.round_key, r.label, r.division, r.status, r.source, _from_db(r.sampled_at),
                     r.revision, r.team_count, tuple(x for x in r.images.split(",") if x), r.notes,
                     _from_db(r.complete_at) if r.complete_at else None,
                     _from_db(r.report_run_at) if r.report_run_at else None)


class AnalysisStore:
    def __init__(self, store: SnapshotStore):
        self.store = store

    def save(self, sample: Sample) -> RoundInfo:
        """Insert or replace a round sample (same season, round, division and status)."""
        images = sorted({i.image for i in sample.images})
        values = {"season": sample.season, "round_key": sample.round_key,
                  "label": sample.label or default_label(sample.round_key), "division": sample.division,
                  "status": sample.status, "source": sample.source, "sampled_at": _to_db(sample.sampled_at),
                  "team_count": len(sample.teams), "images": ",".join(images)}
        r = analysis_rounds.c
        with self.store.lock, self.store.engine.begin() as conn:
            existing = conn.execute(select(analysis_rounds).where(
                r.season == sample.season, r.round_key == sample.round_key, r.division == sample.division,
                r.status == sample.status)).first()
            if existing is None:
                round_id = conn.execute(insert(analysis_rounds).values(**values, revision=1)).inserted_primary_key[0]
            else:
                round_id = existing.id
                values.pop("label")  # keep a coach's rename
                conn.execute(update(analysis_rounds).where(r.id == round_id)
                             .values(**values, revision=existing.revision + 1))
                for t in (analysis_teams, analysis_images, analysis_timeline, analysis_collected,
                          analysis_group_overrides):
                    conn.execute(delete(t).where(t.c.round_id == round_id))
            if sample.teams:
                conn.execute(insert(analysis_teams), [{"round_id": round_id, **vars(t)} for t in sample.teams])
            if sample.images:
                conn.execute(insert(analysis_images), [{"round_id": round_id, **vars(i)} for i in sample.images])
            if sample.timeline:
                conn.execute(insert(analysis_timeline), [
                    {"round_id": round_id, "team_number": t, "image": img, "at": _to_db(at), "score": s}
                    for t, img, at, s in sample.timeline])
        return self.get(round_id)

    def get(self, round_id: int) -> RoundInfo | None:
        with self.store.lock, self.store.engine.connect() as conn:
            row = conn.execute(select(analysis_rounds).where(analysis_rounds.c.id == round_id)).first()
        return _info(row) if row else None

    def rounds(self, division: str | None = None) -> list[RoundInfo]:
        q = select(analysis_rounds)
        if division:
            q = q.where(analysis_rounds.c.division == division)
        with self.store.lock, self.store.engine.connect() as conn:
            rows = [_info(r) for r in conn.execute(q)]
        return sorted(rows, key=lambda i: (i.order, i.status == FINAL), reverse=True)  # final first

    def divisions(self) -> list[str]:
        with self.store.lock, self.store.engine.connect() as conn:
            return sorted({r[0] for r in conn.execute(select(analysis_rounds.c.division))})

    def find(self, season: int, round_key: str, division: str) -> list[RoundInfo]:
        r = analysis_rounds.c
        with self.store.lock, self.store.engine.connect() as conn:
            return [_info(x) for x in conn.execute(select(analysis_rounds).where(
                r.season == season, r.round_key == round_key, r.division == division))]

    def teams(self, round_id: int) -> list[TeamRow]:
        cols = [c.name for c in analysis_teams.columns if c.name not in ("id", "round_id")]
        with self.store.lock, self.store.engine.connect() as conn:
            rows = conn.execute(select(analysis_teams).where(analysis_teams.c.round_id == round_id)).all()
        return [TeamRow(**{c: getattr(r, c) for c in cols}) for r in rows]

    def images(self, round_id: int) -> list[ImageRow]:
        cols = [c.name for c in analysis_images.columns if c.name not in ("id", "round_id")]
        with self.store.lock, self.store.engine.connect() as conn:
            rows = conn.execute(select(analysis_images).where(analysis_images.c.round_id == round_id)).all()
        return [ImageRow(**{c: getattr(r, c) for c in cols}) for r in rows]

    def timeline(self, round_id: int) -> list[tuple[str, str, datetime, float]]:
        t = analysis_timeline.c
        with self.store.lock, self.store.engine.connect() as conn:
            rows = conn.execute(select(t.team_number, t.image, t.at, t.score).where(t.round_id == round_id)
                                .order_by(t.at)).all()
        return [(r.team_number, r.image, _from_db(r.at), r.score) for r in rows]

    # --- live data sets, a team at a time ---

    def save_team(self, season: int, round_key: str, division: str, team: TeamRow, images: list[ImageRow],
                  timeline: list[tuple[str, datetime, float]], score_key: str, at: datetime) -> RoundInfo | None:
        """Add (or replace) one team in the round's live data set, creating the data set if needed.

        Returns None (and saves nothing) when that data set's report has been run."""
        r = analysis_rounds.c
        with self.store.lock, self.store.engine.begin() as conn:
            existing = conn.execute(select(analysis_rounds).where(
                r.season == season, r.round_key == round_key, r.division == division, r.source == LIVE)
                .order_by(r.id.desc())).first()
            if existing is None:
                round_id = conn.execute(insert(analysis_rounds).values(
                    season=season, round_key=round_key, label=default_label(round_key), division=division,
                    status=PRELIMINARY, source=LIVE, sampled_at=_to_db(at), revision=1)).inserted_primary_key[0]
                names: set[str] = set()
            else:
                if existing.report_run_at is not None:
                    return None
                round_id = existing.id
                names = {x for x in existing.images.split(",") if x}
            values = vars(team)
            o, old = analysis_group_overrides.c, analysis_teams.c
            kept = conn.execute(select(old.grp, old.name).join(
                analysis_group_overrides, (o.round_id == old.round_id) & (o.team_number == old.team_number))
                .where(old.round_id == round_id, old.team_number == team.team_number)).first()
            if kept:  # corrected by hand: collecting the team again keeps it
                values = {**values, "grp": kept.grp, "name": kept.name}
            for t in (analysis_teams, analysis_images, analysis_timeline, analysis_collected):
                conn.execute(delete(t).where(t.c.round_id == round_id, t.c.team_number == team.team_number))
            conn.execute(insert(analysis_teams).values(round_id=round_id, **values))
            if images:
                conn.execute(insert(analysis_images), [{"round_id": round_id, **vars(i)} for i in images])
            if timeline:
                conn.execute(insert(analysis_timeline), [
                    {"round_id": round_id, "team_number": team.team_number, "image": img, "at": _to_db(t),
                     "score": s} for img, t, s in timeline])
            conn.execute(insert(analysis_collected).values(round_id=round_id, team_number=team.team_number,
                                                           score_key=score_key, collected_at=_to_db(at)))
            count = conn.scalar(select(func.count()).select_from(analysis_teams)
                                .where(analysis_teams.c.round_id == round_id))
            names |= {i.image for i in images}
            conn.execute(update(analysis_rounds).where(r.id == round_id).values(
                team_count=count, images=",".join(sorted(names)), sampled_at=_to_db(at)))
        return self.get(round_id)

    def collected(self, division: str) -> dict[str, tuple[int, str, int | None]]:
        """team -> (data set id, score key, play time) of its latest collection in this division's live data sets."""
        c, r, t = analysis_collected.c, analysis_rounds.c, analysis_teams.c
        q = (select(c.team_number, c.round_id, c.score_key, c.collected_at, t.play_time)
             .join(analysis_rounds, r.id == c.round_id)
             .join(analysis_teams, (t.round_id == c.round_id) & (t.team_number == c.team_number))
             .where(r.division == division, r.source == LIVE)
             .order_by(c.collected_at))
        with self.store.lock, self.store.engine.connect() as conn:
            return {row.team_number: (row.round_id, row.score_key, row.play_time) for row in conn.execute(q)}

    def latest_collection(self, team_number: str) -> tuple[int, str, datetime] | None:
        """(data set id, score key, when) of the team's latest collection into a live data set."""
        c = analysis_collected.c
        with self.store.lock, self.store.engine.connect() as conn:
            row = conn.execute(select(c.round_id, c.score_key, c.collected_at).where(c.team_number == team_number)
                               .order_by(c.collected_at.desc()).limit(1)).first()
        return (row.round_id, row.score_key, _from_db(row.collected_at)) if row else None

    def team_detail(self, round_id: int, team_number: str) -> tuple[list[ImageRow], list[tuple[str, datetime, float]]]:
        """One team's image rows and 5-minute history in a data set."""
        i, t = analysis_images.c, analysis_timeline.c
        cols = [c.name for c in analysis_images.columns if c.name not in ("id", "round_id")]
        with self.store.lock, self.store.engine.connect() as conn:
            imgs = conn.execute(select(analysis_images).where(i.round_id == round_id, i.team_number == team_number)).all()
            pts = conn.execute(select(t.image, t.at, t.score).where(t.round_id == round_id, t.team_number == team_number)
                               .order_by(t.at)).all()
        return ([ImageRow(**{c: getattr(r, c) for c in cols}) for r in imgs],
                [(r.image, _from_db(r.at), r.score) for r in pts])

    def final_rounds(self, division: str) -> dict[int, tuple[int, str]]:
        """Live data sets whose report has run: id -> (season, round key)."""
        r = analysis_rounds.c
        with self.store.lock, self.store.engine.connect() as conn:
            return {x.id: (x.season, x.round_key) for x in conn.execute(
                select(r.id, r.season, r.round_key).where(r.division == division, r.source == LIVE,
                                                          r.report_run_at.is_not(None)))}

    def mark_complete(self, round_id: int, at: datetime | None) -> None:
        """Start (or clear, with None) the 24-hour countdown to running the report."""
        with self.store.lock, self.store.engine.begin() as conn:
            conn.execute(update(analysis_rounds).where(analysis_rounds.c.id == round_id)
                         .values(complete_at=_to_db(at) if at else None))

    def run_report(self, round_id: int, at: datetime) -> bool:
        """Make a live data set final. False if it already was."""
        r = analysis_rounds.c
        with self.store.lock, self.store.engine.begin() as conn:
            done = conn.execute(update(analysis_rounds).where(r.id == round_id, r.report_run_at.is_(None))
                                .values(report_run_at=_to_db(at),
                                        complete_at=func.coalesce(r.complete_at, _to_db(at)))).rowcount
        return bool(done)

    def reopen(self, round_id: int) -> None:
        """Undo a run: collection into the data set resumes, and the countdown restarts once it's complete."""
        with self.store.lock, self.store.engine.begin() as conn:
            conn.execute(update(analysis_rounds).where(analysis_rounds.c.id == round_id)
                         .values(report_run_at=None, complete_at=None))

    def refresh_teams(self, round_id: int, rows: dict[str, dict], at: datetime) -> int:
        """Update collected teams' board fields (places move as other teams finish). Returns rows changed."""
        if not rows or round_id in self.final_rounds_by_id([round_id]):
            return 0
        cols = sorted({k for v in rows.values() for k in v})
        t = analysis_teams.c
        changed = 0
        with self.store.lock, self.store.engine.begin() as conn:
            current = conn.execute(select(t.team_number, *[t[k] for k in cols]).where(t.round_id == round_id)).all()
            for row in current:
                new = rows.get(row.team_number)
                if new and any(getattr(row, k) != v for k, v in new.items()):
                    conn.execute(update(analysis_teams).where(t.round_id == round_id,
                                                              t.team_number == row.team_number).values(**new))
                    changed += 1
            if changed:
                conn.execute(update(analysis_rounds).where(analysis_rounds.c.id == round_id)
                             .values(sampled_at=_to_db(at)))
        return changed

    def final_rounds_by_id(self, ids: list[int]) -> set[int]:
        r = analysis_rounds.c
        with self.store.lock, self.store.engine.connect() as conn:
            return {x[0] for x in conn.execute(select(r.id).where(r.id.in_(ids), r.report_run_at.is_not(None)))}

    def update_round(self, round_id: int, **values) -> None:
        """Change a data set's label, notes, status or round (a default label follows a round change)."""
        allowed = {k: v for k, v in values.items() if k in ("label", "notes", "status", "round_key")}
        if not allowed:
            return
        with self.store.lock, self.store.engine.begin() as conn:
            row = conn.execute(select(analysis_rounds).where(analysis_rounds.c.id == round_id)).first()
            if row is None:
                return
            new_key = allowed.get("round_key")
            if new_key and new_key != row.round_key and allowed.get("label", row.label) == default_label(row.round_key):
                allowed["label"] = default_label(new_key)
            conn.execute(update(analysis_rounds).where(analysis_rounds.c.id == round_id).values(**allowed))

    def set_team_group(self, round_id: int, team_number: str, grp: str, name: str | None = None) -> bool:
        """Correct a team's group (ours / district / none) in a data set; bumps the revision. False if not found.

        The correction is remembered, so ``sync_groups`` and later collections keep it."""
        values = {"grp": grp} if name is None else {"grp": grp, "name": name}
        t = analysis_teams.c
        with self.store.lock, self.store.engine.begin() as conn:
            done = conn.execute(update(analysis_teams).where(t.round_id == round_id, t.team_number == team_number)
                                .values(**values)).rowcount
            if done:
                o = analysis_group_overrides.c
                conn.execute(delete(analysis_group_overrides).where(o.round_id == round_id,
                                                                    o.team_number == team_number))
                conn.execute(insert(analysis_group_overrides).values(round_id=round_id, team_number=team_number))
                conn.execute(update(analysis_rounds).where(analysis_rounds.c.id == round_id)
                             .values(revision=analysis_rounds.c.revision + 1))
        return bool(done)

    def sync_groups(self, round_id: int, groups: dict[str, tuple[str, str]]) -> int:
        """Set every team's (name, group) from ``groups``, except those corrected by hand; a team that isn't
        in ``groups`` has none. Bumps the revision if anything changed; returns rows changed."""
        t, o = analysis_teams.c, analysis_group_overrides.c
        changed = 0
        with self.store.lock, self.store.engine.begin() as conn:
            by_hand = set(conn.execute(select(o.team_number).where(o.round_id == round_id)).scalars())
            for row in conn.execute(select(t.id, t.team_number, t.name, t.grp).where(t.round_id == round_id)).all():
                name, grp = groups.get(row.team_number, ("", ""))
                if row.team_number in by_hand or (row.name, row.grp) == (name, grp):
                    continue
                conn.execute(update(analysis_teams).where(t.id == row.id).values(name=name, grp=grp))
                changed += 1
            if changed:
                conn.execute(update(analysis_rounds).where(analysis_rounds.c.id == round_id)
                             .values(revision=analysis_rounds.c.revision + 1))
        return changed

    def delete_round(self, round_id: int) -> None:
        with self.store.lock, self.store.engine.begin() as conn:
            from .analysis_ai import ai_narratives   # here: analysis_ai's table, and no import cycle
            for t in (analysis_teams, analysis_images, analysis_timeline, analysis_collected,
                      analysis_group_overrides, ai_narratives):
                conn.execute(delete(t).where(t.c.round_id == round_id))
            conn.execute(delete(analysis_rounds).where(analysis_rounds.c.id == round_id))


def utcnow() -> datetime:
    return datetime.now(UTC)
