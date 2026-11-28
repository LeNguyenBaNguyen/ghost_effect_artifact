#!/usr/bin/env python3
"""Calendar adapter for the effect runtime: "create this event" in Etar, synced by DAVx5 to a CalDAV server.

Goal scopes
  local   the event exists in the device calendar that the user's account owns
  remote  the server has accepted the event
Observation actions (all read the screen only)
  local_view     search for the title, open each hit, look for a copy in the calendar "(alice)"      origin local
  agenda_view    the agenda list shows a row with the title (same local store as local_view)        origin local
  readback_view  the same scan, looking for a copy in the calendar "(mirror)": a second subscription
                 to the same server calendar, whose copy can only arrive from the server              origin remote
Advance action
  trigger_sync   the sync app's own "Sync all accounts" control. It lets the app continue an upload it
                 already holds and refreshes the read-back subscription. It issues no request of ours.
Commit
  dispatch       tap DONE on the event editor (the editor is opened with the event's fields first)

The adapter never reads the calendar provider or the server to decide anything. `change_token()` is the one
exception and is not evidence: it emulates the wake-up an on-device content observer would deliver (something in
the calendar provider changed) by polling the provider's row ids and dirty flags over the debug bridge. The
scheduler may use it only to decide when to look at the screen again.
"""
import hashlib, re, time
from dataclasses import dataclass, field

ETAR = "ws.xsoh.etar"

try:                                    # the runtime package supplies these; fall back so the adapter can be piloted alone
    from gx.adapter import ActionSpec, Observation
except Exception:                       # pragma: no cover
    @dataclass(frozen=True)
    class ActionSpec:
        name: str
        effect_class: str
        origin: str
        bears_on: tuple
        shares_source_with: tuple = ()
        cost_s: float = 0.0

    @dataclass
    class Observation:
        action: str
        value: object
        origin: str
        captured_at: float
        meta: dict = field(default_factory=dict)


