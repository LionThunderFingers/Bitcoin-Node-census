#!/usr/bin/env python3
"""
Count reachable node addresses that switched between the SHA256 chain and BLAKE2b.

Reads the private daily seeder dumps (dumps/YYYY/YYYY-MM-DD.dump.xz) and writes COUNTS ONLY to
switched-nodes.json. No address, user agent or other per-node value reaches the output or the
log. The per-address working state stays in a private file next to it.

What counts, and why:

* A node's state is BLAKE2b if bit 28 of its services is set, otherwise SHA256. The seeder only
  takes services from a completed handshake, so an address that never answered has no state.
* A CHECK is a handshake newer than the last one seen for that address. The dump repeats the
  last known record of a silent node for ever, so a row whose lastSuccess has not moved is old
  news and is ignored. One dump gives at most one check per address.
* An address SWITCHED when the first check on record was on one chain and the latest
  CONFIRM_CHECKS checks in a row are all on the other. It is dated to the first of those.
* An address that changed chain FLAP_CHANGES times or more is usually two separate nodes taking
  turns behind one address. It needs FLAP_CONFIRM_CHECKS in a row before it counts.
* Everything else that ever answered on both chains is published too, as "unconfirmed" (changed,
  too few checks yet) or "back_and_forth", so nothing is dropped silently. This matters: the
  confirmation rule removes more switches to SHA256 than to BLAKE2b.

Runs once a day. Only archives not read before are opened. The result never depends on that:
deleting the state rebuilds it from the archives and gives the same output.

  gen_switched_nodes.py ARCHIVE_DIR STATE_DIR   update STATE_DIR/{state.tsv,switched-nodes.json}
  gen_switched_nodes.py --check FILE            validate a result and print it (seed-publish)
  gen_switched_nodes.py --self-test
"""
import calendar
import glob
import json
import lzma
import os
import re
import sys
import time

CONFIRM_CHECKS = 3
FLAP_CHANGES = 3
FLAP_CONFIRM_CHECKS = 14
DAY = 86400
NETS = ("tor", "i2p", "ipv4", "ipv6")
STATE_FORMAT = "switched-state-1"
_DAY_RE = re.compile(r"\d{4}-\d\d-\d\d")
_ARCHIVE_RE = re.compile(r"(\d{4}-\d\d-\d\d)\.dump\.xz")


def log(msg):
    print(msg, file=sys.stderr)


def day_ts(day):
    return calendar.timegm(time.strptime(day, "%Y-%m-%d"))


def day_name(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def network(addr):
    if addr.startswith("["):
        return "ipv6"
    host = addr.rsplit(":", 1)[0]
    return "tor" if host.endswith(".onion") else "i2p" if host.endswith(".i2p") else "ipv4"


# ---- reading one dump ------------------------------------------------------------------------

def read_dump(path, day, nodes):
    """Fresh checks in one dump: ([(addr, lastSuccess, state)], newest handshake).

    Read to the end before anything is applied, so a truncated archive changes nothing.
    """
    newest_ok = day_ts(day) + 2 * DAY       # a handshake from the future is a broken row
    fresh, newest = [], 0
    with lzma.open(path, "rb") as fh:
        for line in fh:
            if line.startswith(b"#"):
                continue
            f = line.split(None, 10)
            if len(f) < 11:
                continue
            try:
                last = int(f[2])
                blake2b = int(f[9], 16) >> 28 & 1
                addr = f[0].decode("ascii")
            except ValueError:
                continue
            if not 0 < last <= newest_ok:
                continue
            newest = max(newest, last)
            known = nodes.get(addr)
            if known is None or last > known[0]:
                fresh.append((addr, last, blake2b))
    return fresh, newest


def apply_checks(nodes, fresh, day):
    """nodes[addr] = (lastSuccess, first state, state now, checks in a row, since day, changes)"""
    day = sys.intern(day)
    for addr, last, state in fresh:
        k = nodes.get(addr)
        if k is None:
            nodes[addr] = (last, state, state, 1, day, 0)
        elif last <= k[0]:
            continue                        # the same address twice in one dump
        elif k[2] == state:
            nodes[addr] = (last, k[1], state, k[3] + 1, k[4], k[5])
        else:
            nodes[addr] = (last, k[1], state, 1, day, k[5] + 1)


# ---- private state ---------------------------------------------------------------------------

def write_atomic(path, chunks, mode):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="ascii", newline="\n") as fh:
        fh.writelines(chunks)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def save_state(path, archives, as_of, nodes):
    def lines():
        yield json.dumps({"format": STATE_FORMAT, "as_of": as_of, "archives": archives}) + "\n"
        for addr, v in nodes.items():
            yield "%s\t%d\t%d\t%d\t%d\t%s\t%d\n" % ((addr,) + v)
        yield "end\t%d\n" % len(nodes)      # proves the file is whole
    write_atomic(path, lines(), 0o600)


