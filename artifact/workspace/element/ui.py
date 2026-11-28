#!/usr/bin/env python3
"""Tiny uiautomator helper: ui.py <serial> [dump | tap X Y | taptext TEXT | start COMPONENT | back]; prints visible nodes."""
import re, subprocess, sys, time
S = sys.argv[1]
def sh(*a, t=40): return subprocess.run(["adb", "-s", S, "shell", *a], capture_output=True, text=True, timeout=t).stdout
def nodes():
    x = sh("uiautomator dump /sdcard/gx_r.xml >/dev/null 2>&1; cat /sdcard/gx_r.xml")
    out = []
    for m in re.finditer(r"<node [^>]*>", x):
        n = m.group(0); g = lambda k: (re.search(k + r'="([^"]*)"', n) or [None, ""])[1]
        if g("text") or g("content-desc"):
            out.append((g("text"), g("content-desc"), g("resource-id").split("/")[-1], g("class").split(".")[-1], g("bounds"), g("clickable")))
    return out
def center(b):
    a = [int(v) for v in re.findall(r"\d+", b)]; return (a[0] + a[2]) // 2, (a[1] + a[3]) // 2
if len(sys.argv) > 2:
    c = sys.argv[2]
    if c == "tap": sh("input", "tap", sys.argv[3], sys.argv[4])
    elif c == "taptext":
        for n in nodes():
            if sys.argv[3] in (n[0], n[1]):
                x, y = center(n[4]); sh("input", "tap", str(x), str(y)); break
        else: print("NOT FOUND", sys.argv[3])
    elif c == "start": print(sh("am", "start", "-W", "-n", sys.argv[3])[-200:])
    elif c == "back": sh("input", "keyevent", "4")
    time.sleep(1.5)
print(sh("dumpsys window | grep -E 'mCurrentFocus' | head -1").strip())
for n in nodes(): print(n)
