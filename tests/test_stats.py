import random

import pytest

from ar_aging.stats import auc, brier, calibration_table, ece, fit_logistic, sigmoid


def brute_force_auc(y, s):
    pos = [v for v, t in zip(s, y, strict=True) if t == 1]
    neg = [v for v, t in zip(s, y, strict=True) if t == 0]
    wins = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


@pytest.mark.parametrize("seed", range(40))
def test_auc_matches_pairwise_count(seed):
    rng = random.Random(seed)
    n = rng.randint(2, 80)
    y = [rng.randint(0, 1) for _ in range(n)]
    y[0], y[1] = 0, 1
    s = [round(rng.random(), rng.choice([1, 2, 6])) for _ in range(n)]  # rounding forces ties
    assert auc(y, s) == pytest.approx(brute_force_auc(y, s), abs=1e-12)


def test_auc_known_values():
    assert auc([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9]) == 1.0
    assert auc([0, 0, 1, 1], [0.9, 0.8, 0.2, 0.1]) == 0.0
    assert auc([0, 1], [0.5, 0.5]) == 0.5
    assert auc([0, 1, 0, 1], [0.1, 0.4, 0.5, 0.8]) == 0.75
    with pytest.raises(ValueError):
        auc([1, 1], [0.1, 0.2])


def test_brier_and_calibration():
    assert brier([1, 0], [1.0, 0.0]) == 0.0
    assert brier([1, 0], [0.5, 0.5]) == 0.25
    rows = calibration_table([0, 1, 1, 0], [0.05, 0.95, 1.0, 0.5])
    assert [r["n"] for r in rows] == [1, 1, 2]
    assert rows[-1]["observed"] == 1.0
    assert ece([1, 0], [1.0, 0.0]) == 0.0


def test_logistic_fit_reaches_stationary_point():
    rng = random.Random(3)
    x = [[rng.gauss(0, 1), rng.gauss(0, 1)] for _ in range(400)]
    y = [1 if rng.random() < sigmoid(0.5 + 2 * a - 1 * b) else 0 for a, b in x]
    w = fit_logistic(x, y, l2=1.0)
    assert w[1] > 1.2 and w[2] < -0.5
    # Penalised gradient is zero at the optimum
    g = [0.0, 0.0, 0.0]
    for row, yi in zip(x, y, strict=True):
        p = sigmoid(w[0] + w[1] * row[0] + w[2] * row[1])
        for i, z in enumerate([1.0, *row]):
            g[i] += (yi - p) * z
    g[1] -= w[1]
    g[2] -= w[2]
    assert max(abs(v) for v in g) < 1e-6