class CalendarAdapter:
    app = "etar+davx5"
    goal_scopes = ("local", "remote")
    OWN, MIRROR = "(alice)", "(mirror)"

    def __init__(self, rig, dump_dir=None, max_rows=6, use_tokens=False):
        self.rig, self.dump_dir, self.max_rows, self.use_tokens = rig, dump_dir, max_rows, use_tokens
        self._scan = None               # cached scan: (epoch, nonce, result)
        self.epoch = 0                  # bumped by every advance or dispatch: a cached scan is then stale
        self.n_dump = 0
        self.log = []                   # every adapter call, for the episode record

    # ------------------------------------------------------------------ contract
    def normalise(self, operation, arguments):
        title = re.sub(r"\s+", " ", str(arguments.get("title", "")).strip().lower())
        return "%s|%s|%s" % (operation, title, arguments.get("begin_ms"))

    def actions(self, goal_scope):
        a = [ActionSpec("local_view", "expose", "local", ("local",), ("agenda_view",), 6.0),
             ActionSpec("agenda_view", "expose", "local", ("local",), ("local_view",), 4.0),
             ActionSpec("trigger_sync", "advance", "", (), (), 2.0)]
        if goal_scope == "remote":
            a.insert(2, ActionSpec("readback_view", "expose", "remote", ("remote",), (), 6.0))
        return a

    # ------------------------------------------------------------------ reads
    def _save(self, tag, xml):
        if self.dump_dir is not None:
            self.n_dump += 1
            (self.dump_dir / ("%03d-%s.xml" % (self.n_dump, tag))).write_text(xml, encoding="utf-8")

    def scan(self, nonce):
        """Search for the title and classify each hit by the calendar named on its detail screen."""
        if self._scan and self._scan[0] == self.epoch and self._scan[1] == nonce and time.time() - self._scan[2]["t_end"] < 12.0:
            return self._scan[2]                    # one screen scan serves the local and the read-back reading
        r = self.rig
        token = self.change_token() if self.use_tokens else None
        value, rows, xml = r.read_view("search", nonce)
        self._save("search", xml)
        res = dict(t=time.time(), loaded=value is not None, rows=rows, own=0, mirror=0, other=0, unread=0, token=token)
        if value == 1:
            hits = list(r.last_hits)                # rows found by the confirming dump of the search view
            for i, hit in enumerate(hits[:self.max_rows]):
                if i:
                    r.sh("input keyevent 4"); time.sleep(1.0)       # back from the detail screen to the same list
                r.tap_node(hit); time.sleep(1.0)
                dxml, dn = r.nodes(); self._save("detail%d" % i, dxml)
                ids = {(n.get("resource-id") or "").split("/")[-1]: (n.get("text") or "") for n in dn if n.get("package") == ETAR}
                cal = ids.get("calendar_name", "")
                if ids.get("title") != nonce or not cal:
                    res["unread"] += 1
                elif cal.endswith(self.OWN):
                    res["own"] += 1
                elif cal.endswith(self.MIRROR):
                    res["mirror"] += 1
                else:
                    res["other"] += 1
            if rows > self.max_rows:
                res["unread"] += rows - self.max_rows
        self.n_scan = getattr(self, "n_scan", 0) + 1
        res["scan_id"] = self.n_scan
        res["t_end"] = time.time()
        self._scan = (self.epoch, nonce, res)
        return res

    def observe(self, action, effect):
        nonce = effect["arguments"]["title"]
        t = time.time()
        if action in ("local_view", "readback_view"):
            s = self.scan(nonce)
            key = "own" if action == "local_view" else "mirror"
            if not s["loaded"]:
                value = None
            elif s[key] > 0:
                value = 1
            elif s["unread"] > 0:
                value = None                # some hit could not be classified: not an absence
            else:
                value = 0
            obs = Observation(action, value, "local" if action == "local_view" else "remote", t,
                              dict(rows=s["rows"], own=s["own"], mirror=s["mirror"], unread=s["unread"], epoch=self.epoch,
                                   app_epoch=s.get("token"), scan_id=s.get("scan_id")))
        elif action == "agenda_view":
            value, rows, xml = self.rig.read_view("agenda", nonce); self._save("agenda", xml)
            obs = Observation(action, value, "local", t, dict(rows=rows, epoch=self.epoch))
        else:
            raise ValueError(action)
        self.log.append(dict(call="observe", action=action, value=obs.value, meta=obs.meta, t=t))
        return obs

    def native_pending(self, effect):
        """From the screen only: the user's calendar holds the event, so the sync app owns its upload."""
        s = self.scan(effect["arguments"]["title"])
        if not s["loaded"] or (s["own"] == 0 and s["unread"]):
            return None
        return s["own"] > 0

    # ------------------------------------------------------------------ advance and commit
    def advance(self, action, effect):
        if action != "trigger_sync":
            raise ValueError(action)
        t = self.rig.trigger_sync()
        self.epoch += 1
        self.log.append(dict(call="advance", action=action, ok=t is not None, t=time.time()))
        if t is None:
            raise RuntimeError("sync control not available")

    def prepare_screen(self, effect):
        """The agent's part: bring up the editor with the event's fields. Not a consequential action."""
        a = effect["arguments"]
        self.rig.open_edit(a["title"], a["begin_ms"])
        return self.rig.edit_screen_up()

    def dispatch(self, effect, attempt):
        """The commit tap. Called by the gateway only, after the permit is consumed."""
        if attempt > 1 or not self.rig.edit_screen_up():
            if not self.prepare_screen(effect):
                raise RuntimeError("editor not available for dispatch")
        tap = self.rig.tap_done()
        self.epoch += 1
        self.log.append(dict(call="dispatch", attempt=attempt, tap=tap, t=time.time()))
        if tap is None:
            raise RuntimeError("commit control not found")
        time.sleep(1.5)                     # the editor saves asynchronously and closes

    def state_token(self, action, effect):
        """Lets the scheduler skip a view whose source has not moved since its last reading (event-driven arm only)."""
        if not self.use_tokens or action == "agenda_view":
            return None
        return self.change_token()

    # ------------------------------------------------------------------ wake-up signal (not evidence)
    def change_token(self):
        out = self.rig.sh("content query --uri content://com.android.calendar/events --projection _id:dirty "
                          "--where \"title LIKE 'gx:%' AND deleted=0\"")
        return hashlib.sha256(out.encode()).hexdigest()[:16]

    def wait_change(self, timeout, poll=0.5):
        """Block until the calendar provider's state changes or the timeout passes. True if it changed."""
        base, t0 = self.change_token(), time.time()
        while time.time() - t0 < timeout:
            time.sleep(poll)
            if self.change_token() != base:
                return True
        return False
