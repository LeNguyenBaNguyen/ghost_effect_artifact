# `gx`: how a device harness calls the runtime

Pure Python, standard library only. Put `runtime/` on `sys.path`. Spec: `reframe.md` Sections 3 to 6.
Measured behaviour and deviations from the spec: `RESULTS.md`.

## Imports

```python
from gx import (Store, Gateway, EventBus, Policy, Wait, passive, active, run, PolicyRunner,
                Scheduler, fixed, event_driven, Backoff, certify, min_n, write_certificate,
                ActionSpec, Observation, Adapter, default_normalise,
                HOOKS, Crash, raise_at, sigkill_at, counting_hook)
from gx.audit import audit          # I1 to I5 on a reopened store, against the taps the device saw
```

## Adapter (the device side)

Implement the `Adapter` protocol of `gx/adapter.py` (`ActionSpec`, `Observation`, `Adapter` are exactly as agreed).
The `effect` dict passed to every method has `effect_id`, `task_key`, `app`, `account`, `operation`, `slot`,
`arguments` (the dict first proposed), `arguments_normalised`, `goal_scope` (recorded at preparation, never changes),
`contract_version`, `status`, `attempt`. `dispatch(effect, attempt)` is called only by the gateway, after the permit
commit. Optional extra method: `state_token(action, effect) -> hashable | None`, a cheap token that changes when the
source behind `action` may have changed; the scheduler then skips sources that did not move (put the same token in
`Observation.meta["app_epoch"]`).

## Calls

| Step | Call | Notes |
|---|---|---|
| Construct | `store = Store(path, fullfsync=False)`; `gw = Gateway(store, adapter, hook=None)` | WAL, `synchronous=FULL`. One `Store` per process or thread. `adapter` may be a list (one per app). `require_certificate=True, certificates={hash: cert}` makes `terminal_absence` need a passing certificate. |
| Propose | `p = gw.propose(task_key, app, account, operation, arguments, goal_scope, wording=None, slot=0)` | `p.resolution` is `new`, `same_effect` (rule 1) or `suspected_same` (rule 2). Dispatch only if `p.dispatchable`. |
| Dispatch | `r = gw.dispatch(p.effect_id)` | Consumes the single permit and commits, then taps. `r.dispatched` is False with `r.reason` when refused. An exception from the tap leaves `MAY_HAVE_DISPATCHED`. |
| Recover | `traj = run(policy, effect_id, gateway=gw, clock=..., sleep=..., events=bus)` | Policy from `passive(adapter, goal)` / `active(adapter, goal, waits=(Wait("event", 30, "sync_finished"), Wait("fixed", 10)))` or `Policy(...)`. `policy.hash` identifies it. Returns `Trajectory` (`status`, `authority`, `actions`, `screen_acquisitions`, `elapsed_s`, `reissued`, `no_route`). |
| After a kill | open a new `Store(path)` and `Gateway`; `for e in gw.pending(): ...` | `pending()` is every effect not `CONFIRMED`. `PREPARED` means the permit was never consumed (dispatch it); otherwise `run` the policy. A `REISSUE_AUTHORIZED` effect is continued by `run`. |
| Authorities | `gw.authorize(effect_id, "native_resume" \| "terminal_absence" \| "user", evidence)` | The policy interpreter calls the first two itself. `user` needs `{"user_accepted": True, ...}` and gives another attempt. `gw.authorize_distinct(p, evidence)` splits a `suspected_same` proposal into its own effect. |
| Scheduler | `s = Scheduler(gw, policy, fixed(30) \| event_driven(("sync_finished", ...), Backoff(5, 2, 300)), clock=..., sleep=..., events=bus)`; `report = s.run(horizon_s)` | Raise signals with `bus.raise_event("sync_finished", app="...")` (thread-safe) or `s.raise_event(...)`. `report` counts `wakeups`, `checks`, `screen_acquisitions`, `foreground_sessions`, `skipped_unchanged`, `resolved`. |
| Certify | `rec = traj.to_record(context, dup=0\|1\|None, false_completion=0\|1\|None)`; `cert = certify(records, alpha, beta, delta, contexts=[...])` | `None` (truth unknown at the horizon) counts as a failure. `cert["pass"]`, `cert["cells"]`, `cert["certificate_sha256"]`; `write_certificate(cert, path)`; `min_n(budget, delta, failures)`. |
| Crash hooks | `Gateway(..., hook=fn)` with `fn(name, context)`; names in `HOOKS` | `raise_at(name, k)` raises `Crash` at the k-th firing; `sigkill_at(name, k, marker=path, block=False)` writes the marker and kills the process (or blocks so that another process kills it). |
| Audit | `audit(store_path, taps, expected=None)` | `taps`: every commit tap the device actually received, as `{"effect_id", "attempt"}`. Returns `{"ok", "violations": {"I1": [...], ...}}`. |

