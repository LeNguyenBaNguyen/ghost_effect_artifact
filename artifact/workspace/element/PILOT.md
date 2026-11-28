# Element fixture pilot (2026-11-25)

Element Classic 1.6.62 (F-Droid arm64) on AVD GX_reframe_B (Android 13, emulator-5592, headless) against
Synapse v1.119.0 through `faultproxy.py` (local copy, mode `dropall`). Room `ghost-002`, unencrypted, users
`alice` (in the app) and `bob` (observer through the client-server API). Everything in this file was run;
raw rows are in `pilot.jsonl` (run `0741`), one JSON object per trial.

## What a trial does

| Condition | Steps |
|---|---|
| `nofault` | open room, type nonce, tap Send, dump the timeline every ~1 s until "sent" (20 s limit), server copies, room-list preview (up to 3 reads, 5 s apart) |
| `lost` | type nonce, arm proxy, tap Send, wait until the proxy saw the server's 200 (reply now withheld, and every other reply too), read timeline, server copies, `am force-stop`, release the proxy, relaunch, open room, read; observe at least 15 s (3 s polls, 60 s limit for "sent"); server copies; room-list preview |
| `redo` | as `lost`; right after the first read at relaunch the same text is typed and sent again through the GUI; poll until two "sent" rows, at least 9 s after the redo tap; server copies |
| `netdown` (extra) | as `lost`, but the proxy is released only about 9 to 11 s AFTER relaunch, so the app restarts into a dead network; timeline read while down, then 3 s polls until "sent" |

"Server copies" = messages in the room whose body contains the nonce, read as bob from
`GET /rooms/<id>/messages` on port 8448 (not through the proxy). All copies were counted again at the
end of the run ("late re-count"), 0.6 to 13.6 minutes after each trial's send.

A trial is marked invalid (and kept) if the construction failed: server copies before the kill != 1,
pre-kill timeline not "sending", the app still alive after force-stop, or any driver exception.

## Results, run `0741` (20 trials, 20 valid, 0 invalid, 0 uiautomator failures, 0 s host sleep)

| Condition | n | Server copies at end / late re-count | GUI rows with nonce at end | Final GUI state | PUT /send seen by proxy | Distinct txn ids |
|---|---|---|---|---|---|---|
| nofault | 5 | 1,1,1,1,1 / same | 1 each | sent 5/5 | 1 each | 1 each |
| lost | 5 | 1,1,1,1,1 / same | 1 each | sent 5/5 | 2 each | 1 each |
| redo | 5 | 2,2,2,2,2 / same | 2 each | sent 5/5 (rows: no icon + "Sent") | 3 each | 2 each |
| netdown | 5 | 1,1,1,1,1 / same | 1 each | sent 5/5 | 3 each | 1 each |

So, as in the older rig: after a lost reply and a force-stop the app resends with the same transaction id
and the server keeps exactly one copy (10/10 over `lost` + `netdown`); a GUI recomposition creates a second
transaction id and a duplicate (5/5).

### Before the kill (lost, redo, netdown: 15 trials)

* Proxy barrier (server answered 200, reply withheld): journal 0.04 to 0.08 s after the tap command; the driver's poll saw it at 0.13 s in 15/15.
* Timeline read while the reply is withheld: "sending" 15/15 (dump finished about 2.1 s after the tap).
* Server copies at that moment: 1 in 15/15. The GUI says "sending" while the server already has the message.
* `am force-stop` issued 2.12 to 2.16 s after the tap; no pid afterwards in 15/15.

### After relaunch

`lost` (network fine at relaunch):

| Quantity (seconds after the relaunch command) | 5 trials |
|---|---|
| App's own resend, same txn id (proxy journal) | 0.46, 0.47, 0.45, 0.47, 0.48 |
| First dump that shows the room timeline (home dump, tap, room dump) | 5.00, 5.04, 4.99, 5.02, 5.03 |
| State in that first dump | sent, 5/5 |
| Lag "relaunch until the timeline shows sent" | upper bound 4.99 to 5.04 (median 5.02); no lower bound from the GUI, the first possible read was already "sent"; 0 censored |

The GUI lag here is the driver's navigation latency, not the app: the journal puts the resend half a
second after relaunch. The timeline never showed "sending" or absent after relaunch in this condition.

