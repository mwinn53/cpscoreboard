"""What drives the total score (#80): a simple model of a round, for coaches.

The **components** are each image's completion (found ÷ items; 0 when a team never
opened it), the Cisco score and play time. The model is a linear regression on
**ranks**, so a few extreme scores don't steer it:

* ``beta``: the standardized effect: how many standard deviations a team's place in
  the score ranking moves when its place on that component moves by one, with the
  other components held the same;
* ``share``: the part of the spread in the score ranking credited to the component. The
  components go together (strong teams do well on everything), so a component's credit
  is its average gain in R² over every order of adding the components (the Shapley or
  LMG decomposition); the shares add up to the model's R².

Both have 95% bootstrap intervals (teams resampled, seeded). The total is the sum of the
images and Cisco, so a high R² is expected: the model says *where* the differences
between teams came from, not what causes them.

**Marginal points** come from the images themselves, not the model: the items between
the field's median and its top quarter, and what those items are worth.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field

import numpy as np

from . import analysis_stats as stats
from .analysis_focus import CISCO, points_per_item

PLAY_TIME = "Play time"
REPS = 500
MIN_TEAMS = 30       # and at least 10 teams per component
MAX_PARTS = 9        # every subset of components is fitted, so 2^n models
RIDGE = 1e-6         # keeps two components that rank the teams identically solvable


@dataclass
class Component:
    name: str
    kind: str                           # image, cisco or time
    beta: float
    beta_ci: tuple[float, float]
    share: float
    share_ci: tuple[float, float]


@dataclass
class Margin:
    """From the field's median to its top quarter on one image."""
    image: str
    median: float                       # items found (0 for teams that never opened it)
    top: float
    per_item: float | None              # points per item among teams that found more than the median

    @property
    def items(self) -> float:
        return max(0.0, self.top - self.median)

    @property
    def points(self) -> float:
        return self.items * (self.per_item or 0.0)


@dataclass
class Drivers:
    teams: int
    r2: float
    components: list[Component]         # largest share first
    lead_sure: bool                     # the largest share beat the next one in 95% of the resamples
    margins: list[Margin] = field(default_factory=list)   # most points per item first

    def get(self, kind: str) -> Component | None:
        return next((c for c in self.components if c.kind == kind), None)


def _fit(corr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Standardized effects and shares of R² from correlation matrices (batch, p + 1, p + 1); the score is last."""
    b, p = corr.shape[0], corr.shape[1] - 1
    r2 = np.zeros((1 << p, b))
    beta = np.zeros((b, p))
    for s in range(1, 1 << p):
        idx = [j for j in range(p) if s >> j & 1]
        xx = corr[:, idx][:, :, idx] + RIDGE * np.eye(len(idx))
        xy = corr[:, idx, p]
        coef = np.linalg.solve(xx, xy[..., None])[..., 0]
        r2[s] = (coef * xy).sum(axis=1)
        if len(idx) == p:
            beta = coef
    share = np.zeros((b, p))
    for j in range(p):
        for s in range(1 << p):
            if not s >> j & 1:
                k = s.bit_count()
                weight = math.factorial(k) * math.factorial(p - k - 1) / math.factorial(p)
                share[:, j] += weight * (r2[s | 1 << j] - r2[s])
    return beta, share


def _corr(z: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """The correlation matrix with each team counted ``counts`` times; a constant column correlates with nothing."""
    n = counts.sum()
    m = counts @ z / n
    c = (z * counts[:, None]).T @ z / n - np.outer(m, m)
    sd = np.sqrt(np.clip(np.diag(c), 0, None))
    ok = sd > 1e-9
    safe = np.where(ok, sd, 1.0)
    out = c / np.outer(safe, safe) * np.outer(ok, ok)
    np.fill_diagonal(out, 1.0)
    return out


def _interval(v: np.ndarray) -> tuple[float, float]:
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def _margins(r) -> list[Margin]:
    out = []
    for img in r.images:
        if not img.total_items:
            continue
        rows = [row for t in r.teams if (row := r.by_team.get(t.team_number, {}).get(img.name))]
        found = [row.found or 0 for row in rows] + [0] * (len(r.teams) - len(rows))
        if len(found) < 4:
            continue
        _, median, top = statistics.quantiles(found, n=4, method="inclusive")
        if top > median:        # not a stray image most of the field never had
            out.append(Margin(img.name, median, top, points_per_item(rows, more_than=median)))
    return sorted(out, key=lambda m: -(m.per_item or 0))


def drivers(r) -> Drivers | None:
    """The model for a round, or None with too few teams or components."""
    teams = r.teams
    timed = [t for t in teams if t.play_time]
    use_time = len(timed) >= 0.8 * len(teams)      # some legacy files have no play times
    if use_time:
        teams = timed
    parts = [(i.name, "image", [r.completion(t.team_number, i.name) or 0.0 for t in teams])
             for i in r.images if i.total_items]
    if r.has_challenge:
        parts.append((CISCO, "cisco", [t.cisco or 0.0 for t in teams]))
    if use_time:
        parts.append((PLAY_TIME, "time", [float(t.play_time) for t in teams]))
    parts = [p for p in parts if len(set(p[2])) > 1]
    n, score = len(teams), [t.score for t in teams]
    if not 2 <= len(parts) <= MAX_PARTS or n < max(MIN_TEAMS, 10 * len(parts)) or len(set(score)) < 2:
        return None
    z = np.column_stack([stats.ranks(v) for _, _, v in parts] + [stats.ranks(score)])
    z = (z - z.mean(axis=0)) / z.std(axis=0)
    rng = np.random.default_rng(stats.SEED)
    resamples = rng.multinomial(n, np.full(n, 1 / n), size=REPS)
    beta, share = _fit(np.stack([_corr(z, np.ones(n))] + [_corr(z, w.astype(float)) for w in resamples]))
    components = [Component(name, kind, float(beta[0, j]), _interval(beta[1:, j]), float(share[0, j]),
                            _interval(share[1:, j])) for j, (name, kind, _) in enumerate(parts)]
    order = np.argsort(-share[0])
    lead_sure = bool((share[1:, order[0]] > share[1:, order[1]]).mean() >= 0.95)
    return Drivers(n, float(share[0].sum()), sorted(components, key=lambda c: -c.share), lead_sure, _margins(r))