Low-level calls, if a harness wants to drive acquisition itself: `gw.observe(effect_id, action)` (expose actions),
`gw.act(effect_id, action)` (refresh; advance only under a recorded `native_resume`), `gw.settle(effect_id, status,
reason, evidence_obs_id)` (`CONFIRMED` needs a recorded positive reading whose origin is the recorded goal scope).

## Example (runs against the simulated app, a test double)

```python
import os, tempfile
from gx import (Store, Gateway, EventBus, Wait, active, run, Scheduler, event_driven, Backoff, certify, raise_at, Crash)
from gx.simapp import SimWorld, SimAdapter

path = os.path.join(tempfile.mkdtemp(), "effects.db")
bus = EventBus()
world = SimWorld(None, "applied_reply_lost", events=bus)        # server committed, reply lost
adapter = SimAdapter(world)
gw = Gateway(Store(path, clock=world.now), adapter, hook=raise_at("after_tap_before_observation"))
policy = active(adapter, "remote", waits=(Wait("event", 10, "sync_finished"), Wait("fixed", 5)), horizon_s=120)

p = gw.propose("task-1", "simapp", "acct", "create_event", {"title": "Lunch with Bob"}, "remote")
try:
    gw.dispatch(p.effect_id)                                     # permit commit, then the tap
except Crash:                                                    # the controller dies right after the tap
    gw.store.close()

gw = Gateway(Store(path, clock=world.now), SimAdapter(world))    # restart: reopen from disk
again = gw.propose("task-1", "simapp", "acct", "create_event", {"title": "lunch w/ Bob"}, "remote")
assert again.effect_id == p.effect_id and not again.dispatchable # rule 1: the same effect, no new permit
assert not gw.dispatch(p.effect_id).dispatched                   # a consumed permit cannot dispatch
records = []
for effect in gw.pending():                                      # everything that is not CONFIRMED
    traj = run(policy, effect["effect_id"], gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
    n = world.instances("remote", effect["arguments_normalised"])    # on a rig: server truth at the horizon
    records.append(traj.to_record("reply_lost", dup=int(n > 1), false_completion=int(traj.status == "CONFIRMED" and n == 0)))
sched = Scheduler(gw, policy, event_driven(("sync_finished", "connectivity_restored"), Backoff(5, 2, 60)),
                  clock=world.now, sleep=world.sleep, events=bus)
bus.raise_event("connectivity_restored", app="simapp")           # the harness raises named signals
report = sched.run(60)                                           # serves what is still PENDING or UNRESOLVED
cert = certify(records, alpha=0.10, beta=0.10, delta=0.05, contexts=["reply_lost"])
print(traj.status, traj.authority, len(world.taps()), report.wakeups, cert["pass"], round(cert["cells"][0]["upper_bound"], 3))
```

Prints `CONFIRMED native_resume 1 0 False 0.975`: resolved by the app's own resend, one tap in total, nothing left for
the scheduler, and one trajectory is far from a certificate (36 clean ones per context are needed at 10% budgets).
On a device, drop `clock`/`sleep` (defaults are `time.monotonic` and `time.sleep`) and pass your adapter.
