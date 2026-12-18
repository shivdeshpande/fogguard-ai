from fogguard import risk as rk
from fogguard import timeutil as tu

SD = "2026-12-18"


def test_worked_example_from_proposal_is_91_percent():
    # ETA 08:20 + 55 = 09:15, sigma 15, transfer 15, departure 09:10 -> P(delay > 35) ~ 91%
    eta = tu.parse("09:15", SD)
    p = rk.miss_probability(eta, 15, 15, tu.parse("09:10", SD))
    assert abs(p - 0.909) < 0.005


def test_sigma_grows_with_fog_and_staleness():
    clear = rk.delay_sigma(5000, 0)
    fog = rk.delay_sigma(140, 0)
    stale_fog = rk.delay_sigma(140, 4)
    assert clear < fog < stale_fog
    assert stale_fog == 15  # 8 base + 5 dense fog + 0.5*4 min
    assert rk.delay_sigma(140, 1000) == rk.MAX_SIGMA_MIN
    assert rk.delay_sigma(140, 30, arrived=True) == 0


def test_actual_arrival_is_deterministic():
    eta = tu.parse("09:31", SD)
    assert rk.miss_probability(eta, 0, 15, tu.parse("10:40", SD)) == 0.0
    assert rk.miss_probability(eta, 0, 15, tu.parse("09:40", SD)) == 1.0


def test_bands_and_formatting():
    assert rk.band(0.1) == "low" and rk.band(0.5) == "medium" and rk.band(0.91) == "high"
    assert rk.fmt_pct(0.001) == "<1%" and rk.fmt_pct(0.909) == "91%"
