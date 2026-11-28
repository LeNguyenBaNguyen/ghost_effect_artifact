"""gx: a small runtime for the lifetime of a consequential mobile action.

See API.md for how a device harness calls it, RESULTS.md for what was measured.
"""
from .adapter import ActionSpec, Adapter, Observation, default_normalise, source_groups
from .certify import certify, clopper_pearson_upper, min_n, write_certificate
from .events import EventBus
from .gateway import (HOOKS, ActionNotAllowed, AuthorityResult, Crash, DispatchResult, Gateway, Proposal, Reading,
                      counting_hook, raise_at, sigkill_at)
from .policy import RULES, Policy, PolicyError, PolicyRunner, Trajectory, Wait, active, passive, run
from .scheduler import Backoff, Scheduler, SchedulerReport, event_driven, fixed
from .store import (CONFIRMED, MAY_HAVE_DISPATCHED, PENDING, PREPARED, REISSUE_AUTHORIZED, UNRESOLVED, EvidenceError,
                    IllegalTransition, PermitError, Store, StoreError, UnknownEffect)

__version__ = "0.1.0"
