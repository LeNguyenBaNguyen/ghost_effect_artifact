# Element fixture: bring-up from scratch

Everything below was run on 2026-11-25 on this Mac (Apple silicon, Colima, Android 13 arm64 AVD).
Topology:

```
Element 1.6.62 (emulator-5592) --http--> 10.0.2.2:8449  = faultproxy.py on host 127.0.0.1:8449 (control 127.0.0.1:19226)
                                          --http--> Synapse v1.119.0 in Docker, published on host 127.0.0.1:8448
driver ground truth / room management ---------------> 127.0.0.1:8448 directly (never through the proxy)
```

All files are in `experiments/reframe-20261125-claude/element/`. Nothing outside this directory is modified
(the original `faultproxy.py` is copied here and the copy is changed, see section 3).

## 0. Shell

```sh
. $GXW/env.sh
E=$GXW/element; cd $E
```

## 1. Emulator (AVD GX_reframe_B, serial emulator-5592 only)

```sh
nohup emulator -avd GX_reframe_B -port 5592 -no-snapshot -no-boot-anim -no-window \
      -gpu swiftshader_indirect -no-audio > $E/emu-B.log 2>&1 &
adb -s emulator-5592 wait-for-device
until [ "$(adb -s emulator-5592 shell getprop sys.boot_completed | tr -d '\r')" = 1 ]; do sleep 2; done
adb -s emulator-5592 install -r $GXOLD/runtime/assets/im.vector.app_40106622.apk     # Element 1.6.62, F-Droid arm64
```

`sys.boot_completed` was 1 when I first checked, about 2.5 minutes after starting the emulator.
`settings get global window_animation_scale` returned 0 on this image (the other two scales were not checked).

## 2. Matrix server (Synapse in the Colima VM r5g-claude-ran)

```sh
colima start r5g-claude-ran --activate=false          # --activate=false: do not steal the active docker context
export DOCKER_CONTEXT=colima-r5g-claude-ran
docker pull matrixdotorg/synapse:v1.119.0
# digest used: matrixdotorg/synapse@sha256:a18c25d7c80a226905943483840d143c7d1f7fc6c95d5911d41a5e6567971e7c  (pull took 20 s)
python3 element_driver.py ensure_backend
```

`ensure_backend()` does all of the following (idempotent); the equivalent manual commands are:

```sh
docker volume create gx_element_synapse
docker run --rm -v gx_element_synapse:/data -e SYNAPSE_SERVER_NAME=gx.test -e SYNAPSE_REPORT_STATS=no \
       matrixdotorg/synapse:v1.119.0 generate
docker run --rm -i -v gx_element_synapse:/data --entrypoint sh matrixdotorg/synapse:v1.119.0 \
       -c 'cat >> /data/homeserver.yaml' < synapse/overrides.yaml
docker run -d --name gx-element-synapse -v gx_element_synapse:/data -p 127.0.0.1:8448:8008 matrixdotorg/synapse:v1.119.0
curl -s http://127.0.0.1:8448/_matrix/client/versions        # answers after a few seconds
```

`synapse/overrides.yaml` (appended to the generated config): `public_baseurl: http://10.0.2.2:8449/` (so anything
the server advertises points at the proxy), open registration without verification, no federation
(`federation_domain_whitelist: []`, `trusted_key_servers: []`), presence off, rate limits effectively off,
`encryption_enabled_by_default_for_room_type: "off"`. SQLite database inside the named volume.

Users (synthetic, passwords in `element_driver.py: USERS`):