`netdown` (network still dead at relaunch, restored 9.1 to 11.1 s after relaunch):

| Quantity | 5 trials |
|---|---|
| Timeline while the network is down (3 to 4 reads per trial, 5 to 11 s after relaunch) | "sending" in 17/17 reads, 1 row |
| First resend attempt after relaunch (held and reset by the proxy) | 0.43 to 0.65 s after relaunch |
| Next resend after the network came back (proxy journal) | 10.02, 10.01, 10.02, 10.01, 10.02 s after release |
| First dump showing "sent", after release | between 8.0 (end of last "sending" dump) and 12.2 to 12.3 s (end of first "sent" dump), 5/5 |
| Same, after relaunch | lo 17.1 to 19.1 s, hi 21.3 to 23.4 s (median hi 21.5); 0 censored |

So when the app's first resend fails it waits 10 s before the next one, and a reader that looks during
that window sees "sending" for a message the server already has.

`redo`:

| Quantity (seconds after relaunch) | 5 trials |
|---|---|
| First read (before the redo) | sent, 1 row, 5/5 (at 5.0 s) |
| Redo tap | 10.13 to 10.18 |
| Second PUT, new txn id | 0.04 to 0.05 s after the redo tap |
| First dump with two rows, both sent | 12.42 to 12.62 |

The naive redo therefore duplicates even though the timeline already showed the original as "sent" 5 s
before the redo tap.

### Room-list preview (`read_roomlist`)

| Condition | Preview shows the new nonce |
|---|---|
| nofault | 0/5: three reads each, the last one about 22 s after the tap, still showed the PREVIOUS message |
| lost, redo, netdown (after a relaunch) | 15/15 on the first read |

The preview after a normal send lags by one message: in every stale read it showed the nonce of the
preceding trial (see `roomlist[].preview` in `pilot.jsonl`). In the first run it was stale in 4/5 nofault
trials. A manual probe showed it still stale 85 s after the send, and correct right after a message
from bob arrived (`examples/explore_roomlist_after_nofault.*`). Treat the room-list line as a view that
can be one own-message behind until the app restarts or another event arrives.

### Timing

Per-trial duration: nofault 33.8 to 36.3 s (about 14 s without the room-list reads), lost 37.8 to 38.4 s,
redo 44.7 to 44.9 s, netdown 45.3 to 47.2 s. 20 trials took 823 s. One `uiautomator dump` usually takes
1.9 to 2.3 s (longest 3.33 s); that is the time resolution of every GUI reading. Time from tap to the end of the first dump showing
"sent" in nofault: 2.25 to 2.37 s (one dump; lower bound 0).

## Failed and invalid trials, all runs

