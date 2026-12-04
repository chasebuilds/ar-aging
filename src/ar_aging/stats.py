"""Evaluation statistics written from scratch: AUC, Brier score, calibration table, and a small
L2-regularised logistic regression fitted by Newton's method (IRLS) in pure Python."""

from __future__ import annotations

import math


def sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def logit(p: float, eps: float = 1e-6) -> float:
    p = min(max(p, eps), 1 - eps)
    return math.log(p / (1 - p))


def auc(y: list[int], s: list[float]) -> float:
    """Area under the ROC curve via the Mann-Whitney U statistic with average ranks for ties.

    Equals the probability that a random positive scores above a random negative, ties counting half.
    """
    if len(y) != len(s):
        raise ValueError("y and s differ in length")
    n_pos = sum(1 for v in y if v == 1)
    n_neg = len(y) - n_pos
    if n_pos == 0 or n_neg == 0:
        raise ValueError("AUC needs at least one positive and one negative")
    order = sorted(range(len(s)), key=lambda i: s[i])
    ranks = [0.0] * len(s)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and s[order[j + 1]] == s[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1  # 1-based average rank of the tie group
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    rank_sum = sum(r for r, v in zip(ranks, y, strict=True) if v == 1)
    return (rank_sum - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg)


def brier(y: list[int], p: list[float]) -> float:
    return sum((pi - yi) ** 2 for yi, pi in zip(y, p, strict=True)) / len(y)


def calibration_table(y: list[int], p: list[float], bins: int = 10) -> list[dict]:
    """Equal-width probability bins. Each row: range, count, mean predicted, observed rate."""
    rows = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, pi in enumerate(p) if (lo <= pi < hi) or (b == bins - 1 and pi == 1.0)]
        if not idx:
            continue
        rows.append({
            "lo": lo, "hi": hi, "n": len(idx),
            "mean_pred": sum(p[i] for i in idx) / len(idx),
            "observed": sum(y[i] for i in idx) / len(idx),
        })
    return rows


def ece(y: list[int], p: list[float], bins: int = 10) -> float:
    """Expected calibration error: count-weighted mean |predicted - observed| over the bins."""
    n = len(y)
    return sum(r["n"] / n * abs(r["mean_pred"] - r["observed"]) for r in calibration_table(y, p, bins))


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting. Small dense systems only."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[piv][c]) < 1e-12:
            raise ValueError("singular matrix")
        m[c], m[piv] = m[piv], m[c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            if f:
                for k in range(c, n + 1):
                    m[r][k] -= f * m[c][k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (m[r][n] - sum(m[r][k] * x[k] for k in range(r + 1, n))) / m[r][r]
    return x


def fit_logistic(x: list[list[float]], y: list[int], l2: float = 1.0, max_iter: int = 50,
                 tol: float = 1e-8) -> list[float]:
    """Fit weights [intercept, w1..wd] maximising log-likelihood - l2/2 * |w|^2 (intercept unpenalised)."""
    d = len(x[0]) + 1
    w = [0.0] * d
    for _ in range(max_iter):
        g = [0.0] * d
        h = [[0.0] * d for _ in range(d)]
        for row, yi in zip(x, y, strict=True):
            z = [1.0, *row]
            p = sigmoid(sum(wi * zi for wi, zi in zip(w, z, strict=True)))
            r = yi - p
            s = p * (1 - p)
            for i in range(d):
                g[i] += r * z[i]
                si = s * z[i]
                hi = h[i]
                for j in range(i, d):
                    hi[j] += si * z[j]
        for i in range(d):
            for j in range(i):
                h[i][j] = h[j][i]
        for i in range(1, d):
            g[i] -= l2 * w[i]
            h[i][i] += l2
        h[0][0] += 1e-9
        step = _solve(h, g)
        w = [wi + si for wi, si in zip(w, step, strict=True)]
        if max(abs(s) for s in step) < tol:
            break
    return w
