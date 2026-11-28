import unittest

import _util  # noqa: F401

import identity_eval as I
from gx import default_normalise


class NormaliserTest(unittest.TestCase):
    def test_lowercase_whitespace_punctuation(self):
        n = lambda **a: default_normalise("op", a)
        self.assertEqual(n(t="  Lunch,  WITH\tBob! "), n(t="lunch with bob"))
        self.assertEqual(n(t="“Lunch”"), n(t="lunch"))
        self.assertEqual(n(a=1, b="x"), n(b="X", a="1"))               # key order and scalar type do not matter
        self.assertNotEqual(n(t="Room 12"), n(t="Room 13"))
        self.assertNotEqual(n(to=["Ann", "Bob"]), n(to=["Bob", "Ann"]))  # list order is kept: reordering is not equated
        self.assertNotEqual(n(t="Cafe Rio"), n(t="Cafe-Rio"))           # a hyphen for a space is not equated
        self.assertIsInstance(n(t="x"), str)

    def test_field_aware_example(self):
        f = I.field_aware_normalise
        self.assertEqual(f("op", {"to": ["Ann", "Bob"], "body": "Hi"}), f("op", {"to": ["bob", "ANN"], "body": "hi!"}))
        self.assertEqual(f("op", {"when": "2026-12-03 14:30"}), f("op", {"when": "03 Dec 2026, 02:30 PM"}))
        self.assertNotEqual(f("op", {"when": "2026-12-03 14:30"}), f("op", {"when": "2026-12-04 14:30"}))


class IdentityEvalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = I.evaluate(seed=7, n_per_category=12)

    def test_seeded_and_complete(self):
        self.assertEqual(self.result, I.evaluate(seed=7, n_per_category=12))
        self.assertNotEqual(I.generate(7, 12), I.generate(8, 12))
        self.assertEqual(self.result["n_cases"], 12 * len(I.CATEGORIES))
        self.assertEqual(set(self.result["arms"]), set(I.ARMS))

    def test_generator_matches_its_labels(self):
        for case in I.generate(7, 30):
            same = default_normalise("op", case["base"]) == default_normalise("op", case["second"])
            cat = case["category"]
            if cat in ("replan_new_key_case", "replan_new_key_whitespace", "distinct_new_key_identical",
                       "distinct_new_key_case_space_punct_only"):
                self.assertTrue(same, case)
            if cat in ("replan_new_key_paraphrased", "replan_new_key_reordered_recipients", "replan_new_key_date_format",
                       "distinct_new_key_one_token", "distinct_new_key_other_recipient"):
                self.assertFalse(same, case)

    def test_rule_1_alone(self):
        arm = self.result["arms"]["rule1_only_default_normaliser"]["per_category"]
        for name, cell in arm.items():
            same_key = self.result["categories"][name]["same_task_key"] and self.result["categories"][name]["slot"] == 0
            self.assertEqual(cell["same_effect"], cell["n"] if same_key else 0, name)
            self.assertEqual(cell["suspected_same"], 0, name)

    def test_rule_2_changes_only_new_key_proposals_with_equal_normalised_content(self):
        one = self.result["arms"]["rule1_only_default_normaliser"]["per_category"]
        two = self.result["arms"]["rules1+2_default_normaliser"]["per_category"]
        self.assertEqual(two["replan_new_key_case"]["wrong_split"], 0)
        self.assertEqual(two["replan_new_key_reordered_recipients"]["wrong_split"], 12)
        self.assertEqual(two["distinct_new_key_identical"]["wrong_merge"], 12)
        self.assertEqual(two["distinct_new_key_one_token"]["wrong_merge"], 0)
        self.assertEqual(two["replan_new_key_after_confirmed"]["wrong_split"], 12)   # rule 2 covers unresolved effects only
        for name in one:
            self.assertEqual(one[name]["same_effect"], two[name]["same_effect"], name)
        totals = self.result["arms"]["rules1+2_default_normaliser"]
        self.assertEqual(totals["should_merge"]["wrong_split"], sum(c["wrong_split"] for c in two.values()))
        self.assertEqual(totals["should_not_merge"]["wrong_merge"], sum(c["wrong_merge"] for c in two.values()))


if __name__ == "__main__":
    unittest.main()
