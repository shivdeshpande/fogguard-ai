"""Deterministic connection-risk model.

P(miss) = P(A + T > D)
  A: inbound arrival at the interchange ~ Normal(scheduled + delay, sigma)
  T: platform transfer time (passenger configurable, optional uncertainty)
  D: onward departure time

Sigma grows with fog (low visibility) and with the age of the last train report,
so patchy or stale data automatically widens the uncertainty.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime

from . import timeutil as tu

BASE_SIGMA_MIN = 8.0
STALE_SIGMA_PER_MIN = 0.5
MAX_SIGMA_MIN = 45.0

BANDS = [(0.30, "low"), (0.70, "medium"), (1.01, "high")]
BAND_ORDER = {"low": 0, "medium": 1, "high": 2}


def normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def fog_sigma(visibility_m: float | None) -> float:
    """Extra delay uncertainty (minutes) from fog near the interchange."""
    if visibility_m is None:
        return 0.0
    if visibility_m < 200:
        return 5.0
    if visibility_m < 500:
        return 3.0
    if visibility_m < 1000:
        return 1.0
    return 0.0


def fog_level(visibility_m: float | None) -> str:
    if visibility_m is None:
        return "unknown"
    if visibility_m < 200:
        return "dense"
    if visibility_m < 500:
        return "thick"
    if visibility_m < 1000:
        return "moderate"
    return "clear"


def delay_sigma(visibility_m: float | None, data_age_min: float, arrived: bool = False) -> float:
    if arrived:
        return 0.0
    s = BASE_SIGMA_MIN + fog_sigma(visibility_m) + STALE_SIGMA_PER_MIN * max(0.0, data_age_min)
    return min(s, MAX_SIGMA_MIN)


def band(p: float) -> str:
    for limit, name in BANDS:
        if p < limit:
            return name
    return "high"


@dataclass
class RiskEstimate:
    p_miss: float
    band: str
    eta: str             # point estimate of inbound arrival (ISO)
    cutoff: str          # latest feasible inbound arrival (ISO)
    departure: str       # onward departure (ISO)
    sigma_min: float
    slack_min: float     # departure - (eta + transfer); negative means late on point ETA

    def to_dict(self) -> dict:
        d = asdict(self)
        d["p_miss"] = round(self.p_miss, 4)
        d["sigma_min"] = round(self.sigma_min, 1)
        d["slack_min"] = round(self.slack_min, 1)
        return d


def miss_probability(eta: datetime, sigma_min: float, transfer_min: float,
                     departure: datetime, transfer_sigma_min: float = 0.0) -> float:
    margin = tu.minutes_between(eta, departure) - transfer_min  # D - T - mu_A
    total_sigma = math.sqrt(sigma_min ** 2 + transfer_sigma_min ** 2)
    if total_sigma <= 1e-9:
        return 0.0 if margin >= 0 else 1.0
    return 1.0 - normal_cdf(margin / total_sigma)


def estimate(eta: datetime, sigma_min: float, transfer_min: float, departure: datetime,
             transfer_sigma_min: float = 0.0) -> RiskEstimate:
    p = miss_probability(eta, sigma_min, transfer_min, departure, transfer_sigma_min)
    cutoff = tu.add_min(departure, -transfer_min)
    slack = tu.minutes_between(tu.add_min(eta, transfer_min), departure)
    return RiskEstimate(p_miss=p, band=band(p), eta=tu.iso(eta), cutoff=tu.iso(cutoff),
                        departure=tu.iso(departure), sigma_min=sigma_min, slack_min=slack)


def fmt_pct(p: float) -> str:
    if p < 0.01:
        return "<1%"
    if p > 0.99:
        return ">99%"
    return f"{round(p * 100)}%"
