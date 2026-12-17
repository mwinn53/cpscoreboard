"""The order teams worked the images in (#79), inferred from the 5-minute history.

A team's order is the order in which it first scored on each image. The history has a
point every 5 minutes and teams split up, so images whose first points came within one
check of each other count as started **together**. Only teams that scored on every image
are compared: a team that never scored on one is weaker for other reasons and has no
complete order. An image that fewer than half the teams ever scored on (a stray in the
data) is left out.

The score by first image, and by full order, is compared with a Kruskal–Wallis test
(Holm-adjusted across the two). It is observational: strong teams may choose differently,
so a difference doesn't show that the order caused it.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import analysis_stats as stats
from .analysis_pace import image_marks
from .analysis_store import TeamRow

TOGETHER = 7.5      # minutes: one 5-minute check apart, allowing for uneven checks, but not two
MIN_TEAMS = 20      # teams with a complete order
MIN_GROUP = 5       # teams in a group before it's tested
TOP_ORDERS = 8      # orders listed
SEVERAL = "Several together"


@dataclass
class OrderGroup:
    label: str
    teams: list[TeamRow]
    score: Any                              # Describe
    ci: tuple[float, float] | None          # 95% bootstrap interval of the median
    share: float                            # of the teams compared
    top_share: float                        # of the top quarter


@dataclass
class OurOrder:
    team: str
    label: str
    order: str
    start: str
    missing: list[str]                      # images it never scored on


@dataclass
class ImageOrder:
    images: list[str]                       # the images whose order is compared
    teams: int                              # teams compared
    timed: int                              # teams with any image history
    top_n: int
    cut: float                              # the score that puts a team in the top quarter
    starts: list[OrderGroup]                # by first image, most teams first
    orders: list[OrderGroup]                # the most common full orders
    order_count: int                        # distinct orders in the field
    start_test: stats.KruskalWallis | None
    order_test: stats.KruskalWallis | None
    start_p: float | None = None            # Holm-adjusted
    order_p: float | None = None
    ours: list[OurOrder] = field(default_factory=list)

    @property
    def tested_starts(self) -> list[OrderGroup]:
        return [g for g in self.starts if len(g.teams) >= MIN_GROUP]


def steps(first: dict[str, float]) -> list[list[str]]:
    """Images in the order of their first points; those within one check of a step's first image share the step."""
    out: list[list[str]] = []
    began = 0.0
    for image, at in sorted(first.items(), key=lambda x: (x[1], x[0])):
        if out and at - began <= TOGETHER:
            out[-1].append(image)
        else:
            out.append([image])
            began = at
    return [sorted(s) for s in out]


def order_text(order: list[list[str]]) -> str:
    return " → ".join(" + ".join(s) for s in order)


def start_text(order: list[list[str]]) -> str:
    return order[0][0] if len(order[0]) == 1 else SEVERAL


def image_order(r, timeline: list[tuple[str, str, datetime, float]]) -> ImageOrder | None:
    from .analysis import describe
    marks = image_marks(timeline)
    seen = Counter(i for m in marks.values() for i in m)
    images = sorted(i for i, n in seen.items() if 2 * n >= len(marks))
    if len(images) < 2:
        return None
    marks = {team: kept for team, m in marks.items() if (kept := {i: v for i, v in m.items() if i in images})}
    orders = {team: steps({i: at for i, (at, _) in m.items()}) for team, m in marks.items()}
    compared = [t for t in r.teams if len(marks.get(t.team_number, {})) == len(images)]
    if len(compared) < MIN_TEAMS:
        return None
    cut = r.pace.cut if r.pace else describe(t.score for t in compared).q3
    top = {t.team_number for t in compared if t.score >= cut}

    def groups(text) -> list[OrderGroup]:
        by: dict[str, list[TeamRow]] = defaultdict(list)
        for t in compared:
            by[text(orders[t.team_number])].append(t)
        return [OrderGroup(label, teams, describe(t.score for t in teams),
                           stats.bootstrap_median([t.score for t in teams]) if len(teams) >= MIN_GROUP else None,
                           len(teams) / len(compared),
                           sum(1 for t in teams if t.team_number in top) / len(top) if top else 0.0)
                for label, teams in sorted(by.items(), key=lambda x: (-len(x[1]), x[0]))]

    def test(gs: list[OrderGroup]) -> stats.KruskalWallis | None:
        return stats.kruskal_wallis([[t.score for t in g.teams] for g in gs if len(g.teams) >= MIN_GROUP])

    starts, full = groups(start_text), groups(order_text)
    out = ImageOrder(images, len(compared), len(marks), len(top), cut, starts, full[:TOP_ORDERS], len(full),
                     test(starts), test(full))
    tested = [k for k in ("start", "order") if getattr(out, f"{k}_test")]
    for k, p in zip(tested, stats.holm([getattr(out, f"{k}_test").p for k in tested])):
        setattr(out, f"{k}_p", p)
    for res in r.ems:
        number = res.team.team_number
        if number in orders:
            o = orders[number]
            out.ours.append(OurOrder(number, res.label, order_text(o), start_text(o),
                                     [i for i in images if i not in marks[number]]))
    return out
