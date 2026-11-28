"""gx.gateway: the only dispatch path.

    propose()    identity rule of reframe.md Section 4 (the runtime, not the agent, maps a
                 proposal to a logical effect)
    dispatch()   I1 to I3: consume the single-use permit and move the attempt to
                 MAY_HAVE_DISPATCHED in one transaction, commit, and only then tap
    authorize()  the authorities of Section 3.3: native_resume, terminal_absence, user
    observe()    run one `expose` action through the adapter and record the reading
    act()        run one `refresh` or `advance` action (`advance` only under native_resume)
    settle()     PENDING / CONFIRMED / UNRESOLVED status commits

Crash hooks.  `hook(name, context)` is called at each named point so a test or a
device harness can kill the process there:

    before_permit_commit             inside the dispatch transaction, before COMMIT
    after_permit_commit_before_tap   permit consumed and committed, tap not yet sent
    after_tap_before_observation     adapter.dispatch returned, nothing observed yet
    between_observations             after each recorded reading or advance/refresh action
    before_status_commit             inside a status or authority transaction, before COMMIT
    after_status_commit              after that commit

Version 2 adds crash points inside the policy interpreter, the scheduler and the
authority transaction (NEW_HOOKS; HOOKS is unchanged, ALL_HOOKS is both):

    after_reading_before_authority            the readings are recorded; the interpreter is about to ask for
                                              native_resume or terminal_absence
    after_authority_grant_before_new_attempt  inside the authority transaction: the authority row is written,
                                              the new attempt and its permit are not yet
    after_reissue_permit_before_dispatch      the reissue permit is committed; the interpreter has not yet
                                              called dispatch (also on a restart that finds REISSUE_AUTHORIZED)
    after_advance_action_before_record        the adapter ran an advance or refresh action; its row is not yet written
    after_advance_before_reading              the interpreter ran an advance or refresh action; the next reading
                                              has not started
    after_wakeup_before_check                 the scheduler woke up for an effect and has not yet checked it
    after_check_before_reschedule             the scheduler checked an effect; its obligation is not yet rescheduled
    after_expiry_commit_before_notify         an expiry flag and its notice are committed; the callback has not run

and the lifecycle calls abandon(), expire_due(), notices(), ack_notice().

Trust boundary (Section 3.4): this class controls the taps sent through it.  It
cannot see or stop a tap sent around it.
"""
from __future__ import annotations

import os
import signal
import time
from dataclasses import dataclass, field

from .adapter import source_groups
from .store import (ABANDONED, CONFIRMED, MAY_HAVE_DISPATCHED, PENDING, PREPARED, REISSUE_AUTHORIZED, UNRESOLVED,
                    EvidenceError, ExpiredError, IllegalTransition, PermitError, Store, StoreError, canonical_json)

HOOKS = ("before_permit_commit", "after_permit_commit_before_tap", "after_tap_before_observation",
         "between_observations", "before_status_commit", "after_status_commit")
NEW_HOOKS = ("after_reading_before_authority", "after_authority_grant_before_new_attempt",
             "after_reissue_permit_before_dispatch", "after_advance_action_before_record",
             "after_advance_before_reading", "after_wakeup_before_check", "after_check_before_reschedule",
             "after_expiry_commit_before_notify")
ALL_HOOKS = HOOKS + NEW_HOOKS


class ActionNotAllowed(Exception):
    """The action's class or the effect's recorded authority does not allow it."""


@dataclass(frozen=True)
class Proposal:
    effect_id: str            # the logical effect this proposal resolved to (existing handle for rules 1 and 2)
    resolution: str           # "new" | "same_effect" | "suspected_same" | "user_distinct"
    rule: int                 # 1, 2 or 3
    dispatchable: bool        # True only if dispatch(effect_id) may be called for THIS proposal
    status: str               # status of the effect when proposed
    reason: str
    proposal_id: int
    task_key: str
    candidates: tuple = ()    # rule 2: every candidate effect with equal normalised content
    expired: bool = False     # the effect this proposal resolved to is past its deadline
    blocker_expired: bool = False   # rule 2 refused because of an expired effect; a notice is queued for the user
    notice_id: object = None
    blocker_confirmed_recently: object = None   # rule 2c refused: seconds since the identical effect was confirmed


