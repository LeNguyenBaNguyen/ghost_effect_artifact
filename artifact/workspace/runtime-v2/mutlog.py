"""Instrumentation for mutants.py: counts how often a mutated code path ran.

A mutant's patched source calls `_hit()` exactly where its behaviour departs
from the original (for a store mutant: after the mutated transaction has
committed).  Every execution in a trial counts, including the audit's own
`pending()` call on the reopened store when the mutant is a fault in
`pending()`: that restart-time call is what invariant I5 is about.
"""
HITS = 0


def hit(n: int = 1) -> None:
    global HITS
    HITS += n


def reset() -> None:
    global HITS
    HITS = 0