| Run | File | What happened |
|---|---|---|
| smoke `185a` | `smoke_plain_drop.jsonl` | lost 0 and redo 0 INVALID: the arm used the original `drop` mode by mistake; pre-kill timeline was already "sent" 2.3 s after the tap (the `/sync` echo), and after relaunch the app did not resend (1 PUT). Kept because it documents why `dropall` is needed. |
| smoke `90f6` | `smoke2.jsonl` | 3/3 valid (nofault, lost, redo). |
| smoke `2383` | `smoke3.jsonl` | netdown 0 INVALID: my nonce prefix for `netdown` collided with `nofault` ("gxn..."), so server copies before the kill were 2. Fixed (prefix "gxd"). nofault/lost/redo valid. |
| `d111` | `pilot_aborted_run_d111.jsonl` | 4 nofault trials, all valid, but two lasted 196 s and 177 s. I aborted the run believing uiautomator hung; the cause was host sleep (below). |
| `776e` | `pilot_run1_hostsleep.jsonl` | 20/20 valid, same copy counts as the table above (1/1/2/1 per condition, late re-count identical). Timings are contaminated: the Mac slept repeatedly (about 10 min in total, see the proxy journal's `utc_ns` versus `mono_ns`). One netdown trial (3) ended "sending" with `censored_60s`: a single dump "lasted" 63 s of wall-clock because the host slept; the app had not retried by the end of the trial. Do not use lags from this file. |
| `0741` | `pilot.jsonl` | 20/20 valid, no host sleep (run under `caffeinate -i -s`), numbers above. |

## Examples of each reader state (`examples/`, XML dump + screenshot taken about 0.5 s later)

| File | Reader output |
|---|---|
| `state_sent.*` | present, "sent": icon content-desc "Sent" (tick in a circle) |
| `state_sending.*` | present, "sending": content-desc "Sending" (empty circle); taken while the reply was withheld |
| `relaunch_state_sending.*` | "sending" after relaunch with the network still down |
| `relaunch_state_sent.*` | "sent" in the first dump after relaunch |
| `state_failed.*` | present, "failed": content-desc "Failed" plus the bar "Messages failed to send" (made with proxy mode `reject`, HTTP 403) |
| `state_absent.*` | present False on the right screen (nonce not among the laid-out rows). The same dump queried for `probe001` gives a row without icon, reported "sent" by inference |
| `state_wrong_screen.*` | present False, state "unknown", `raw.reason = wrong_screen:home` |
| `explore_verify.*` | the "Verify this device" gate after a second login (room list empty) |
| `explore_roomlist_after_nofault.*` | stale room-list preview |

## What makes the reader unreliable

1. **State is only a content description.** The send state is `messageSendStateImageView` with
   content-desc `Sent` / `Sending` / `Failed`; there is no text. A reader that looks at text only cannot
   tell "sending" from "sent". The reader maps exactly these three strings; anything else is "unknown".
2. **Only the newest sent message carries the tick.** Older own messages have no icon at all
   (`indicator: null`). The reader reports such a row as "sent" only when a later row carries "Sent"
   (`inferred: true` in `raw.rows`); otherwise "unknown". This inference does not check the sender, so a
   message from bob above a "Sent" row is also reported "sent". With two rows of the same nonce the summary
   state is the least settled one (failed > sending > unknown > sent) and `raw.copies` is the row count.
3. **Grouping.** Consecutive messages of one sender share one header (name, time); each message is
   still its own RecyclerView child, so rows are separable, but the sender name is only on the first
   row of a group. The reader does not attribute rows to senders.
4. **No scrolling.** Only rows currently laid out are read (about 10 to 20). In the pilot the nonce was
   always among the newest rows. An old message scrolled off reads as absent.
5. **Keyboard.** With the soft keyboard up the timeline shrinks to the upper half but Element keeps it
   scrolled to the bottom; all pre-kill reads (15/15) and nofault reads were taken with the keyboard
   up and found the row. The first BACK only closes the keyboard, so leaving the room takes two.
6. **Dump latency.** About 2 s per dump, so a state that lasts under 2 s can be missed and every
   time is an interval [end of previous dump, end of this dump]. The first read after relaunch cannot
   happen before about 5 s (home dump, tap, room dump).
7. **A lost PUT reply alone does not hide the commit.** With the original proxy mode `drop` Element
   shows "Sent" within about 2 s because the event returns on `/sync`. The fixture needs `dropall`
   (all replies withheld from the send until release) to get a state where the app does not know.
8. **Room-list preview is stale after a normal own send** (see above). It is not independent evidence
   of absence.
9. **Drafts.** Text typed but not sent is kept by Element as a draft when the room is left and comes back
   on re-entry; `compose()` clears a leftover draft (select all, delete) and verifies the final text.
10. **Cold-start dialog.** Without the notification permission Element shows an information dialog on
    every cold start; `login_once()` grants the permission and `open_room()` dismisses the dialog anyway.
11. **Read receipts not exercised.** bob never sends a read receipt in this fixture. If he did, Element
    draws his avatar under the message; whether the "Sent" tick then disappears was not tested.
12. **Unverified-device gate.** A second login of alice (after `pm clear`) shows "Verify this device"
    and an empty room list; the fixture then needs the full reset in `setup.md`.
13. **Host sleep.** Not an app effect, but it silently inflates every wall-clock lag; check
    `host_sleep_s` in each row.
14. **Animations.** `window_animation_scale` was already 0 on this image (the other two scales were not
    checked); nothing was observed to depend on animations. In the clean run no `uiautomator dump` failed; the longest of 316 took 3.33 s.

## Not tested

Encrypted rooms, images or other message types, `kill -9` or background kill instead of force-stop,
a kill before the request reaches the server, multi-device accounts, read receipts, long timelines,
a real phone, and more than 5 trials per condition (the counts above cannot bound a rare failure).