@dataclass(frozen=True)
class DispatchResult:
    dispatched: bool
    effect_id: str
    attempt: int
    permit_id: object
    status: str
    reason: str
    authority: object = None


@dataclass(frozen=True)
class AuthorityResult:
    granted: bool
    authority: str
    effect_id: str
    attempt: int
    permit_id: object         # a new unconsumed permit for terminal_absence / user; None for native_resume
    reason: str
    authority_id: object = None


@dataclass(frozen=True)
class Reading:
    obs_id: int
    action: str
    effect_class: str
    value: object             # 1, 0 or None
    origin: str
    bears_on: tuple
    source_group: str
    captured_at: float
    app_epoch: object = None
    reused: bool = False      # True when the scheduler reused a recorded reading (source unchanged)


class Gateway:
    def __init__(self, store: Store, adapter, *, hook=None, rule2: bool = True, contract_version: str = "1",
                 certificates=None, require_certificate: bool = False, default_deadline_s=None, on_notice=None,
                 rule2_expired: str = "hold", rule2_confirmed_window_s=None):
        """`adapter` is one Adapter or an iterable of them (keyed by `.app`).

        `default_deadline_s`: every new effect gets a deadline that many seconds
        after its proposal (store clock) unless `propose(deadline_s=...)` says
        otherwise; None means no deadline.  `on_notice(notice_dict)` is called,
        at least once per notice, when an effect expires or an identical
        proposal is refused because of an expired effect; with no callback the
        notices wait in `notices()`.  `rule2_expired` is "hold" (an expired
        effect that may have dispatched still makes an identical proposal
        suspected-same) or "release" (it does not).  `rule2_confirmed_window_s`
        (None: off, the default) makes a proposal under another task key
        suspected-same when an identical effect was dispatched and became
        CONFIRMED at most that many seconds ago (rule 2c); the refusal sets
        `Proposal.blocker_confirmed_recently` to the age in seconds and only
        `authorize_distinct` (the `user` authority) separates the two.

        `certificates` maps a policy hash to its certificate dict (gx.certify).
        With `require_certificate=True`, `terminal_absence` is refused unless the
        cited policy hash has a passing certificate; without it (development
        runs) the authority row records that the policy was uncertified.
        """
        self.store = store
        adapters = adapter.values() if isinstance(adapter, dict) else (
            adapter if isinstance(adapter, (list, tuple)) else [adapter])
        self.adapters = {a.app: a for a in adapters}
        self.hook = hook
        self.rule2 = bool(rule2)
        self.contract_version = str(contract_version)
        self.certificates = dict(certificates or {})
        self.require_certificate = bool(require_certificate)
        self.default_deadline_s = default_deadline_s
        self.on_notice = on_notice
        self.rule2_expired = rule2_expired
        if rule2_confirmed_window_s is not None and not float(rule2_confirmed_window_s) >= 0:
            raise ValueError("rule2_confirmed_window_s is None or a number of seconds >= 0")
        self.rule2_confirmed_window_s = None if rule2_confirmed_window_s is None else float(rule2_confirmed_window_s)
        self.hook_counts = {name: 0 for name in ALL_HOOKS}
        self._specs = {}

    # ------------------------------------------------------------------ plumbing
    def _fire(self, name: str, **context) -> None:
        self.hook_counts[name] += 1
        if self.hook is not None:
            context["hook_count"] = self.hook_counts[name]
            self.hook(name, context)

    fire = _fire      # the policy interpreter and the scheduler fire their own crash points through the gateway

    def adapter_for(self, app: str):
        try:
            return self.adapters[app]
        except KeyError:
            raise ValueError("no adapter for app %r" % (app,)) from None

    def specs(self, app: str, goal_scope: str) -> dict:
        """name -> (ActionSpec, source group id) for the actions the adapter declares."""
        key = (app, goal_scope)
        if key not in self._specs:
            specs = list(self.adapter_for(app).actions(goal_scope))
            groups = source_groups(specs)
            self._specs[key] = {s.name: (s, groups[s.name]) for s in specs}
        return self._specs[key]

    def effect(self, effect_id: str) -> dict:
        return self.store.get_effect(effect_id)

    def pending(self) -> list:
        """I5: every effect that is not in a final state (CONFIRMED or
        ABANDONED).  Call this after a restart.  Runs the expiry sweep first, so
        the `expired` field of what it returns is current."""
        self.expire_due()
        return self.store.pending()

    # ------------------------------------------------------------------ identity (Section 4)
    def propose(self, task_key, app, account, operation, arguments, goal_scope, wording=None, *, slot: int = 0,
                deadline_s=None) -> Proposal:
        adapter = self.adapter_for(app)
        if goal_scope not in tuple(adapter.goal_scopes):
            raise ValueError("adapter %r does not check goal scope %r" % (app, goal_scope))
        if not isinstance(arguments, dict):
            raise TypeError("arguments must be a dict")
        normalised = adapter.normalise(operation, arguments)
        if not isinstance(normalised, str):
            raise TypeError("adapter.normalise must return a string")
        if deadline_s is None:
            deadline_s = self.default_deadline_s
        deadline = None if deadline_s is None else self.store.clock() + float(deadline_s)
        res = self.store.propose(task_key=task_key, app=app, account=account, operation=operation, slot=slot,
                                 arguments_norm=normalised, arguments_raw=canonical_json(arguments), wording=wording,
                                 goal_scope=goal_scope, contract_version=self.contract_version, rule2=self.rule2,
                                 deadline=deadline, rule2_expired=self.rule2_expired,
                                 rule2_confirmed_window_s=self.rule2_confirmed_window_s)
        effect, resolution = res["effect"], res["resolution"]
        status = effect["status"]
        confirmed_age = None
        if resolution == "suspected_same" and status == CONFIRMED:       # only rule 2c links to a confirmed effect
            confirmed_age = self.store.rule2c_age(res["proposal_id"])
        if resolution == "suspected_same":
            dispatchable, reason = False, "suspected_same_effect: only the user authority can override"
            if res["blocker_expired"]:
                reason = "suspected_same_effect_expired: the user was notified; abandon it or authorise a distinct effect"
            if confirmed_age is not None:
                reason = ("suspected_same_effect_confirmed_recently: an identical effect was confirmed %.1f s ago "
                          "(window %.1f s); only the user authority can separate them"
                          % (confirmed_age, self.rule2_confirmed_window_s))
        elif status in (PREPARED, REISSUE_AUTHORIZED):
            dispatchable, reason = True, "permit_unconsumed"
            if effect["expired"] and self.store.expiry_blocks_dispatch(effect["effect_id"]):
                dispatchable, reason = False, "expired: the runtime does not dispatch past the deadline"
        else:
            dispatchable, reason = False, "same_effect_is_" + status
        self.deliver_notices()
        return Proposal(effect_id=effect["effect_id"], resolution=resolution, rule=res["rule"], dispatchable=dispatchable,
                        status=status, reason=reason, proposal_id=res["proposal_id"], task_key=str(task_key),
                        candidates=tuple(res["candidates"]), expired=bool(effect["expired"]),
                        blocker_expired=bool(res["blocker_expired"]), notice_id=res["notice_id"],
                        blocker_confirmed_recently=confirmed_age)

    def authorize_distinct(self, proposal: Proposal, evidence: dict) -> Proposal:
        """`user` authority over identity rule 2: the user states that a
        suspected-same proposal is a separate effect.  Creates that effect
        (attempt 1 under authority `user`, evidence recorded)."""
        proposal_id = proposal.proposal_id if isinstance(proposal, Proposal) else int(proposal)
        effect = self.store.split_suspected(
            proposal_id, evidence, pre_commit=lambda: self._fire("before_status_commit", transition="user_distinct"))
        self._fire("after_status_commit", effect_id=effect["effect_id"], transition="user_distinct")
        return Proposal(effect_id=effect["effect_id"], resolution="user_distinct", rule=2, dispatchable=True,
                        status=effect["status"], reason="user_authority", proposal_id=proposal_id,
                        task_key=effect["task_key"])

    # ------------------------------------------------------------------ dispatch (I1, I2, I3)
    def dispatch(self, effect_id: str) -> DispatchResult:
        effect = self.store.get_effect(effect_id)
        adapter = self.adapter_for(effect["app"])
        self.expire_due()
        try:
            info = self.store.consume_permit(
                effect_id, pre_commit=lambda: self._fire("before_permit_commit", effect_id=effect_id))
        except (IllegalTransition, PermitError, ExpiredError) as exc:
            current = self.store.get_effect(effect_id)
            return DispatchResult(False, effect_id, current["attempt"], None, current["status"], "refused:" + exc.code)
        attempt = info["attempt_no"]
        # The permit is consumed and committed.  From here the state is
        # MAY_HAVE_DISPATCHED whatever happens, and no restart can tap on it.
        self._fire("after_permit_commit_before_tap", effect_id=effect_id, attempt=attempt, permit_id=info["permit_id"])
        adapter.dispatch(info["effect"], attempt)
        self.store.mark_dispatched(effect_id, attempt)
        self._fire("after_tap_before_observation", effect_id=effect_id, attempt=attempt, permit_id=info["permit_id"])
        return DispatchResult(True, effect_id, attempt, info["permit_id"], MAY_HAVE_DISPATCHED, "dispatched",
                              info["authority"])

    # ------------------------------------------------------------------ authorities (Section 3.3)
    def authorize(self, effect_id: str, authority: str, evidence: dict) -> AuthorityResult:
        """Record an authority.  `native_resume` creates no attempt and no
        permit.  `terminal_absence` and `user` create the next attempt with one
        unconsumed permit.  A refusal is returned, not raised."""
        if authority == "first":
            raise ValueError("`first` is recorded by propose(); it cannot be authorised afterwards")
        if authority not in ("native_resume", "terminal_absence", "user"):
            raise ValueError("unknown authority %r" % (authority,))
        effect = self.store.get_effect(effect_id)
        evidence = dict(evidence or {})
        policy_hash = evidence.get("policy_hash")
        self.expire_due()
        pre = lambda: self._fire("before_status_commit", effect_id=effect_id, transition=authority)
        step = lambda name: self._fire("after_authority_grant_before_new_attempt", effect_id=effect_id, authority=authority)
        try:
            if authority == "native_resume":
                out = self.store.authorize_native_resume(effect_id, evidence, policy_hash, pre_commit=pre)
                result = AuthorityResult(True, authority, effect_id, out["attempt_no"], None, "recorded", out["authority_id"])
            else:
                if authority == "terminal_absence":
                    certificate = self.certificates.get(policy_hash)
                    certified = bool(certificate and certificate.get("pass") is True
                                     and certificate.get("policy_hash") == policy_hash)
                    if self.require_certificate and not certified:
                        return AuthorityResult(False, authority, effect_id, effect["attempt"], None,
                                               "refused:policy_not_certified")
                    evidence["certified"] = certified
                    evidence["certificate_sha256"] = (certificate or {}).get("certificate_sha256")
                out = self.store.authorize_new_attempt(effect_id, authority, evidence, policy_hash, pre_commit=pre,
                                                       on_step=step)
                result = AuthorityResult(True, authority, effect_id, out["attempt_no"], out["permit_id"], "recorded",
                                         out["authority_id"])
        except (IllegalTransition, EvidenceError, ExpiredError) as exc:
            return AuthorityResult(False, authority, effect_id, effect["attempt"], None, "refused:" + exc.code)
        self._fire("after_status_commit", effect_id=effect_id, transition=authority)
        return result

    # ------------------------------------------------------------------ lifecycle (v2)
    def abandon(self, effect_id: str, evidence: dict) -> AuthorityResult:
        """The `user` authority ends an open effect (ABANDONED, a final state).
        Needs `{"user_accepted": True, ...}`; the evidence is recorded.  A
        refusal is returned, not raised.  Afterwards the effect is not in
        `pending()` and `dispatch` is refused for good."""
        effect = self.store.get_effect(effect_id)
        try:
            out = self.store.abandon(effect_id, dict(evidence or {}), pre_commit=lambda: self._fire(
                "before_status_commit", effect_id=effect_id, transition=ABANDONED))
        except (IllegalTransition, EvidenceError) as exc:
            return AuthorityResult(False, "user", effect_id, effect["attempt"], None, "refused:" + exc.code)
        self._fire("after_status_commit", effect_id=effect_id, transition=ABANDONED)
        return AuthorityResult(True, "user", effect_id, out["attempt_no"], None, "abandoned", out["authority_id"])

    def expire_due(self, now=None) -> list:
        """The expiry sweep.  Flags every open effect whose deadline has passed
        (one transaction), then delivers what is undelivered in the notice
        queue.  The gateway runs it in pending(), propose(), dispatch() and
        authorize(); the interpreter and the scheduler call it too.  Returns the
        effect ids flagged by this call."""
        flagged = self.store.expire_due(now=now, pre_commit=lambda: self._fire("before_status_commit", transition="expired"))
        if flagged:
            self._fire("after_status_commit", transition="expired", effect_ids=tuple(flagged))
        self.deliver_notices()
        return flagged

    def deliver_notices(self) -> int:
        """Call `on_notice` for every notice not yet delivered, oldest first,
        and mark it delivered after the callback returns: at least once, so a
        death between the two delivers it again after the restart."""
        if self.on_notice is None:
            return 0
        delivered = 0
        for notice in self.store.notices(undelivered=True):
            self._fire("after_expiry_commit_before_notify", effect_id=notice["effect_id"], notice_id=notice["notice_id"],
                       kind=notice["kind"])
            self.on_notice(notice)
            self.store.mark_notice(notice["notice_id"], delivered=True)
            delivered += 1
        return delivered

    def notices(self, unacked: bool = True) -> list:
        """The queue for the user: `expired` and `blocked_by_expired` notices, oldest first."""
        return self.store.notices(unacked=unacked)

    def ack_notice(self, notice_id: int) -> None:
        self.store.mark_notice(notice_id, acked=True)

    # ------------------------------------------------------------------ observation and acquisition (Section 5)
    def observe(self, effect_id: str, action: str, policy_hash=None) -> Reading:
        """Run one `expose` action and record the reading (one transaction)."""
        effect = self.store.get_effect(effect_id)
        adapter = self.adapter_for(effect["app"])
        spec, group = self._spec(effect, action)
        if spec.effect_class != "expose":
            raise ActionNotAllowed("%r is %s, not an observation action" % (action, spec.effect_class))
        obs = adapter.observe(action, effect)
        value = obs.value
        if isinstance(value, bool):
            value = int(value)
        if value is not None and value not in (0, 1):
            raise ValueError("adapter.observe(%r) returned %r; expected 1, 0 or None" % (action, obs.value))
        meta = dict(obs.meta or {})
        app_epoch = meta.get("app_epoch")
        if app_epoch is None:
            app_epoch = self.state_token(effect, action)
        origin = obs.origin or spec.origin
        captured = obs.captured_at if obs.captured_at is not None else self.store.clock()
        obs_id = self.store.record_observation(
            effect_id, action=action, effect_class=spec.effect_class, origin=origin, value=value, captured_at=captured,
            view=meta.get("view", action), app_epoch=app_epoch, shares_source_with=spec.shares_source_with,
            source_group=group, bears_on=spec.bears_on, meta=meta, policy_hash=policy_hash)
        reading = Reading(obs_id, action, spec.effect_class, value, origin, tuple(spec.bears_on), group, float(captured),
                          None if app_epoch is None else str(app_epoch))
        self._fire("between_observations", effect_id=effect_id, action=action, obs_id=obs_id)
        return reading

    def act(self, effect_id: str, action: str, policy_hash=None) -> Reading:
        """Run one `refresh` or `advance` action.  `advance` is allowed only
        while a `native_resume` authority is on record for the current attempt.
        `create` and `unknown` actions are never run here."""
        effect = self.store.get_effect(effect_id)
        adapter = self.adapter_for(effect["app"])
        spec, group = self._spec(effect, action)
        if spec.effect_class == "advance":
            if not self.store.authorities(effect_id, attempt_no=effect["attempt"], authority="native_resume"):
                raise ActionNotAllowed("advance action %r needs a recorded native_resume authority" % (action,))
        elif spec.effect_class != "refresh":
            raise ActionNotAllowed("%r is %s; only refresh and advance actions can be run by act()"
                                   % (action, spec.effect_class))
        adapter.advance(action, effect)
        self._fire("after_advance_action_before_record", effect_id=effect_id, action=action, effect_class=spec.effect_class)
        now = self.store.clock()
        obs_id = self.store.record_observation(
            effect_id, action=action, effect_class=spec.effect_class, origin=spec.origin, value=None, captured_at=now,
            shares_source_with=spec.shares_source_with, source_group=group, bears_on=spec.bears_on, policy_hash=policy_hash)
        self._fire("between_observations", effect_id=effect_id, action=action, obs_id=obs_id)
        return Reading(obs_id, action, spec.effect_class, None, spec.origin, tuple(spec.bears_on), group, float(now))

    def state_token(self, effect: dict, action: str):
        """The adapter's state token for the source behind `action`, or None."""
        fn = getattr(self.adapter_for(effect["app"]), "state_token", None)
        if fn is None:
            return None
        token = fn(action, effect)
        return None if token is None else str(token)

    def native_pending(self, effect_id: str):
        effect = self.store.get_effect(effect_id)
        value = self.adapter_for(effect["app"]).native_pending(effect)
        return value if value is None else bool(value)

    def _spec(self, effect: dict, action: str):
        try:
            return self.specs(effect["app"], effect["goal_scope"])[action]
        except KeyError:
            raise ActionNotAllowed("adapter %r declares no action %r for goal %r"
                                   % (effect["app"], action, effect["goal_scope"])) from None

    # ------------------------------------------------------------------ status commits
    def settle(self, effect_id: str, status: str, reason: str = "", evidence_obs_id=None) -> bool:
        """Commit PENDING, CONFIRMED or UNRESOLVED.  CONFIRMED needs the id of a
        recorded positive reading whose origin is the recorded goal scope (I4).
        Returns False when the effect is already in that status."""
        changed = self.store.set_status(
            effect_id, status, reason, evidence_obs_id,
            pre_commit=lambda: self._fire("before_status_commit", effect_id=effect_id, transition=status))
        if changed:
            self._fire("after_status_commit", effect_id=effect_id, transition=status)
        return changed