* `bob` = observer and room owner, registered as a Synapse admin through the shared-secret endpoint
  `/_synapse/admin/v1/register` (secret read from the container's `homeserver.yaml`); logged in once via the
  API, token cached in `state.json`.
* `alice` = the account Element uses, registered with `POST /_matrix/client/v3/register`
  (`auth: m.login.dummy`, `inhibit_login: true`), so she has NO device until Element logs in.

Room: `reset_room()` -> bob creates `ghost-<k>` with preset `public_chat`, `visibility: private`
(join rule public, not in the directory, no `m.room.encryption` state; the driver checks that this state
event is 404); alice is joined with `POST /_synapse/admin/v1/join/<room>` (no alice API session exists);
bob sends one seed message `room ready`. The seed matters: Element's room list does not show a joined room
that has no previewable event.

## 3. Fault proxy

```sh
python3 element_driver.py start_proxy
# = python3 faultproxy.py --protocol matrix --upstream http://127.0.0.1:8448 --listen-port 8449 \
#       --control-port 19226 --journal journals/proxy-<timestamp>.jsonl      (detached, log in proxy.log)
```

`faultproxy.py` here is a copy of `revision-20261124/testbed/faultproxy.py` with two additions
(`diff` against the original shows only these):

1. control endpoints `/disarm` (cancel the current arm, matched or not) and `/ping` (`{pid, journal}`);
2. mode `dropall` = `drop` + reply blackout: from the moment the armed send is matched until `/release`
   (or the 60 s barrier timeout) every other request is held and then reset without a reply. Requests that
   arrive during the window are not forwarded; replies to requests already in flight (the long-poll `/sync`)
   are discarded. This was necessary: with plain `drop`, Element shows "Sent" about a second after the tap
   because the committed event comes back on `/sync` (measured, see PILOT.md).

The send request is recognised by `PUT /_matrix/client/(r0|v3)/rooms/<room>/send/<type>/<txnId>`; the txnId is
the proxy's `request_id` (Element uses `$local.<uuid>`).

## 4. Element onboarding (once)

```sh
python3 element_driver.py login_once            # 41 s here
```

GUI steps the function performs (resource ids in parentheses):

1. `pm grant im.vector.app android.permission.POST_NOTIFICATIONS` (otherwise Element shows an
   "Information: needs permission to display notifications" dialog on every cold start; the driver also
   dismisses that dialog with NOT NOW if it appears).
2. Launch `im.vector.app/im.vector.application.features.Alias`.
3. Splash carousel: tap SIGN IN (`loginSplashAlreadyHaveAccount`). The first tap is sometimes swallowed by the
   carousel; the state machine simply taps again.
4. "Welcome back" for matrix.org: tap EDIT (`editServerButton`).
5. "Select your server": tap the clear icon (`text_input_end_icon`), type `http://10.0.2.2:8449`, tap NEXT
   (`chooseServerSubmit`). Element 1.6.62 accepts the cleartext http URL without any warning.
6. Type `alice` (`loginEditText`) and the password (`loginPasswordEditText`), tap NEXT (`loginSubmit`).
7. "Help improve Element Classic": tap NOT NOW (`later`).
8. (Only if the permission was not pre-granted: system dialog, tap "Don't allow".)
9. Room list (HomeActivity) shows `ghost-<k>` with preview `bob: room ready`.

No verification prompt appears PROVIDED this is alice's first ever login on this server (Element then
bootstraps cross-signing itself). A second login of the same account (after `pm clear`, or on another
device) shows "Verify this device - As of October 2026 unverified devices will not be able to send and
receive messages" and an EMPTY room list; I did not find a way around it except the full reset below.

Keeping the login: the session lives in the AVD's userdata. Tested: `am force-stop` + relaunch (about 40
times) and `adb -s emulator-5592 reboot` (back up in about 75 s; `open_room()` then reached the timeline in
8 s without any login screen). Not tested: killing the emulator process and starting it again with the same
command line; it should behave the same because `-no-snapshot` only disables quick-boot snapshots, as long
as `-wipe-data` is not added. Do not run `pm clear im.vector.app` unless you also reset the server.

## 5. Per-trial reset

Cheap (what `pilot.py` does before every trial; no state is deleted, each trial uses a fresh nonce):

```python
import element_driver as d
d.disarm()                # cancel a leftover proxy arm
d.open_room()             # launches the app if needed, dismisses dialogs, enters the room
d.clear_failed()          # only if the "Messages failed to send" bar is showing
```

Fresh empty room (keeps the login): `d.reset_room(); d.open_room()`. The old room is left by kicking
alice (Element then drops it from the list); it is not purged on the server.

Full reset (new server database, new login; about 1.5 minutes):

```sh
adb -s emulator-5592 shell am force-stop im.vector.app
adb -s emulator-5592 shell pm clear im.vector.app
DOCKER_CONTEXT=colima-r5g-claude-ran docker rm -f gx-element-synapse
DOCKER_CONTEXT=colima-r5g-claude-ran docker volume rm gx_element_synapse
python3 element_driver.py ensure_backend      # recreates container, users, room, proxy; deletes state.json first
python3 element_driver.py login_once
```

New proxy journal (the proxy refuses to reuse a journal): kill the proxy pid reported by
`curl -s -X POST -d '{}' http://127.0.0.1:19226/ping`, then `python3 element_driver.py start_proxy`.

## 6. Pilot

```sh
caffeinate -i -s -t 1500 &    # see the host-sleep hazard below; expires by itself after 25 min
python3 pilot.py run 5        # 5 trials of each of 4 conditions, appends to pilot.jsonl (about 15 min)
python3 pilot.py summary
```

Host-sleep hazard (found the hard way): this Mac idles into "Maintenance Sleep" / DarkWake cycles
(`pmset -g log | grep -E "Sleep  |DarkWake"`; `pmset -g` shows `sleep 1`). While it sleeps the emulator,
the proxy and the driver are all frozen, but `time.time()` keeps counting, so wall-clock lags grow by
10 to 160 s at random. The first pilot run lost about 10 minutes this way (kept as
`pilot_run1_hostsleep.jsonl`). `pilot.py` now records `host_sleep_s` per trial
(wall-clock minus `time.monotonic()`, which does not advance during sleep on macOS) and flags
`timing_contaminated`; in the second run, under `caffeinate -i -s`, `host_sleep_s` was 0.0 in 20/20 trials.

## 7. Stopping what is left running

```sh
adb -s emulator-5592 emu kill                                            # the emulator (only this serial)
kill <pid from: curl -s -X POST -d '{}' http://127.0.0.1:19226/ping>     # the fault proxy
DOCKER_CONTEXT=colima-r5g-claude-ran docker stop gx-element-synapse      # the server (data stays in the volume)
colima stop r5g-claude-ran                                               # the VM, if nothing else needs it
```
