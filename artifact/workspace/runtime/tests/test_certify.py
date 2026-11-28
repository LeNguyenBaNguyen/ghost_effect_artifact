import json
import math
import os
import tempfile
import unittest

import _util  # noqa: F401  (puts the package on sys.path)

from gx import certify, clopper_pearson_upper, min_n, write_certificate
from gx.certify import binom_cdf


def rec(i, context="c", dup=0, fc=0, h="h", status="CONFIRMED"):
    return {"effect_id": "e%s-%d" % (context, i), "context": context, "policy_hash": h, "dup": dup,
            "false_completion": fc, "status": status}


class ClopperPearsonTest(unittest.TestCase):
    def test_known_values(self):
        # 0 of 36 and 1 of 54 at one-sided 97.5% are just under 0.10; 0 of 299 at 95% is just under 0.01
        self.assertLess(clopper_pearson_upper(0, 36, 0.975), 0.10)
        self.assertGreater(clopper_pearson_upper(0, 36, 0.975), 0.097)
        self.assertGreater(clopper_pearson_upper(0, 35, 0.975), 0.10)
        self.assertLess(clopper_pearson_upper(1, 54, 0.975), 0.10)
        self.assertGreater(clopper_pearson_upper(1, 54, 0.975), 0.098)
        self.assertGreater(clopper_pearson_upper(1, 53, 0.975), 0.10)
        self.assertLess(clopper_pearson_upper(0, 299, 0.95), 0.01)
        self.assertGreater(clopper_pearson_upper(0, 299, 0.95), 0.0099)
        self.assertGreater(clopper_pearson_upper(0, 298, 0.95), 0.01)

    def test_closed_form_for_zero_failures(self):
        for n in (1, 5, 36, 299, 5000):
            for conf in (0.9, 0.95, 0.975, 0.999):
                self.assertAlmostEqual(clopper_pearson_upper(0, n, conf), 1 - (1 - conf) ** (1 / n), places=12)

    def test_bound_solves_the_binomial_tail(self):
        for k, n, conf in ((1, 54, 0.975), (3, 60, 0.95), (10, 100, 0.99), (59, 60, 0.9)):
            p = clopper_pearson_upper(k, n, conf)
            exact = sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k + 1))
            self.assertAlmostEqual(exact, 1 - conf, places=9)
            self.assertAlmostEqual(binom_cdf(k, n, p), exact, places=12)

    def test_monotone_and_edges(self):
        self.assertEqual(clopper_pearson_upper(0, 0, 0.95), 1.0)
        self.assertEqual(clopper_pearson_upper(7, 7, 0.95), 1.0)
        self.assertLess(clopper_pearson_upper(0, 60, 0.975), clopper_pearson_upper(1, 60, 0.975))
        self.assertLess(clopper_pearson_upper(1, 61, 0.975), clopper_pearson_upper(1, 60, 0.975))
        self.assertLess(clopper_pearson_upper(1, 60, 0.95), clopper_pearson_upper(1, 60, 0.975))
        for bad in ((-1, 5, 0.9), (6, 5, 0.9), (1, 5, 1.0), (1, 5, 0.0)):
            with self.assertRaises(ValueError):
                clopper_pearson_upper(*bad)

    def test_min_n(self):
        self.assertEqual(min_n(0.10, 0.025, 0), 36)
        self.assertEqual(min_n(0.10, 0.025, 1), 54)
        self.assertEqual(min_n(0.01, 0.05, 0), 299)
        for budget, delta, k in ((0.10, 0.025, 2), (0.05, 0.0125, 0), (0.2, 0.05, 3)):
            n = min_n(budget, delta, k)
            self.assertLessEqual(clopper_pearson_upper(k, n, 1 - delta), budget)
            self.assertGreater(clopper_pearson_upper(k, n - 1, 1 - delta), budget)