# --------------------------------------------------------------------------
# Crash-hook helpers for tests and a device harness
# --------------------------------------------------------------------------

class Crash(BaseException):
    """Raised by `raise_at` to simulate process death inside one process.
    A BaseException so that no `except Exception` in the path can swallow it."""

    def __init__(self, hook, count):
        super().__init__("%s#%d" % (hook, count))
        self.hook, self.count = hook, count


def raise_at(hook_name: str, k: int = 1):
    """A hook that raises Crash at the k-th firing of `hook_name`."""
    seen = {"n": 0}

    def hook(name, context):
        if name == hook_name:
            seen["n"] += 1
            if seen["n"] == k:
                raise Crash(name, k)
    return hook


def sigkill_at(hook_name: str, k: int = 1, marker=None, block: bool = False):
    """A hook that kills this process at the k-th firing of `hook_name`.

    It first writes `marker` (if given).  With block=False it then sends itself
    SIGKILL.  With block=True it sleeps forever so that another process, having
    seen the marker, can deliver the SIGKILL from outside."""
    seen = {"n": 0}

    def hook(name, context):
        if name != hook_name:
            return
        seen["n"] += 1
        if seen["n"] != k:
            return
        if marker:
            fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
            os.write(fd, ("%s %d %d\n" % (name, k, os.getpid())).encode())
            os.fsync(fd)
            os.close(fd)
        if block:
            while True:
                time.sleep(3600)
        os.kill(os.getpid(), signal.SIGKILL)
        while True:               # SIGKILL is not deferred, but never return from the hook
            time.sleep(3600)
    return hook


def counting_hook(counts: dict):
    """A hook that only counts firings (to enumerate crash points)."""
    def hook(name, context):
        counts[name] = counts.get(name, 0) + 1
    return hook