def load_state(path):
    """(archives, as_of, nodes), or None when the state is missing, damaged or another format."""
    try:
        with open(path, encoding="ascii") as fh:
            head = json.loads(next(fh))
            if head["format"] != STATE_FORMAT:
                return None
            nodes, ended = {}, False
            for line in fh:
                f = line.rstrip("\n").split("\t")
                if f[0] == "end":
                    ended = int(f[1]) == len(nodes)
                    break
                nodes[f[0]] = (int(f[1]), int(f[2]), int(f[3]), int(f[4]),
                               sys.intern(f[5]), int(f[6]))
        archives = {str(d): (str(sig), int(ok)) for d, (sig, ok) in head["archives"].items()}
        return (archives, int(head["as_of"]), nodes) if ended else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, StopIteration):
        log("switched-nodes: the state file is damaged, ignoring it")
        return None


# ---- the daily update ------------------------------------------------------------------------

def find_archives(root):
    found = {}
    for path in glob.glob(os.path.join(root, "[0-9]" * 4, "*.dump.xz")):
        m = _ARCHIVE_RE.fullmatch(os.path.basename(path))
        if m:
            st = os.stat(path)
            found[m.group(1)] = (path, "%d:%d" % (st.st_size, st.st_mtime))
    return found


def rebuild_reason(seen, found):
    if not seen:
        return None
    if any(d in seen and seen[d][0] != sig for d, (_, sig) in found.items()):
        return "an archive already read has changed"
    if any(d not in seen and d < max(seen) for d in found):
        return "an archive older than the newest one read has appeared"
    return None


def update(archive_dir, state_dir):
    """Read the new archives, save state and result. Returns the result."""
    found = find_archives(archive_dir)
    state_path = os.path.join(state_dir, "state.tsv")
    seen, as_of, nodes = load_state(state_path) or ({}, 0, {})
    # Checks must be applied oldest first, so a late or repaired archive means starting over.
    # Not if archives already counted are gone from the disk: that would shorten the record.
    why = rebuild_reason(seen, found)
    if why and any(ok and d not in found for d, (_, ok) in seen.items()):
        log("switched-nodes: %s, but older archives are gone, so not rebuilding" % why)
    elif why:
        log("switched-nodes: %s, rebuilding" % why)
        seen, as_of, nodes = {}, 0, {}

    newest_seen = max(seen, default="")
    for day in sorted(d for d in found if d > newest_seen):
        path, sig = found[day]
        try:
            fresh, newest = read_dump(path, day, nodes)
            if not newest:
                raise ValueError("no usable rows")
        except (lzma.LZMAError, EOFError, ValueError) as e:
            log("switched-nodes: skipping the %s archive: %s" % (day, type(e).__name__))
            seen[day] = (sig, 0)
            continue
        except OSError as e:                # maybe temporary: an empty signature retries it
            log("switched-nodes: cannot read the %s archive: %s" % (day, type(e).__name__))
            seen[day] = ("", 0)
            continue
        apply_checks(nodes, fresh, day)
        as_of = newest
        seen[day] = (sig, 1)

    result = summarise(seen, as_of, nodes)
    if result is None:
        raise SystemExit("switched-nodes: no readable archive, keeping the previous result")
    validate(result)
    save_state(state_path, seen, as_of, nodes)
    write_atomic(os.path.join(state_dir, "switched-nodes.json"),
                 [json.dumps(result, separators=(",", ":")) + "\n"], 0o644)
    return result


