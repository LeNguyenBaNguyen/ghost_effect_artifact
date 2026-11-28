#!/usr/bin/env python3
"""Driver for the Element (im.vector.app 1.6.62) + Synapse + fault-proxy fixture.

Everything lives in this directory. Run with the environment of ../env.sh loaded
(adb on PATH, ANDROID_ADB_SERVER_PORT=5047). Only serial emulator-5592 is touched.

Topology:  Element (emulator) --http--> 10.0.2.2:8449 = fault proxy (host 127.0.0.1:8449)
           --http--> Synapse (docker, host 127.0.0.1:8448).
Ground truth and room management talk to Synapse directly on 8448, never via the proxy.
"""
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERIAL = "emulator-5592"
HS_PORT = 8448            # Synapse on the host loopback
PROXY_PORT = 8449         # fault proxy (what the app talks to, as 10.0.2.2:8449)
CTRL_PORT = 19226         # fault proxy control API
DOCKER_CONTEXT = "colima-r5g-claude-ran"
CONTAINER = "gx-element-synapse"
VOLUME = "gx_element_synapse"
IMAGE = "matrixdotorg/synapse:v1.119.0"
SERVER_NAME = "gx.test"
PKG = "im.vector.app"
ROOM_NAME = "ghostroom"
USERS = {"alice": "alice-synthetic-pw-1", "bob": "bob-synthetic-pw-1"}   # synthetic accounts only
STATE = HERE / "state.json"


# --------------------------------------------------------------------------- helpers
def _http(method, url, body=None, token=None, timeout=20):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"{}")
        except ValueError:
            return e.code, {"raw": raw.decode("utf-8", "replace")}


def _hs(hs_port=HS_PORT):
    return f"http://127.0.0.1:{hs_port}"


def _docker(*args, timeout=120, stdin=None):
    env = dict(os.environ, DOCKER_CONTEXT=DOCKER_CONTEXT)
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, env=env, input=stdin)


def _load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def _save_state(st):
    STATE.write_text(json.dumps(st, indent=1))


def adb(*args, serial=SERIAL, timeout=60):
    """adb -s <serial> ...; returns stdout (text)."""
    return subprocess.run(["adb", "-s", serial, *args], capture_output=True, text=True, timeout=timeout).stdout


def sh(cmd, serial=SERIAL, timeout=60):
    """One device shell command line."""
    return adb("shell", cmd, serial=serial, timeout=timeout)


# --------------------------------------------------------------------------- backend
def _server_up(hs_port=HS_PORT):
    try:
        return _http("GET", _hs(hs_port) + "/_matrix/client/versions", timeout=4)[0] == 200
    except OSError:
        return False


def _proxy_ping(ctrl_port=CTRL_PORT):
    try:
        code, out = _http("POST", f"http://127.0.0.1:{ctrl_port}/ping", {}, timeout=3)
        return out if code == 200 else None
    except OSError:
        return None


