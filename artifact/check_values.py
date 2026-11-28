#!/usr/bin/env python3
"""Quick check: regenerate every number of the GhostEffect paper from the included data and compare it with
expected/paper_values.json (and the generated table bodies with expected/tables.json).

    python3 check_values.py                 # analyses + generators + comparison, a few minutes, offline
    python3 check_values.py --tests         # also run the unit tests of runtime/ and runtime-v2/
    python3 check_values.py --no-reanalyze  # use the shipped summary.json files of the agent and Element stages
    python3 check_values.py --keep-work     # keep output/work/ (the scratch copy of the workspace)

Nothing in workspace/, prior/ or expected/ is modified. The analysis scripts write summary files next to the
episode records, so this script first copies the workspace (without screen dumps and SQLite stores, which no
analysis reads) to output/work/ and runs everything there. Outputs:

    output/generated-reframe/   macros.tex, macros.csv and table bodies written by workspace/paper/gen_macros.py
    output/generated-prior/     macros written by prior/scripts/render.py
    output/check_report.json    one entry per expected value: expected, obtained, match
    output/check_report.csv     the same as a table
    output/logs/                stdout and stderr of every step

Only the Python standard library is needed (Python 3.10 or later; the paper's numbers were produced with 3.15).
Exit status 0 when every value matches, 1 otherwise.
"""
import argparse, csv, json, os, re, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WS, PRIOR, EXP = HERE / "workspace", HERE / "prior", HERE / "expected"
# Two generated fields are local dates and times (stage start dates, one clock time). The experiments ran in UTC+7.
TZ = "Asia/Ho_Chi_Minh"


def run(cmd, cwd, log, env):
    t0 = time.time()
    p = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, env=env)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("$ %s\n(cwd %s, exit %d, %.1f s)\n--- stdout\n%s\n--- stderr\n%s\n"
                   % (" ".join(map(str, cmd)), cwd, p.returncode, time.time() - t0, p.stdout, p.stderr))
    status = "ok" if p.returncode == 0 else "FAILED (exit %d)" % p.returncode
    print("  %-62s %s  %.1f s" % (" ".join(str(c) for c in cmd[1:])[:62], status, time.time() - t0))
    return p.returncode == 0


def parse_reframe(path):
    out = {}
    for l in open(path, encoding="utf-8"):
        m = re.match(r'\\expandafter\\def\\csname gx@(.+?)\\endcsname\{(.*)\}% ', l)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def parse_prior(gen_dir):
    out = {}
    for f in sorted(Path(gen_dir).glob("macros*.tex")):
        for m in re.finditer(r'\\newcommand\{\\(\w+)\}\{(.*)\\xspace\}', f.read_text(encoding="utf-8")):
            out[m.group(1)] = m.group(2)
    return out


NUM = re.compile(r'-?\d+(?:\{,\}\d{3})*(?:\.\d+)?')