class CertifyTest(unittest.TestCase):
    def test_pass_at_36_and_fail_at_35(self):
        cert = certify([rec(i) for i in range(36)], 0.10, 0.10, delta=0.05)
        self.assertTrue(cert["pass"])
        self.assertEqual((cert["tests"], cert["delta_per_test"], cert["policy_hash"]), (2, 0.025, "h"))
        self.assertEqual({c["loss"] for c in cert["cells"]}, {"dup", "false_completion"})
        self.assertTrue(all(abs(c["confidence"] - 0.975) < 1e-12 and c["n"] == 36 and c["failures"] == 0 for c in cert["cells"]))
        self.assertFalse(certify([rec(i) for i in range(35)], 0.10, 0.10)["pass"])

    def test_one_failure_needs_54(self):
        rows = lambda n: [rec(i, dup=1 if i == 0 else 0) for i in range(n)]
        self.assertFalse(certify(rows(53), 0.10, 0.10)["pass"])
        cert = certify(rows(54), 0.10, 0.10)
        self.assertTrue(cert["pass"])
        dup = next(c for c in cert["cells"] if c["loss"] == "dup")
        self.assertEqual((dup["observed_failures"], dup["censored"], dup["failures"]), (1, 0, 1))

    def test_unknown_truth_counts_as_a_failure_for_that_loss_only(self):
        rows = [rec(i) for i in range(60)]
        rows[3]["dup"] = None
        rows[4]["false_completion"] = None
        rows[5]["false_completion"] = None
        cert = certify(rows, 0.10, 0.10)
        cell = {c["loss"]: c for c in cert["cells"]}
        self.assertEqual((cell["dup"]["censored"], cell["dup"]["failures"], cell["dup"]["pass"]), (1, 1, True))
        self.assertEqual((cell["false_completion"]["censored"], cell["false_completion"]["failures"]), (2, 2))
        self.assertEqual(cell["false_completion"]["upper_bound"], clopper_pearson_upper(2, 60, 0.975))
        self.assertFalse(cell["false_completion"]["pass"])
        self.assertFalse(cert["pass"])

    def test_confidence_is_split_over_losses_and_contexts(self):
        rows = [rec(i, "a") for i in range(36)] + [rec(i, "b") for i in range(36)]
        cert = certify(rows, 0.10, 0.10, delta=0.05)
        self.assertEqual((cert["tests"], cert["delta_per_test"]), (4, 0.0125))
        self.assertFalse(cert["pass"])                       # 36 per context is not enough once there are two contexts
        n = min_n(0.10, 0.0125, 0)
        rows = [rec(i, "a") for i in range(n)] + [rec(i, "b") for i in range(n)]
        self.assertTrue(certify(rows, 0.10, 0.10, delta=0.05)["pass"])

    def test_separate_budgets(self):
        rows = [rec(i, fc=1 if i < 3 else 0) for i in range(60)]
        cert = certify(rows, alpha=0.10, beta=0.20)
        cell = {c["loss"]: c for c in cert["cells"]}
        self.assertEqual((cell["dup"]["budget"], cell["false_completion"]["budget"]), (0.10, 0.20))
        self.assertTrue(cert["pass"])
        self.assertFalse(certify(rows, alpha=0.10, beta=0.10)["pass"])

    def test_declared_context_without_records_fails(self):
        cert = certify([rec(i, "a") for i in range(100)], 0.10, 0.10, contexts=("a", "b"))
        self.assertFalse(cert["pass"])
        self.assertEqual([c["upper_bound"] for c in cert["cells"] if c["context"] == "b"], [1.0, 1.0])
        with self.assertRaises(ValueError):
            certify([rec(i, "z") for i in range(5)], 0.10, 0.10, contexts=("a",))

    def test_one_frozen_policy_one_record_per_effect(self):
        with self.assertRaises(ValueError):
            certify([rec(1), rec(2, h="other")], 0.10, 0.10)
        with self.assertRaises(ValueError):
            certify([rec(1), rec(2)], 0.10, 0.10, policy_hash="other")
        with self.assertRaises(ValueError):
            certify([rec(1), rec(1)], 0.10, 0.10)
        with self.assertRaises(ValueError):
            certify([dict(rec(1), dup=2)], 0.10, 0.10)
        with self.assertRaises(ValueError):
            certify([dict(rec(1), dup=True)], 0.10, 0.10)
        with self.assertRaises(ValueError):
            certify([], 0.10, 0.10)

    def test_certificate_json(self):
        cert = certify([rec(i, status="CONFIRMED" if i else "UNRESOLVED") for i in range(40)], 0.10, 0.10, horizon_s=120)
        for key in ("policy_hash", "alpha", "beta", "delta", "cells", "pass", "n_records", "certificate_sha256"):
            self.assertIn(key, cert)
        self.assertEqual(cert["status_counts"], {"CONFIRMED": 39, "UNRESOLVED": 1})
        d = tempfile.mkdtemp()
        path = os.path.join(d, "cert.json")
        write_certificate(cert, path)
        with open(path) as fh:
            self.assertEqual(json.load(fh), json.loads(json.dumps(cert)))
        self.assertEqual(cert, certify([rec(i, status="CONFIRMED" if i else "UNRESOLVED") for i in range(40)], 0.10, 0.10, horizon_s=120))


if __name__ == "__main__":
    unittest.main()