# ---- counting --------------------------------------------------------------------------------

def summarise(seen, as_of, nodes):
    days = sorted(d for d, (_, ok) in seen.items() if ok)
    if not days:
        return None
    first, last = days[0], days[-1]
    span = [day_name(t) for t in range(day_ts(first), day_ts(last) + DAY, DAY)]
    NAMES = ("to_sha256", "to_blake2b")     # indexed by the state a node ended on
    counted = [{"count": 0, "answering_1d": 0, "networks": dict.fromkeys(NETS, 0)} for _ in NAMES]
    on_day = [dict.fromkeys(span, 0) for _ in NAMES]
    unconfirmed, first_on, back_and_forth = [0, 0], [0, 0], 0
    for addr, (ls, began, now, run, since, changes) in nodes.items():
        first_on[began] += 1
        if not changes:
            continue
        flapping = changes >= FLAP_CHANGES
        if began != now and run >= (FLAP_CONFIRM_CHECKS if flapping else CONFIRM_CHECKS):
            c = counted[now]
            c["count"] += 1
            c["answering_1d"] += ls >= as_of - DAY
            c["networks"][network(addr)] += 1
            on_day[now][since] += 1
        elif began != now and not flapping:
            unconfirmed[now] += 1
        else:
            back_and_forth += 1
    series, total = [], [0, 0]
    for d in span:
        total = [total[s] + on_day[s][d] for s in (0, 1)]
        series.append({"day": d, "to_blake2b": total[1], "to_sha256": total[0]})
    return {
        "as_of": as_of, "first_day": first, "last_day": last,
        "days_read": len(days), "days_missing": len(span) - len(days),
        "confirm_checks": CONFIRM_CHECKS,
        "to_blake2b": counted[1], "to_sha256": counted[0],
        "net_to_blake2b": counted[1]["count"] - counted[0]["count"],
        "unconfirmed": {"to_blake2b": unconfirmed[1], "to_sha256": unconfirmed[0]},
        "back_and_forth": back_and_forth,
        "first_seen_on": {"blake2b": first_on[1], "sha256": first_on[0]},
        "series": series,
    }


def validate(r):
    """Raise ValueError unless r has exactly the published shape: whole numbers and dates only.

    This is the last gate before a public repository, so it is an allow-list. An unexpected key
    or any string that is not a date is refused, and messages never quote the value.
    """
    def need(ok, what):
        if not ok:
            raise ValueError("bad %s" % what)

    def counts(obj, keys, what):
        need(isinstance(obj, dict) and set(obj) == set(keys), what)
        need(all(type(v) is int and v >= 0 for v in obj.values()), what)

    plain = ("as_of", "days_read", "days_missing", "confirm_checks", "back_and_forth")
    need(isinstance(r, dict) and set(r) == set(plain) | {
        "first_day", "last_day", "to_blake2b", "to_sha256", "net_to_blake2b", "unconfirmed",
        "first_seen_on", "series"}, "keys")
    counts({k: r[k] for k in plain}, plain, "totals")
    need(type(r["net_to_blake2b"]) is int, "net")
    counts(r["unconfirmed"], ("to_blake2b", "to_sha256"), "unconfirmed")
    counts(r["first_seen_on"], ("blake2b", "sha256"), "first_seen_on")
    for k in ("first_day", "last_day"):
        need(isinstance(r[k], str) and _DAY_RE.fullmatch(r[k]), k)
    need(isinstance(r["series"], list) and r["series"], "series")
    prev = {"day": "", "to_blake2b": 0, "to_sha256": 0}
    for p in r["series"]:
        need(isinstance(p, dict) and isinstance(p.get("day"), str)
             and _DAY_RE.fullmatch(p["day"]) and p["day"] > prev["day"], "series day")
        counts({k: v for k, v in p.items() if k != "day"}, ("to_blake2b", "to_sha256"), "series")
        need(p["to_blake2b"] >= prev["to_blake2b"] and p["to_sha256"] >= prev["to_sha256"],
             "series order")
        prev = p
    need(r["series"][0]["day"] == r["first_day"] and prev["day"] == r["last_day"], "series span")
    need(len(r["series"]) == r["days_read"] + r["days_missing"], "series length")
    for k in ("to_blake2b", "to_sha256"):
        d = r[k]
        need(isinstance(d, dict) and set(d) == {"count", "answering_1d", "networks"}, k)
        counts({x: d[x] for x in ("count", "answering_1d")}, ("count", "answering_1d"), k)
        counts(d["networks"], NETS, k + " networks")
        need(sum(d["networks"].values()) == d["count"] == prev[k], k + " sum")
        need(d["answering_1d"] <= d["count"], k + " answering")
    need(r["net_to_blake2b"] == r["to_blake2b"]["count"] - r["to_sha256"]["count"], "net")