def numbers(row):
    """Numeric tokens of a table row, ignoring macro names, the row label (first cell) and world labels such as W1.
    The manuscript relabelled some rows by hand (for example "Bounded, HB" became "Wait, 5--60 s"), so labels are not
    compared; every count, percentage, bound and time is."""
    row = re.sub(r'\\[A-Za-z]+(\{[^}]*\})?', ' ', row)          # \oursrow, \tgroup{6}{...}, \texttt{...}
    toks = []
    cells = row.split("&")
    for cell in (cells[1:] if len(cells) > 1 else cells):
        cell = cell.strip()
        if re.fullmatch(r'[A-Za-z]+\d+[a-z]?', cell):              # world labels like W1, W1d, S
            continue
        toks += [t.replace("{,}", "") for t in NUM.findall(cell)]
    return toks


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(HERE / "output"))
    ap.add_argument("--tests", action="store_true", help="also run the runtime unit tests")
    ap.add_argument("--no-reanalyze", action="store_true", help="skip the agent and Element-cert2 analysis scripts")
    ap.add_argument("--keep-work", action="store_true")
    a = ap.parse_args()
    out = Path(a.out).resolve()
    work, logs = out / "work", out / "logs"
    for d in (work, logs, out / "generated-reframe", out / "generated-prior"):
        if d.exists():
            shutil.rmtree(d)
    env = dict(os.environ, TZ=TZ, PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0")
    py = sys.executable
    t_all = time.time()

    print("1. Copying the workspace to %s (without screen dumps and stores)" % work)
    keep = ["runtime", "runtime-v2", "agent", "calendar", "element", "element-cert2", "element-cert3", "runs", "paper"]
    ign = shutil.ignore_patterns("*.xml", "*.db", "*.db-wal", "*.db-shm", "*.png", "__pycache__", "radicale-store")
    for d in keep:
        shutil.copytree(WS / d, work / d, ignore=ign)

    print("2. Analyses")
    ok = True
    steps = []
    if not a.no_reanalyze:
        steps += [[py, "agent/analyze.py", "--stage", "main"], [py, "agent/fresh2_analyze.py", "--stage", "main"],
                  [py, "element-cert2/cert2_analyze.py"]]
    steps += [[py, "runtime/make_results.py", "--check"], [py, "runtime-v2/make_results.py", "--check"]]
    for i, cmd in enumerate(steps):
        ok &= run(cmd, work, logs / ("analysis-%d.log" % i), env)
    if a.tests:
        for i, d in enumerate(("runtime", "runtime-v2")):
            ok &= run([py, "-m", "unittest", "discover", "-s", "tests"], work / d, logs / ("tests-%s.log" % d), env)

    print("3. Generators")
    ok &= run([py, "paper/gen_macros.py", "--out", str(out / "generated-reframe")], work, logs / "gen_macros.log", env)
    ok &= run([py, "-I", str(PRIOR / "scripts" / "render.py"), "--output-dir", str(out / "generated-prior")],
              out, logs / "render_prior.log", env)
    for p in out.glob(".render-*"):
        shutil.rmtree(p, ignore_errors=True)

    print("4. Comparison")
    E = json.load(open(EXP / "paper_values.json", encoding="utf-8"))["values"]
    got_r = parse_reframe(out / "generated-reframe" / "macros.tex") if (out / "generated-reframe" / "macros.tex").exists() else {}
    got_p = parse_prior(out / "generated-prior")
    report = []
    for e in E:
        k, g = e["key"], e["group"]
        if g == "reframe":
            obt = got_r.get(k)
        elif g == "prior":
            obt = got_p.get(k)
        else:                                                         # a figure literal derived from macros
            expr = e["derived_from"]
            m = re.fullmatch(r'100\*(\S+)/(\S+)', expr)
            try:
                if m:
                    v = 100.0 * float(got_r[m.group(1)]) / float(got_r[m.group(2)])
                    obt = e["value_tex"] if abs(v - float(e["value_tex"])) < 1e-6 else "%.7f" % v
                else:
                    obt = got_r.get(expr)
            except (KeyError, ValueError, ZeroDivisionError):
                obt = None
        report.append(dict(key=k, group=g, expected=e["value_tex"], obtained=obt, match=(obt == e["value_tex"])))
    # tables: compare the numbers of each row
    T = json.load(open(EXP / "tables.json", encoding="utf-8"))["files"]
    for name, body in sorted(T.items()):
        p = out / "generated-reframe" / name
        gb = p.read_text(encoding="utf-8") if p.exists() else ""
        er = [l for l in body.splitlines() if l.strip() and not l.startswith("%")]
        gr = [l for l in gb.splitlines() if l.strip() and not l.startswith("%")]
        same_n = len(er) == len(gr) and all(numbers(x) == numbers(y) for x, y in zip(er, gr))
        report.append(dict(key="table:" + name, group="table", expected="%d rows, numbers as in the paper" % len(er),
                           obtained=("%d rows, numbers identical%s" % (len(gr), "" if gb == body else " (row labels differ)"))
                           if same_n else "%d rows, numbers DIFFER" % len(gr), match=same_n))
    # secondary: every generated reframe macro, used in the paper or not
    allexp = {r["key"]: r["value_tex"] for r in csv.DictReader(open(EXP / "all_reframe_macros.csv", encoding="utf-8"))}
    all_match = sum(1 for k, v in allexp.items() if got_r.get(k) == v)

    out.mkdir(parents=True, exist_ok=True)
    json.dump(dict(steps_ok=ok, timezone=TZ, python=sys.version.split()[0], results=report,
                   all_generated_reframe_macros=dict(expected=len(allexp), matched=all_match,
                                                     missing=sorted(k for k in allexp if k not in got_r)[:50],
                                                     differing=sorted(k for k in allexp if k in got_r and got_r[k] != allexp[k])[:50])),
              open(out / "check_report.json", "w", encoding="utf-8"), indent=1)
    with open(out / "check_report.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow(["key", "group", "expected", "obtained", "match"])
        for r in report:
            w.writerow([r["key"], r["group"], r["expected"], r["obtained"], r["match"]])
    if not a.keep_work:
        shutil.rmtree(work, ignore_errors=True)

    bad = [r for r in report if not r["match"]]
    for g in ("reframe", "prior", "figure", "table"):
        rs = [r for r in report if r["group"] == g]
        print("  %-8s %4d of %4d match" % (g, sum(r["match"] for r in rs), len(rs)))
    print("  all generated reframe macros (secondary): %d of %d match" % (all_match, len(allexp)))
    for r in bad[:40]:
        print("  MISMATCH %-40s expected %-16s obtained %s" % (r["key"], r["expected"], r["obtained"]))
    print("Total: %d of %d paper values match; every step succeeded: %s; %.0f s. Report: %s"
          % (len(report) - len(bad), len(report), ok, time.time() - t_all, out / "check_report.json"))
    return 0 if (ok and not bad) else 1


if __name__ == "__main__":
    sys.exit(main())