def start_proxy(hs_port=HS_PORT, proxy_port=PROXY_PORT, ctrl_port=CTRL_PORT):
    """Start faultproxy.py (local copy) detached, with a fresh journal. No-op if it already answers."""
    p = _proxy_ping(ctrl_port)
    if p:
        return p
    (HERE / "journals").mkdir(exist_ok=True)
    journal = HERE / "journals" / f"proxy-{time.strftime('%Y%m%dT%H%M%S')}.jsonl"
    log = open(HERE / "proxy.log", "ab")
    subprocess.Popen([sys.executable, str(HERE / "faultproxy.py"), "--protocol", "matrix",
                      "--upstream", _hs(hs_port), "--listen-port", str(proxy_port),
                      "--control-port", str(ctrl_port), "--journal", str(journal)],
                     stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(40):
        time.sleep(0.25)
        p = _proxy_ping(ctrl_port)
        if p:
            return p
    raise RuntimeError("fault proxy did not come up; see proxy.log")


def create_server(hs_port=HS_PORT):
    """Create the Synapse container from scratch: named volume, generated config + synapse/overrides.yaml
    (open registration, no federation, no rate limits, encryption off by default), published on
    127.0.0.1:<hs_port>. Refuses to run if the container or the volume already exists. Deletes state.json."""
    if _docker("ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.ID}}").stdout.strip():
        raise RuntimeError("container exists; remove it first (setup.md, full reset)")
    if _docker("volume", "ls", "--filter", f"name=^{VOLUME}$", "--format", "{{.Name}}").stdout.strip():
        raise RuntimeError("volume exists; remove it first (setup.md, full reset)")
    steps = [
        (["volume", "create", VOLUME], None),
        (["run", "--rm", "-v", f"{VOLUME}:/data", "-e", f"SYNAPSE_SERVER_NAME={SERVER_NAME}",
          "-e", "SYNAPSE_REPORT_STATS=no", IMAGE, "generate"], None),
        (["run", "--rm", "-i", "-v", f"{VOLUME}:/data", "--entrypoint", "sh", IMAGE, "-c",
          "cat >> /data/homeserver.yaml"], (HERE / "synapse" / "overrides.yaml").read_text()),
        (["run", "-d", "--name", CONTAINER, "-v", f"{VOLUME}:/data", "-p", f"127.0.0.1:{hs_port}:8008", IMAGE], None),
    ]
    for args, stdin in steps:
        r = _docker(*args, timeout=300, stdin=stdin)
        if r.returncode != 0:
            raise RuntimeError("docker %s failed: %s" % (" ".join(args[:3]), r.stderr[-400:]))
    if STATE.exists():
        STATE.unlink()
    return True


def _shared_secret():
    out = _docker("exec", CONTAINER, "sh", "-c", "grep '^registration_shared_secret' /data/homeserver.yaml").stdout
    m = re.search(r'registration_shared_secret:\s*"?(.*?)"?\s*$', out.strip())
    if not m:
        raise RuntimeError("cannot read registration_shared_secret from the container")
    return m.group(1)


def _admin_register(user, password, admin, hs_port=HS_PORT):
    """Synapse shared-secret registration (lets us make bob a server admin)."""
    url = _hs(hs_port) + "/_synapse/admin/v1/register"
    nonce = _http("GET", url)[1]["nonce"]
    mac = hmac.new(_shared_secret().encode(), digestmod=hashlib.sha1)
    mac.update(b"\x00".join([nonce.encode(), user.encode(), password.encode(), b"admin" if admin else b"notadmin"]))
    return _http("POST", url, dict(nonce=nonce, username=user, password=password, admin=admin, mac=mac.hexdigest()))


def _bob_token(hs_port=HS_PORT):
    st = _load_state()
    tok = st.get("bob_token")
    if tok and _http("GET", _hs(hs_port) + "/_matrix/client/v3/account/whoami", token=tok)[0] == 200:
        return tok
    code, out = _http("POST", _hs(hs_port) + "/_matrix/client/v3/login",
                      {"type": "m.login.password", "identifier": {"type": "m.id.user", "user": "bob"},
                       "password": USERS["bob"], "initial_device_display_name": "gx-observer"})
    if code != 200:
        raise RuntimeError(f"bob login failed: {code} {out}")
    st["bob_token"] = out["access_token"]
    _save_state(st)
    return st["bob_token"]


def ensure_backend(hs_port=HS_PORT, proxy_port=PROXY_PORT, ctrl_port=CTRL_PORT):
    """Server container up, users alice+bob exist, proxy up, a room exists. Idempotent.

    alice is registered WITHOUT a device (inhibit_login) so that the only alice session
    is the one Element creates; bob is a Synapse admin and is the observer / room owner.
    Returns the state dict {room_id, bob_token, ...}.
    """
    if not _server_up(hs_port):
        if os.environ.get("GX_NO_DOCKER"):
            raise RuntimeError("Matrix server not answering on %d; GX_NO_DOCKER set, no docker command issued" % hs_port)
        ps = _docker("ps", "-a", "--filter", f"name=^{CONTAINER}$", "--format", "{{.Status}}")
        if ps.returncode != 0:
            raise RuntimeError("docker context not reachable; run: colima start r5g-claude-ran --activate=false\n" + ps.stderr)
        if ps.stdout.strip():
            _docker("start", CONTAINER)
        else:
            create_server(hs_port)
        for _ in range(60):
            if _server_up(hs_port):
                break
            time.sleep(1)
        else:
            raise RuntimeError("Synapse did not answer on %d" % hs_port)
    # users
    code, out = _admin_register("bob", USERS["bob"], True, hs_port)
    if code not in (200, 400):          # 400 = M_USER_IN_USE
        raise RuntimeError(f"bob registration: {code} {out}")
    code, out = _http("POST", _hs(hs_port) + "/_matrix/client/v3/register",
                      {"username": "alice", "password": USERS["alice"], "inhibit_login": True,
                       "auth": {"type": "m.login.dummy"}})
    if code not in (200, 400):
        raise RuntimeError(f"alice registration: {code} {out}")
    _bob_token(hs_port)
    start_proxy(hs_port, proxy_port, ctrl_port)
    st = _load_state()
    if not st.get("room_id") or not _room_ok(st["room_id"], hs_port):
        reset_room(hs_port)
    return _load_state()


def _room_ok(room_id, hs_port=HS_PORT):
    tok = _bob_token(hs_port)
    code, out = _http("GET", _hs(hs_port) + f"/_matrix/client/v3/rooms/{urllib.parse.quote(room_id)}/joined_members", token=tok)
    return code == 200 and {f"@alice:{SERVER_NAME}", f"@bob:{SERVER_NAME}"} <= set(out.get("joined", {}))


def room_name():
    """Display name of the current test room (state.json); unique per reset_room()."""
    return _load_state().get("room_name", ROOM_NAME)


def reset_room(hs_port=HS_PORT, name=None):
    """Replace the test room by a fresh, empty, UNENCRYPTED one that alice and bob have joined.

    bob creates a public (join_rule=public, not listed) room with a unique name ghost-<k>; alice is
    joined with the Synapse admin API, so no alice API session is ever created; bob seeds one message
    (Element hides rooms without a previewable event). In the previous room bob kicks alice (so
    Element drops it from the room list on the next sync) and then leaves; it is NOT purged, because
    purging removes the leave event before Element has synced it and the dead room then stays listed.
    Returns the new room id. Element must enter the new room afterwards (open_room()).
    """
    tok = _bob_token(hs_port)
    st = _load_state()
    old = st.get("room_id")
    name = name or "ghost-%03d" % (len(st.get("rooms_history", [])) + 1)
    code, out = _http("POST", _hs(hs_port) + "/_matrix/client/v3/createRoom",
                      {"name": name, "preset": "public_chat", "visibility": "private"}, token=tok)
    if code != 200:
        raise RuntimeError(f"createRoom: {code} {out}")
    room = out["room_id"]
    code, out = _http("POST", _hs(hs_port) + f"/_synapse/admin/v1/join/{urllib.parse.quote(room)}",
                      {"user_id": f"@alice:{SERVER_NAME}"}, token=tok)
    if code != 200:
        raise RuntimeError(f"admin join alice: {code} {out}")
    # sanity: the room must not be encrypted
    code, _ = _http("GET", _hs(hs_port) + f"/_matrix/client/v3/rooms/{urllib.parse.quote(room)}/state/m.room.encryption", token=tok)
    if code != 404:
        raise RuntimeError("room unexpectedly has m.room.encryption state")
    # Element's room list hides a room that has no previewable event yet, so seed one message from bob
    code, out = _http("PUT", _hs(hs_port) + f"/_matrix/client/v3/rooms/{urllib.parse.quote(room)}/send/m.room.message/seed{int(time.time()*1000)}",
                      {"msgtype": "m.text", "body": "room ready"}, token=tok)
    if code != 200:
        raise RuntimeError(f"seed message: {code} {out}")
    if old and old != room:
        q = urllib.parse.quote(old)
        _http("POST", _hs(hs_port) + f"/_matrix/client/v3/rooms/{q}/kick",
              {"user_id": f"@alice:{SERVER_NAME}", "reason": "fixture reset"}, token=tok)
        _http("POST", _hs(hs_port) + f"/_matrix/client/v3/rooms/{q}/leave", {}, token=tok)
    st["room_id"] = room
    st["room_name"] = name
    st.setdefault("rooms_history", []).append(room)
    _save_state(st)
    return room


def server_messages(nonce=None, hs_port=HS_PORT):
    """All m.room.message events of the room (oldest first), read as bob; optional body filter."""
    st = _load_state()
    tok, room = _bob_token(hs_port), st["room_id"]
    out, frm = [], None
    for _ in range(200):
        q = {"dir": "b", "limit": "100"}
        if frm:
            q["from"] = frm
        code, page = _http("GET", _hs(hs_port) + f"/_matrix/client/v3/rooms/{urllib.parse.quote(room)}/messages?" + urllib.parse.urlencode(q), token=tok)
        if code != 200:
            raise RuntimeError(f"messages: {code} {page}")
        for ev in page.get("chunk", []):
            if ev.get("type") == "m.room.message":
                body = ev.get("content", {}).get("body", "")
                if nonce is None or nonce in body:
                    out.append(dict(event_id=ev["event_id"], sender=ev["sender"], body=body, ts=ev["origin_server_ts"]))
        frm = page.get("end")
        if not frm or not page.get("chunk"):
            break
    return out[::-1]


def server_copies(nonce, hs_port=HS_PORT):
    """Ground truth: number of messages in the room whose body contains `nonce` (client-server API, as bob)."""
    return len(server_messages(nonce, hs_port))


# --------------------------------------------------------------------------- fault proxy control
def _ctl(path, body, ctrl_port=CTRL_PORT):
    code, out = _http("POST", f"http://127.0.0.1:{ctrl_port}{path}", body, timeout=10)
    if code != 200:
        raise RuntimeError(f"proxy control {path}: {code} {out}")
    return out


def arm_lost_reply(ctrl_port=CTRL_PORT, mode="dropall"):
    """Arm the proxy: the NEXT message send (PUT .../send/<type>/<txnId>) is forwarded, the server
    commits it, and its HTTP reply is held and then reset (never delivered). With the default mode
    "dropall" every OTHER reply (notably the /sync echo) is also withheld from the moment the send is
    matched until release(); with mode "drop" (the original proxy semantics) only the PUT reply is
    lost and Element still shows "Sent" about a second later from the /sync echo. After release()
    everything passes, including a resend with the same txnId. Returns the arm id."""
    _ctl("/disarm", {}, ctrl_port)
    return _ctl("/arm", {"mode": mode}, ctrl_port)["arm_id"]


def arm_status(arm_id, ctrl_port=CTRL_PORT):
    """{mode, request_id (txnId once matched), matched, barrier (server accepted, reply held), released}."""
    return _ctl("/status", {"arm_id": arm_id}, ctrl_port)


def wait_barrier(arm_id, timeout=20.0, ctrl_port=CTRL_PORT):
    """Poll until the armed send was accepted upstream and its reply is being held. Returns status or None."""
    end = time.time() + timeout
    while time.time() < end:
        s = arm_status(arm_id, ctrl_port)
        if s["barrier"]:
            return s
        time.sleep(0.1)
    return None


def release(arm_id, observed_class="reply_dropped", ctrl_port=CTRL_PORT, **receipt):
    """Let the held reply go: the proxy resets the client connection instead of writing the reply.
    Must be called after the barrier (else the proxy refuses); if never called the proxy drops after 60 s."""
    return _ctl("/release", {"arm_id": arm_id, "fault_receipt": dict(observed_class=observed_class, **receipt)}, ctrl_port)


def disarm(ctrl_port=CTRL_PORT):
    """Cancel whatever is armed (used when a trial is invalid before the send happened)."""
    return _ctl("/disarm", {}, ctrl_port)


def journal_rows(ctrl_port=CTRL_PORT):
    """Rows of the running proxy's journal (list of dicts)."""
    p = _proxy_ping(ctrl_port)
    if not p:
        return []
    return [json.loads(l) for l in Path(p["journal"]).read_text().splitlines() if l.strip()]


# --------------------------------------------------------------------------- GUI primitives
import xml.etree.ElementTree as ET

LAUNCH = f"{PKG}/im.vector.application.features.Alias"
HS_URL_IN_APP = f"http://10.0.2.2:{PROXY_PORT}"
LAST = {}                      # side information of the last GUI call (tap windows, cached coordinates)
_DUMP_PATH = "/sdcard/gx_element_dump.xml"


DUMP_STATS = {"ok": 0, "failed": 0, "max_ok_s": 0.0, "failures": []}
DUMP_KILL_S = 8        # `uiautomator dump` occasionally hangs for ~55 s on this image; kill and retry


def dump_xml(serial=SERIAL, tries=4):
    """One uiautomator dump of the current window; returns (xml_text, t_start, t_end) of the attempt
    that succeeded, '' if all attempts failed. Each attempt is killed on the device after DUMP_KILL_S
    seconds; failures are counted in DUMP_STATS (a normal dump takes about 2 s here)."""
    for _ in range(tries):
        t0 = time.time()
        try:
            out = sh(f"rm -f {_DUMP_PATH}; timeout -s 9 {DUMP_KILL_S} uiautomator dump {_DUMP_PATH} >/dev/null 2>&1; "
                     f"cat {_DUMP_PATH} 2>/dev/null", serial, timeout=DUMP_KILL_S + 15)
        except subprocess.TimeoutExpired:
            out = ""
        t1 = time.time()
        if out.lstrip().startswith("<?xml") and out.rstrip().endswith("</hierarchy>"):
            DUMP_STATS["ok"] += 1
            DUMP_STATS["max_ok_s"] = max(DUMP_STATS["max_ok_s"], round(t1 - t0, 2))
            return out, t0, t1
        DUMP_STATS["failed"] += 1
        DUMP_STATS["failures"].append([round(t0, 2), round(t1 - t0, 2)])
        time.sleep(0.4)
    return "", t0, t1


def _rid(n):
    return n.get("resource-id", "").split("/")[-1]


def _center(n):
    a = [int(v) for v in re.findall(r"-?\d+", n.get("bounds", "[0,0][0,0]"))]
    return (a[0] + a[2]) // 2, (a[1] + a[3]) // 2


def _find(root, rid=None, text=None, desc=None):
    out = []
    for n in root.iter("node"):
        if rid is not None and _rid(n) != rid:
            continue
        if text is not None and n.get("text") != text:
            continue
        if desc is not None and n.get("content-desc") != desc:
            continue
        out.append(n)
    return out


def _tap(x, y, serial=SERIAL):
    sh(f"input tap {x} {y}", serial)


def _tap_node(n, serial=SERIAL):
    _tap(*_center(n), serial=serial)


def _type(text, serial=SERIAL):
    # `input text` treats %s as a space; quote for the device shell
    arg = text.replace("%", "%%").replace(" ", "%s").replace("'", "'\\''")
    sh(f"input text '{arg}'", serial)


def screen_of(root):
    """Classify a parsed dump: room | home | splash | login | server | analytics | permission | dialog | other."""
    if root is None:
        return "nodump"
    pkgs = {n.get("package") for n in root.iter("node")}
    if _find(root, rid="permission_deny_button"):
        return "permission"
    if PKG not in pkgs:
        return "other"
    if _find(root, rid="alertTitle") or _find(root, rid="button1"):
        return "dialog"
    if _find(root, rid="timelineRecyclerView") or _find(root, rid="composerEditText"):
        return "room"
    if _find(root, rid="newLayoutCreateChatButton") or _find(root, rid="roomNameView") or _find(root, rid="roomListView"):
        return "home"
    if _find(root, rid="loginSplashAlreadyHaveAccount"):
        return "splash"
    if _find(root, rid="chooseServerSubmit"):
        return "server"
    if _find(root, rid="editServerButton") or _find(root, rid="loginSubmit"):
        return "login"
    if _find(root, rid="later") and _find(root, rid="submit"):
        return "analytics"
    return "other"


def snapshot(serial=SERIAL):
    """(root|None, screen, xml, t_start, t_end) of one dump."""
    xml, t0, t1 = dump_xml(serial)
    root = None
    if xml:
        try:
            root = ET.fromstring(xml)
        except ET.ParseError:
            root = None
    return root, screen_of(root), xml, t0, t1


def save_example(tag, xml=None, serial=SERIAL, folder="examples"):
    """Write examples/<tag>.xml (given or fresh dump) and examples/<tag>.png (screenshot)."""
    d = HERE / folder
    d.mkdir(exist_ok=True)
    if xml is None:
        xml = dump_xml(serial)[0]
    (d / f"{tag}.xml").write_text(xml)
    png = subprocess.run(["adb", "-s", serial, "exec-out", "screencap", "-p"], capture_output=True, timeout=30).stdout
    (d / f"{tag}.png").write_bytes(png)
    return str(d / f"{tag}.xml")


# --------------------------------------------------------------------------- app lifecycle
def force_stop(serial=SERIAL):
    """am force-stop im.vector.app. Returns (t_before, t_after) epoch seconds."""
    t0 = time.time()
    sh(f"am force-stop {PKG}", serial)
    return t0, time.time()


def relaunch(serial=SERIAL):
    """Start Element from the launcher intent (cold start after force_stop). Returns the epoch time
    just before the start command was issued; LAST['relaunch'] has (t_before, t_after, am output)."""
    t0 = time.time()
    out = sh(f"am start -W -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n {LAUNCH}", serial)
    LAST["relaunch"] = (t0, time.time(), out.strip()[-160:])
    return t0


def app_pid(serial=SERIAL):
    return sh(f"pidof {PKG}", serial).strip()


def goto_home(serial=SERIAL, timeout=30):
    """Bring Element's room list (HomeActivity) to the front. Returns True on success."""
    end = time.time() + timeout
    steps = LAST["goto_home"] = []
    while time.time() < end:
        root, scr, *_ = snapshot(serial)
        steps.append(scr)
        if scr == "home":
            return True
        if scr == "room":
            sh("input keyevent 4", serial)            # back (first back may only close the keyboard)
        elif scr == "dialog":
            b = _find(root, rid="button2") or _find(root, rid="button1")
            _tap_node(b[0], serial)
        elif scr in ("other", "nodump"):
            relaunch(serial)
        else:
            return False                              # onboarding screens: not logged in
        time.sleep(0.8)
    return False


def open_room(name=None, serial=SERIAL, timeout=40, keep_xml=False):
    """Navigate to the timeline of room `name` (launches the app if needed, dismisses the
    notification-permission information dialog). Returns {"ok", "t_open", "steps"}; t_open is the end
    time of the first dump that shows the room timeline. With keep_xml=True that dump is returned too
    ("xml", "t_dump_start"), so read_timeline_xml() can classify it without a second dump."""
    name = name or room_name()
    steps, end = [], time.time() + timeout
    while time.time() < end:
        root, scr, xml, t0, t1 = snapshot(serial)
        steps.append(scr)
        if scr == "room":
            title = _find(root, rid="roomToolbarTitleView")
            if title and title[0].get("text") == name:
                out = {"ok": True, "t_open": t1, "steps": steps}
                if keep_xml:
                    out.update(xml=xml, t_dump_start=t0)
                return out
            sh("input keyevent 4", serial)
        elif scr == "home":
            rows = _find(root, rid="roomNameView", text=name)
            if rows:
                _tap_node(rows[0], serial)
            else:
                time.sleep(1.0)                       # room list still loading / syncing
        elif scr == "dialog":
            b = _find(root, rid="button2") or _find(root, rid="button1")
            _tap_node(b[0], serial)
        elif scr in ("other", "nodump"):
            relaunch(serial)
            time.sleep(1.0)
        else:
            return {"ok": False, "t_open": None, "steps": steps, "reason": "not logged in (%s)" % scr}
        time.sleep(0.3)
    return {"ok": False, "t_open": None, "steps": steps, "reason": "timeout"}


# --------------------------------------------------------------------------- onboarding
def _delete_alice_devices(hs_port=HS_PORT):
    """Remove every existing alice device (admin API) so a fresh GUI login is alice's ONLY session.
    NOTE: this does NOT remove alice's cross-signing keys, so it does not avoid Element's
    "Verify this device" gate on a second login; only a fresh server database does (setup.md, full reset)."""
    tok = _bob_token(hs_port)
    u = urllib.parse.quote(f"@alice:{SERVER_NAME}")
    code, out = _http("GET", _hs(hs_port) + f"/_synapse/admin/v2/users/{u}/devices", token=tok)
    ids = [d["device_id"] for d in out.get("devices", [])] if code == 200 else []
    if ids:
        _http("POST", _hs(hs_port) + f"/_synapse/admin/v2/users/{u}/delete_devices", {"devices": ids}, token=tok)
    return ids


def login_once(user="alice", password=None, hs_url=HS_URL_IN_APP, serial=SERIAL, timeout=180):
    """Drive Element's first-run onboarding: Sign in -> Edit server -> hs_url -> user/password ->
    analytics 'Not now' -> notification permission 'Don't allow' -> room list. No-op (returns
    {"ok": True, "already": True}) when a session exists. The login state persists in the AVD's
    userdata across force-stops and normal reboots (the emulator runs with -no-snapshot).
    Must be alice's FIRST login on this server database: on a later login Element 1.6.62 shows
    "Verify this device" and an empty room list; that case returns {"ok": False, "reason": "unverified_device_gate"}."""
    password = password or USERS[user]
    host = hs_url.split("://", 1)[-1]
    steps, end = [], time.time() + timeout
    sh(f"pm grant {PKG} android.permission.POST_NOTIFICATIONS", serial)   # avoids a dialog at every cold start
    relaunch(serial)
    time.sleep(3)
    while time.time() < end:
        root, scr, *_ = snapshot(serial)
        steps.append(scr)
        if scr in ("home", "room"):
            if _find(root, rid="verify_button"):
                return {"ok": False, "steps": steps, "reason": "unverified_device_gate"}
            return {"ok": True, "already": steps.count("login") == 0, "steps": steps}
        if scr == "splash":
            if "splash" not in steps[:-1]:
                LAST["deleted_devices"] = _delete_alice_devices()
            _tap_node(_find(root, rid="loginSplashAlreadyHaveAccount")[0], serial)
        elif scr == "login":
            sel = _find(root, rid="selectedServerName")
            user_f, pw_f = _find(root, rid="loginEditText"), _find(root, rid="loginPasswordEditText")
            if not sel or sel[0].get("text") != host or not user_f:
                _tap_node(_find(root, rid="editServerButton")[0], serial)
            else:
                _tap_node(user_f[0], serial); time.sleep(0.6); _type(user, serial)
                _tap_node(pw_f[0], serial); time.sleep(0.6); _type(password, serial)
                time.sleep(0.5)
                sub = _find(snapshot(serial)[0], rid="loginSubmit")     # the form moves when the keyboard opens
                _tap_node(sub[0], serial)
                time.sleep(4)
        elif scr == "server":
            clear = _find(root, rid="text_input_end_icon")
            if clear:
                _tap_node(clear[0], serial); time.sleep(0.5)
            _type(hs_url, serial); time.sleep(0.5)
            _tap_node(_find(snapshot(serial)[0], rid="chooseServerSubmit")[0], serial)
            time.sleep(3)
        elif scr == "analytics":
            _tap_node(_find(root, rid="later")[0], serial)
        elif scr == "permission":
            _tap_node(_find(root, rid="permission_deny_button")[0], serial)
        elif scr == "dialog":
            b = _find(root, rid="button2") or _find(root, rid="button1")
            _tap_node(b[0], serial)
        time.sleep(1.5)
    return {"ok": False, "steps": steps, "reason": "timeout"}


# --------------------------------------------------------------------------- compose / send
def compose(text, serial=SERIAL, clear=True):
    """Type `text` into the room composer WITHOUT sending. The room must be open. Returns True when a
    fresh dump shows exactly `text` in the composer and the Send button; caches the Send button
    position for tap_send()."""
    root, scr, *_ = snapshot(serial)
    if scr != "room":
        LAST["compose"] = {"error": "wrong_screen:" + scr}
        return False
    ed = _find(root, rid="composerEditText")
    if not ed:
        LAST["compose"] = {"error": "no composer"}
        return False
    _tap_node(ed[0], serial)
    time.sleep(0.5)
    if clear and _find(root, rid="sendButton"):       # leftover draft: select all + delete
        sh("input keycombination 113 29; input keyevent 67", serial)
    _type(text, serial)
    time.sleep(0.4)
    root, scr, *_ = snapshot(serial)
    ed = _find(root, rid="composerEditText") if root is not None else []
    send = _find(root, rid="sendButton") if root is not None else []
    ok = bool(ed and ed[0].get("text") == text and send)
    LAST["compose"] = {"composer_text": ed[0].get("text") if ed else None,
                       "send_xy": _center(send[0]) if send else None}
    return ok


def tap_send(serial=SERIAL):
    """The commit tap on the composer's Send button. Returns the epoch time just before the tap command
    is issued (the tap lands inside LAST['tap_send'] = (t_before, t_after)). Raises if there is no Send button."""
    xy = (LAST.get("compose") or {}).get("send_xy")
    if not xy:
        send = _find(snapshot(serial)[0], rid="sendButton")
        if not send:
            raise RuntimeError("no Send button (composer empty or wrong screen)")
        xy = _center(send[0])
    t0 = time.time()
    _tap(*xy, serial=serial)
    LAST["tap_send"] = (t0, time.time())
    LAST["compose"] = None
    return t0


def clear_failed(serial=SERIAL):
    """Delete all failed (unsent) messages of the open room via the 'Messages failed to send' bar
    (trash icon, then confirm). Returns True if the bar was there and is gone afterwards."""
    root, scr, *_ = snapshot(serial)
    btn = _find(root, rid="failedMessagesDeleteAllButton") if root is not None else []
    if not btn:
        return False
    _tap_node(btn[0], serial)
    time.sleep(1.0)
    root, scr, *_ = snapshot(serial)
    ok = _find(root, rid="button1") if root is not None else []
    if ok:
        _tap_node(ok[0], serial)
        time.sleep(1.0)
    root, scr, *_ = snapshot(serial)
    return root is not None and not _find(root, rid="failedMessagesDeleteAllButton")


# --------------------------------------------------------------------------- readers
_STATE_BY_DESC = {"Sent": "sent", "Sending": "sending", "Failed": "failed", "Sending failed": "failed"}


def parse_timeline(root, nonce):
    """Pure function over a parsed room dump. Rows = direct children of timelineRecyclerView."""
    rv = _find(root, rid="timelineRecyclerView")
    if not rv:
        return {"present": False, "state": "unknown", "raw": {"reason": "no_timeline"}}
    rows, banner = [], None
    for n in _find(root, rid="failedMessagesWarningTextView"):
        banner = n.get("text", "")                    # "Messages failed to send" bar above the composer
    items = list(rv[0])
    for idx, item in enumerate(items):
        texts = [n.get("text", "") for n in item.iter("node") if _rid(n) == "messageTextView"]
        if not any(nonce in t for t in texts):
            continue
        ind = [n for n in item.iter("node") if _rid(n) == "messageSendStateImageView"]
        fail = [n for n in item.iter("node") if _rid(n) in ("messageFailToSendIndicator", "messageFailedToSendIndicator")]
        desc = ind[0].get("content-desc") if ind else None
        st = _STATE_BY_DESC.get(desc, "unknown") if ind else "unknown"
        if fail:
            st = "failed"
        rows.append({"index": idx, "text": texts, "indicator": desc, "fail_view": bool(fail), "state": st,
                     "bounds": item.get("bounds")})
    # an own row without indicator that is followed by a later row carrying "Sent" was sent earlier:
    # Element keeps the tick only on the most recent sent event and appends local echoes at the bottom.
    last_sent = max([r["index"] for r in rows if r["state"] == "sent"] +
                    [i for i, item in enumerate(items)
                     if any(_rid(n) == "messageSendStateImageView" and n.get("content-desc") == "Sent" for n in item.iter("node"))] + [-1])
    for r in rows:
        if r["state"] == "unknown" and r["indicator"] is None and r["index"] < last_sent:
            r["state"], r["inferred"] = "sent", True
    raw = {"copies": len(rows), "rows": rows, "banner": banner, "n_items": len(items)}
    if not rows:
        return {"present": False, "state": "unknown", "raw": raw}
    states = [r["state"] for r in rows]
    # the summary state is the LEAST settled one, so duplicates never hide a pending/failed copy
    for s in ("failed", "sending", "unknown", "sent"):
        if s in states:
            return {"present": True, "state": s, "raw": raw}


def read_timeline(nonce, serial=SERIAL, keep_xml=False):
    """Read the open room timeline from ONE uiautomator dump.
    Returns {"present": bool, "state": "sent"|"sending"|"failed"|"unknown", "raw": {...}}.
    raw: copies (visible rows containing nonce), rows[{text, indicator (content-desc of the send-state
    icon or None), state}], banner, screen, t_dump_start, t_dump_end. Wrong screen / failed dump ->
    present False, state "unknown", raw.reason. present False on the right screen means: not among the
    rows currently laid out (the reader does not scroll)."""
    root, scr, xml, t0, t1 = snapshot(serial)
    if scr != "room":
        out = {"present": False, "state": "unknown", "raw": {"reason": "wrong_screen:" + scr}}
    else:
        out = parse_timeline(root, nonce)
    out["raw"].update(screen=scr, t_dump_start=t0, t_dump_end=t1)
    if keep_xml:
        out["raw"]["xml"] = xml
    return out


def read_timeline_xml(xml, nonce, t_dump_start=None, t_dump_end=None):
    """read_timeline() over an already captured dump (e.g. the one open_room(keep_xml=True) returned)."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        root = None
    scr = screen_of(root)
    out = parse_timeline(root, nonce) if scr == "room" else \
        {"present": False, "state": "unknown", "raw": {"reason": "wrong_screen:" + scr}}
    out["raw"].update(screen=scr, t_dump_start=t_dump_start, t_dump_end=t_dump_end)
    return out


def read_roomlist(nonce, name=None, serial=SERIAL, navigate=True):
    """Read the room-list preview line of room `name` (HomeActivity). With navigate=True the driver
    first goes to the room list (BACK from the room). Returns {"present": bool, "preview": str|None, "raw"}."""
    name = name or room_name()
    if navigate:
        goto_home(serial)
    root, scr, xml, t0, t1 = snapshot(serial)
    raw = {"screen": scr, "t_dump_start": t0, "t_dump_end": t1}
    if scr != "home":
        raw["reason"] = "wrong_screen:" + scr
        return {"present": False, "preview": None, "raw": raw}
    # a room row = the common parent that holds roomNameView and subtitleView
    parent = {c: p for p in root.iter() for c in p}
    for nm in _find(root, rid="roomNameView", text=name):
        p = nm
        for _ in range(4):
            p = parent.get(p)
            if p is None:
                break
            sub = [n for n in p.iter("node") if _rid(n) == "subtitleView"]
            if sub:
                prev = sub[0].get("text", "")
                raw.update(time=[n.get("text") for n in p.iter("node") if _rid(n) == "roomLastEventTimeView"],
                           unread=[n.get("text") for n in p.iter("node") if _rid(n) == "roomUnreadCounterBadgeView"],
                           failed_icon=[_rid(n) for n in p.iter("node") if "ail" in _rid(n)])
                return {"present": nonce in prev, "preview": prev, "raw": raw}
    raw["reason"] = "room_row_not_found"
    return {"present": False, "preview": None, "raw": raw}


if __name__ == "__main__":
    import pprint
    fn = sys.argv[1] if len(sys.argv) > 1 else "ensure_backend"
    pprint.pprint(globals()[fn](*sys.argv[2:]))