# ---- self-test -------------------------------------------------------------------------------

def _run_self_test():
    import contextlib
    import io
    import shutil
    import tempfile
    failed = 0

    def check(label, got, want):
        nonlocal failed
        ok = got == want
        failed += not ok
        print("%s  %-58s got %r want %r" % ("ok  " if ok else "FAIL", label, got, want))

    D0 = day_ts("2026-10-29")
    ONION, I2P = "a" * 55 + "d.onion:8333", "b" * 52 + ".b32.i2p:0"
    V4, V6 = "203.0.113.7:8333", "[2001:db8::7]:8333"
    UA = "/Satoshi:29.5.0/Knots:20260508/"

    # Each node is a string, one character per day: B / S = answered on that chain since the
    # last dump, "." = silent (the dump repeats the old record), "-" = not in the dump.
    def dump_text(nodes, i):
        out = ["# address good lastSuccess %(2h) %(8h) %(1d) %(7d) %(30d) blocks svcs version\n"]
        for addr, hist in nodes.items():
            k = next((j for j in range(i, -1, -1) if j < len(hist) and hist[j] in "BS"), None)
            if hist[min(i, len(hist) - 1)] == "-":
                continue
            ls = 0 if k is None else D0 + k * DAY + 600
            svc = "10000409" if k is not None and hist[k] == "B" else "00000409"
            out.append('%s 1 %d 100.00%% 100.00%% 100.00%% 100.00%% 90.00%% 980000 %s 70016 "%s"\n'
                       % (addr, ls, svc, UA))
        return "".join(out)

    def write_day(root, nodes, i, raw=None):
        day = day_name(D0 + i * DAY)
        os.makedirs(os.path.join(root, day[:4]), exist_ok=True)
        path = os.path.join(root, day[:4], day + ".dump.xz")
        with open(path, "wb") as fh:
            fh.write(lzma.compress(dump_text(nodes, i).encode()) if raw is None else raw)
        os.utime(path, (D0 + i * DAY, D0 + i * DAY))
        return path

    log_text = io.StringIO()

    def run(root, state):
        os.makedirs(state, exist_ok=True)
        with contextlib.redirect_stderr(log_text):
            return update(root, state)

    tmp = tempfile.mkdtemp()
    fresh_dir = (os.path.join(tmp, "s%d" % i) for i in range(1000))

    def result(nodes, days, skip=()):
        root = next(fresh_dir)
        for i in range(days):
            if i not in skip:
                write_day(root, nodes, i)
        return run(root, next(fresh_dir))

    def verdict(hist, addr=ONION):
        r = result({addr: hist, V6: "S" * len(hist)}, len(hist))      # V6: a steady neighbour
        got = [k for k in ("to_blake2b", "to_sha256") if r[k]["count"]]
        got += ["unconfirmed " + k for k, n in r["unconfirmed"].items() if n]
        got += ["back and forth"] if r["back_and_forth"] else []
        return got[0] if len(got) == 1 else got or "nothing"

    try:
        # --- the definition ---
        check("SHA256 then three BLAKE2b checks", verdict("SSBBB"), "to_blake2b")
        check("the other direction, same rule", verdict("BBSSS"), "to_sha256")
        check("two checks are not enough", verdict("SSBB"), "unconfirmed to_blake2b")
        check("nor in the other direction", verdict("BBSS"), "unconfirmed to_sha256")
        check("never changed", verdict("SSSSS"), "nothing")
        check("never answered", verdict("....."), "nothing")
        check("a stale record is not a check", verdict("SB......"), "unconfirmed to_blake2b")
        check("silent days between checks are fine", verdict("S.B..B.B"), "to_blake2b")
        check("away from the dump, then back", verdict("S--BBB"), "to_blake2b")
        check("switched, then switched back", verdict("SSBBBSSS"), "back and forth")
        check("switched, then one check back", verdict("SSBBBS"), "back and forth")
        check("one odd check changes nothing", verdict("BBBSBBB"), "back and forth")
        check("flapping is not a switch", verdict("SBSBSBBB"), "back and forth")
        check("flapping, then settled for 14 checks", verdict("SBSB" + "B" * 13), "to_blake2b")
        check("flapping, then settled for only 13", verdict("SBSB" + "B" * 12), "back and forth")
        check("a future handshake is ignored", read_dump(write_day(
            next(fresh_dir), {ONION: "-" * 9 + "B"}, 9), "2026-10-29", {}), ([], 0))

        # --- totals, networks, answering, series ---
        MIX = {ONION: "SSBBBBB", I2P: "BBSSS..", V4: "SBBB...", V6: "SSSSSSS",
               "203.0.113.8:8333": "SSSSSBB", "203.0.113.9:8333": "SBSBSBS"}
        r = result(MIX, 7)
        check("counts", (r["to_blake2b"]["count"], r["to_sha256"]["count"], r["net_to_blake2b"]),
              (2, 1, 1))
        check("networks to BLAKE2b", r["to_blake2b"]["networks"],
              {"tor": 1, "i2p": 0, "ipv4": 1, "ipv6": 0})
        check("networks to SHA256", r["to_sha256"]["networks"],
              {"tor": 0, "i2p": 1, "ipv4": 0, "ipv6": 0})
        check("still answering", (r["to_blake2b"]["answering_1d"],
                                  r["to_sha256"]["answering_1d"]), (1, 0))
        check("unconfirmed and back and forth", (r["unconfirmed"], r["back_and_forth"]),
              ({"to_blake2b": 1, "to_sha256": 0}, 1))
        check("first seen on", r["first_seen_on"], {"blake2b": 1, "sha256": 5})
        check("series, dated to the first check on the new chain",
              [(p["to_blake2b"], p["to_sha256"]) for p in r["series"]],
              [(0, 0), (1, 0), (2, 1), (2, 1), (2, 1), (2, 1), (2, 1)])
        check("ipv6 is told from ipv4", (network(V6), network(V4)), ("ipv6", "ipv4"))

        # --- missing day ---
        m = result(MIX, 7, skip=(3,))
        check("a missing day is counted", (m["days_read"], m["days_missing"], len(m["series"])),
              (6, 1, 7))
        # The next dump still carries the handshake of the missing day, so the check survives.
        check("a check from the missing day is not lost", m["to_blake2b"]["count"], 2)

        # --- incremental against rebuild ---
        root, state = next(fresh_dir), next(fresh_dir)
        for i in range(7):
            write_day(root, MIX, i)
            inc = run(root, state)
        check("incremental equals all at once", inc, r)
        check("a run with nothing new changes nothing", run(root, state), r)
        sp = os.path.join(state, "state.tsv")
        os.remove(sp)
        check("state deleted: same result", run(root, state), r)
        whole = open(sp).read()
        for label, text in (("truncated", whole[:len(whole) // 2]), ("empty", ""),
                            ("not ours", '{"format":"x"}\n'), ("garbage", "\x00[]\n")):
            with open(sp, "w") as fh:
                fh.write(text)
            check("state %s: same result" % label, run(root, state), r)
        check("the state is rewritten identically", open(sp).read(), whole)

        # --- corrupt archives ---
        good = open(write_day(next(fresh_dir), MIX, 3), "rb").read()
        for label, raw in (("truncated", good[:len(good) // 2]), ("garbage", b"not xz"),
                           ("empty", b""), ("header only", lzma.compress(b"# address\n"))):
            root, state = next(fresh_dir), next(fresh_dir)
            for i in range(7):
                write_day(root, MIX, i, raw if i == 3 else None)
                inc = run(root, state)
            check("%s archive: same as a missing day" % label, inc, m)
            os.remove(os.path.join(state, "state.tsv"))
            check("%s archive: rebuild agrees" % label, run(root, state), m)
            write_day(root, MIX, 3)
            os.utime(os.path.join(root, "2026", "2026-11-01.dump.xz"), (D0, D0))
            check("%s archive, repaired later" % label, run(root, state), r)
        # A day archived late is picked up in the right order.
        root, state = next(fresh_dir), next(fresh_dir)
        for i in (0, 1, 2, 4, 5, 6):
            write_day(root, MIX, i)
        check("late day, before", run(root, state), m)
        write_day(root, MIX, 3)
        check("late day, after", run(root, state), r)
        # Old archives removed from the disk: the state carries on.
        os.remove(os.path.join(root, "2026", "2026-10-29.dump.xz"))
        check("an old archive was deleted", run(root, state), r)
        write_day(root, MIX, 3, good + b"x")
        check("and a change then does not shorten the record", run(root, state), r)
        # Nothing readable at all: fail, and leave the last good result alone.
        out = os.path.join(state, "switched-nodes.json")
        before = open(out).read()
        os.remove(os.path.join(state, "state.tsv"))
        try:
            run(next(fresh_dir), state)
            stopped = False
        except SystemExit:
            stopped = True
        check("no archives: refuses, keeps the last result", (stopped, open(out).read() == before),
              (True, True))

        # --- nothing private gets out ---
        secrets = [a.split(":")[0].strip("[]") for a in MIX] + ["2001:db8", "Satoshi", "Knots"]
        public = before + log_text.getvalue()
        check("no address or user agent in the output or the log",
              [s for s in secrets if s in public], [])
        check("the log did say something", "skipping the 2026-11-01 archive" in public, True)
        if os.name == "posix":
            check("the state file is private", os.stat(sp).st_mode & 0o777, 0o600)

        def refused(change):
            bad = json.loads(json.dumps(r))
            change(bad)
            try:
                validate(bad)
            except ValueError as e:
                return not any(s in str(e) for s in secrets)
            return False
        check("a good result validates", validate(r), None)
        check("an extra key is refused", refused(lambda b: b.update({V4: 1})), True)
        check("a nested extra key is refused",
              refused(lambda b: b["to_blake2b"]["networks"].update({V4: 0})), True)
        check("a string for a number is refused", refused(lambda b: b.update(as_of=ONION)), True)
        check("a string for a day is refused", refused(lambda b: b.update(first_day=V4)), True)
        check("an extra series key is refused",
              refused(lambda b: b["series"][0].update(who=V4)), True)
        check("a sum that does not add up is refused",
              refused(lambda b: b["to_blake2b"].update(count=9)), True)
        check("a missing key is refused", refused(lambda b: b.pop("unconfirmed")), True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%s" % ("ALL PASS" if not failed else "%d FAILED" % failed))
    return 1 if failed else 0


def main(argv):
    if argv == ["--self-test"]:
        return _run_self_test()
    if len(argv) == 2 and argv[0] == "--check":
        with open(argv[1], encoding="ascii") as fh:
            r = json.load(fh)
        validate(r)
        print(json.dumps(r, separators=(",", ":")))
        return 0
    if len(argv) != 2 or argv[0].startswith("-"):
        log("usage: gen_switched_nodes.py ARCHIVE_DIR STATE_DIR | --check FILE | --self-test")
        return 2
    r = update(argv[0], argv[1])
    log("switched-nodes: %s to %s, %d to BLAKE2b, %d to SHA256, %d of %d days missing"
        % (r["first_day"], r["last_day"], r["to_blake2b"]["count"], r["to_sha256"]["count"],
           r["days_missing"], len(r["series"])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
