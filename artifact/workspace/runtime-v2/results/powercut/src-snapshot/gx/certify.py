"""gx.certify: whole-policy certification (reframe.md Section 6).

Unit: one logical effect with its whole recovery trajectory.  Losses:

    dup               a controller-authorised dispatch created a second instance of an effect
                      whose first attempt applied by the horizon            (budget alpha)
    false_completion  the runtime reported CONFIRMED and the goal predicate is false at the
                      horizon by server truth                               (budget beta)

Bound: one-sided Clopper-Pearson upper bound per (loss, context), with the
joint confidence 1 - delta split evenly over all (loss, context) pairs
(Bonferroni).  Censoring: a record whose truth is unknown at the horizon
(`None`) counts as a failure for that loss.  A failed certificate is reported;
nothing here retunes a policy.

Standard library only: the bound is found by bisection on the binomial tail.
"""
from __future__ import annotations

import hashlib
import json
import math

LOSSES = ("dup", "false_completion")


def binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p), summed in log space."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    log_p, log_q = math.log(p), math.log1p(-p)
    terms = [math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * log_p + (n - i) * log_q)
             for i in range(k + 1)]
    return min(1.0, math.fsum(terms))


def clopper_pearson_upper(failures: int, n: int, confidence: float) -> float:
    """One-sided upper confidence bound on a binomial proportion.

    The largest p with P(X <= failures | n, p) >= 1 - confidence.  With n = 0
    nothing is known and the bound is 1."""
    if not (0.0 < confidence < 1.0):
        raise ValueError("confidence must be in (0, 1)")
    if failures < 0 or n < 0 or failures > n:
        raise ValueError("need 0 <= failures <= n")
    if n == 0 or failures == n:
        return 1.0
    target = 1.0 - confidence
    lo, hi = failures / n, 1.0
    for _ in range(200):                      # binom_cdf is decreasing in p
        mid = (lo + hi) / 2.0
        if binom_cdf(failures, n, mid) > target:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-15:
            break
    return hi                                  # the conservative end of the bracket


def min_n(budget: float, delta: float, failures: int = 0, n_max: int = 10_000_000) -> int:
    """Smallest n such that `failures` observed failures in n trajectories give
    a one-sided Clopper-Pearson upper bound <= `budget` at confidence 1 - delta."""
    if not (0.0 < budget < 1.0) or not (0.0 < delta < 1.0) or failures < 0:
        raise ValueError("need 0 < budget < 1, 0 < delta < 1, failures >= 0")
    ok = lambda n: n > failures and clopper_pearson_upper(failures, n, 1.0 - delta) <= budget
    hi = max(failures + 1, 1)
    while not ok(hi):
        hi *= 2
        if hi > n_max:
            raise ValueError("no n <= %d meets the budget" % n_max)
    lo = hi // 2
    while hi - lo > 1:                         # the bound is decreasing in n for fixed failures
        mid = (lo + hi) // 2
        if ok(mid):
            hi = mid
        else:
            lo = mid
    return hi


def certify(records, alpha: float, beta: float, delta: float = 0.05, policy_hash: str = None, contexts=None,
            horizon_s=None, note: str = "") -> dict:
    """Bound both losses per context and return the certificate (a JSON-ready dict).

    records   iterable of {effect_id, context, policy_hash, dup: 0|1|None,
              false_completion: 0|1|None, status, ...}; None = truth unknown at
              the horizon = a failure for that loss.
    contexts  the contexts certified together.  Declare them up front so that
              the confidence split does not depend on the data; a declared
              context with no records fails (bound 1).  Default: those present.
    """
    records = list(records)
    hashes = {r.get("policy_hash") for r in records}
    if policy_hash is None:
        if len(hashes) != 1:
            raise ValueError("records carry %d policy hashes; a certificate is for one frozen policy" % len(hashes))
        policy_hash = next(iter(hashes))
    elif hashes - {policy_hash}:
        raise ValueError("records from another policy: %s" % sorted(str(h) for h in hashes - {policy_hash}))
    if not policy_hash:
        raise ValueError("a certificate needs the policy hash")
    seen = set()
    for r in records:
        if r["effect_id"] in seen:
            raise ValueError("effect %r appears twice; the unit is one logical effect" % (r["effect_id"],))
        seen.add(r["effect_id"])
        for loss in LOSSES:
            if r.get(loss, None) not in (0, 1, None) or isinstance(r.get(loss), bool):
                raise ValueError("%s must be 0, 1 or None in record %r" % (loss, r["effect_id"]))
    present = sorted({r["context"] for r in records})
    contexts = list(contexts) if contexts is not None else present
    if set(present) - set(contexts):
        raise ValueError("records in undeclared contexts: %s" % sorted(set(present) - set(contexts)))
    if not contexts:
        raise ValueError("nothing to certify")
    budgets = {"dup": alpha, "false_completion": beta}
    n_tests = len(LOSSES) * len(contexts)
    delta_each = delta / n_tests
    cells, ok = [], True
    for context in contexts:
        rows = [r for r in records if r["context"] == context]
        for loss in LOSSES:
            observed = sum(1 for r in rows if r.get(loss) == 1)
            censored = sum(1 for r in rows if r.get(loss) is None)
            failures = observed + censored
            bound = clopper_pearson_upper(failures, len(rows), 1.0 - delta_each)
            passed = bool(rows) and bound <= budgets[loss]
            ok = ok and passed
            cells.append({"context": context, "loss": loss, "n": len(rows), "observed_failures": observed,
                          "censored": censored, "failures": failures, "upper_bound": bound,
                          "budget": budgets[loss], "confidence": 1.0 - delta_each, "pass": passed})
    statuses = {}
    for r in records:
        statuses[str(r.get("status"))] = statuses.get(str(r.get("status")), 0) + 1
    cert = {"schema": "gx.certificate/1", "policy_hash": policy_hash, "alpha": alpha, "beta": beta, "delta": delta,
            "delta_per_test": delta_each, "tests": n_tests, "contexts": contexts, "n_records": len(records),
            "status_counts": statuses, "cells": cells, "pass": ok, "horizon_s": horizon_s,
            "method": "one-sided Clopper-Pearson upper bound per (loss, context); delta split evenly (Bonferroni); "
                      "unknown truth at the horizon counted as a failure",
            "note": note}
    cert["certificate_sha256"] = hashlib.sha256(
        json.dumps(cert, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return cert


def write_certificate(cert: dict, path) -> None:
    with open(path, "w") as fh:
        json.dump(cert, fh, indent=2, sort_keys=True)
        fh.write("\n")
