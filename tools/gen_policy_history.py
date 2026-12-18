#!/usr/bin/env python3
"""Build the exclusive-bucket policy-adoption time series from census.jsonl.

One point per parsable sample, oldest first:
  {ts, b2b_reachable, buckets: {"pre": int, "<policy id>": int, ...},
   basis, [buckets_recent, total_recent]}
Thinned past 90 days back: full resolution inside that window, then the last point of each
UTC day. The page fetches this file in full on every load, so it cannot grow for ever. See
decimate().
Each reachable post-fork node is counted in exactly one bucket: the newest policy its
software enforces, else "pre". Counts are raw; the page divides by b2b_reachable. Buckets
always carry "pre" plus every policy id, zero-filled, so a reader can tell zero from absent.

`buckets` is and stays the RATED-GOOD view: the versions map, summing to b2b_reachable,
which excludes pruned nodes. Every other panel on the page now counts the wider
recently-polled population, so the same buckets over THAT population are published
alongside, additively, as `buckets_recent` summing to `total_recent` -- present only for
samples that carry a usable versions_storage. `basis` names the newer of the two a reader
can use, "storage" or "versions", exactly as nodes_peak_basis does in releases.json.

`buckets` was not simply switched over because other sites read this file: the rated-good
set excludes pruned nodes, so a release's share steps at the sample where the seed first
published versions_storage, and that step is a change of measurement rather than of
adoption. Publishing both lets the page draw the newer basis and mark the step.

Run: `python3 gen_policy_history.py CENSUS_JSONL POLICIES_JSON` writes the JSON array to
stdout. Test: `python3 gen_policy_history.py --self-test`.
"""
import json
import sys

try:
    from policy_model import (load_known_tags, merge_versions_storage, parse_policies,
                              policy_bucket, set_aside_prerelease, storage_total)
except ImportError:
    sys.path.insert(0, __file__.rsplit("/", 1)[0] if "/" in __file__ else ".")
    from policy_model import (load_known_tags, merge_versions_storage, parse_policies,
                              policy_bucket, set_aside_prerelease, storage_total)


def _as_int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


# How far back the full hourly resolution is kept. Beyond it one point per UTC day is
# enough to draw the curve, and the file is fetched in full on every page load, so it
# cannot be allowed to grow without bound (about 0.9 MB a year at hourly resolution).
DECIMATE_AFTER_DAYS = 90
_DAY = 86400


def decimate(points):
    """Every point from the last DECIMATE_AFTER_DAYS days, plus the last point of each UTC
    day before that. Points must already be sorted oldest first; the order is preserved.

    The cutoff is measured from the NEWEST point in the series, not from the wall clock.
    The whole file is regenerated from census.jsonl on every publish, so a wall-clock
    cutoff would silently re-trim already-published points as the clock moved and make the
    output depend on when it ran; measured from the series itself the same census.jsonl
    always produces the same file.

    A unix timestamp divided by 86400 IS the UTC day number (the epoch is UTC midnight),
    so no timezone handling is needed to group by UTC day.
    """
    points = list(points)
    if not points:
        return points
    cutoff = points[-1]["ts"] - DECIMATE_AFTER_DAYS * _DAY
    old = [p for p in points if p["ts"] < cutoff]
    recent = [p for p in points if p["ts"] >= cutoff]
    # Keep a point only when it is the last of its UTC day among the old points. The last
    # old point is always kept, so the series never gains a gap at the join.
    kept = [p for i, p in enumerate(old)
            if i + 1 == len(old) or old[i + 1]["ts"] // _DAY != p["ts"] // _DAY]
    return kept + recent


def _storage_buckets(rec, ids, policies, tags, ts=None):
    """(buckets, total) over the recently-polled population from versions_storage, or None
    when this sample carries no usable one.

    Validated the same way gen_releases._storage_counts validates it: where the sample also
    publishes the storage_* aggregates or b2b_polled_recently, the per-user-agent split must
    agree with them. A sample whose split does not add up is dropped from the newer basis
    rather than published as a share nobody can reconcile against the headline count -- and
    the point itself survives, on `buckets`, so the series keeps no hole.
    """
    raw = rec.get("versions_storage")
    if not isinstance(raw, dict) or not raw:
        return None
    merged = merge_versions_storage(raw)
    if not merged:
        return None
    for field, key in (("storage_archival", "archival"), ("storage_pruned", "pruned"),
                       ("storage_other", "other")):
        if field in rec and sum(b[key] for b in merged.values()) != _as_int(rec.get(field)):
            return None
    buckets = {k: 0 for k in ids}
    total = 0
    counts = {ua: storage_total(split) for ua, split in merged.items()}
    for ua, n in set_aside_prerelease(counts, rec.get("versions_storage_prerelease")).items():
        if n <= 0:
            continue
        buckets[policy_bucket(str(ua), policies, tags, ts)] += n
        total += n
    if total <= 0:
        return None
    if "b2b_polled_recently" in rec and total != _as_int(rec.get("b2b_polled_recently")):
        return None
    return buckets, total


def build_policy_history(lines, policies, tags=None):
    """`tags` is the set of real Knots release tags every bucket is scored against (see
    policy_model.load_known_tags): an official-SHAPED user agent for a version Knots never
    released falls to "pre" like any other fork, in the whole retroactive series. Each sample
    is scored at its OWN ts, so a tag that first appeared at T (policy_model.KnownTags
    first_seen) cannot lift a fork wearing that version into a tier before T."""
    if tags is None:
        tags = load_known_tags()
    ids = ["pre"] + [p["id"] for p in sorted(policies, key=lambda x: x["activation"])]
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        ts, reach = _as_int(rec.get("ts")), _as_int(rec.get("b2b_reachable"))
        versions = rec.get("versions")
        # Only keep a sample whose version counts sum exactly to b2b_reachable (the seed-census
        # invariant). A torn sample -- missing versions, or counts that do not add up -- is
        # skipped, never reconciled into "pre", so a crawl glitch can't fabricate a tier spike.
        if ts <= 0 or reach <= 0 or not isinstance(versions, dict) or not versions:
            continue
        buckets = {k: 0 for k in ids}
        total = 0
        # Nodes that wore a version before its release come back under a key that buckets as
        # "pre"; the total is unchanged.
        for ua, count in set_aside_prerelease(versions, rec.get("versions_prerelease")).items():
            n = _as_int(count)
            if n <= 0:
                continue
            buckets[policy_bucket(str(ua), policies, tags, ts)] += n
            total += n
        if total != reach:
            continue
        point = {"ts": ts, "b2b_reachable": reach, "buckets": buckets}
        # Additive. The rated-good buckets above are unchanged; this is the same grouping
        # over the recently-polled population, where the sample publishes enough to compute
        # it. `basis` is always present so a reader never has to infer it from a key's
        # absence.
        got = _storage_buckets(rec, ids, policies, tags, ts)
        if got is not None:
            point["buckets_recent"], point["total_recent"] = got
            point["basis"] = "storage"
        else:
            point["basis"] = "versions"
        out.append(point)
    out.sort(key=lambda p: p["ts"])
    return decimate(out)


def _run_self_test():
    from policy_model import tags_from_names
    # Passed explicitly so these checks do not depend on the host's cached tag list.
    # 29.9.9 is deliberately absent: it is the unreleased version the guard exists for.
    TAGS = tags_from_names(["v29.4.1.knots20260508", "v29.4.2.knots20260508",
                            "v29.5.knots20270101"])
    POL = parse_policies(
        '[{"id":"m45","name":"45d","short":"45d","activation":973440,"end":979920,'
        '"enforcing_min_version":"29.4.2"},'
        '{"id":"m180","name":"180d","short":"180d","activation":979920,"end":1005840,'
        '"enforcing_min_version":"29.5.0"}]'
    )
    FIX = [
        '{"ts":1000,"b2b_reachable":1,"versions":{"/Satoshi:29.5.0/Knots:20270101/":1}}',
        '{"ts":2000,"b2b_reachable":2,"versions":{"/Satoshi:29.4.1/Knots:20260508/":1,'
        '"/OracleKnots:29.5.0/OracleKnots:20270101/":1}}',
        'garbage',                              # bad JSON -> skipped
        '{"ts":2500,"b2b_reachable":500}',      # torn: no versions -> skipped (no "pre" spike)
        '{"ts":2600,"b2b_reachable":9,"versions":{"/Satoshi:29.5.0/Knots:20270101/":2}}',  # sum!=reach -> skipped
        '{"ts":3000,"b2b_reachable":5,"versions":{"/Satoshi:29.4.2/Knots:20260508/":3,'
        '"/Satoshi:29.5.0/Knots:20270101/":2}}',
    ]
    pts = build_policy_history(FIX, POL, TAGS)
    failed = 0

    def check(label, got, want):
        nonlocal failed
        ok = got == want
        failed += not ok
        print("%s  %-28s got %r want %r" % ("ok  " if ok else "FAIL", label, got, want))

    check("point count", len(pts), 3)
    check("every bucket sums to reachable",
          all(sum(p["buckets"].values()) == p["b2b_reachable"] for p in pts), True)
    check("S1 top-tier only: m180", pts[0]["buckets"]["m180"], 1)
    check("S1 m45 zero", pts[0]["buckets"]["m45"], 0)
    check("S2 non-knots+old -> pre", pts[1]["buckets"]["pre"], 2)
    check("S3 split m45", pts[2]["buckets"]["m45"], 3)
    check("S3 split m180", pts[2]["buckets"]["m180"], 2)
    check("every policy id zero-filled",
          all(set(p["buckets"]) == {"pre", "m45", "m180"} for p in pts), True)
    # The fixture above spans seconds, so nothing in it is older than the cutoff: the
    # decimation must be invisible there, which is also the live situation today.
    check("short series is untouched", [p["ts"] for p in pts], [1000, 2000, 3000])

    # A node claiming a version Knots never released is counted, but in "pre": it must not
    # appear in a policy tier, and the whole series is rescored every run, so the history
    # corrects itself rather than keeping the old verdict.
    FAKE = ['{"ts":4000,"b2b_reachable":3,"versions":'
            '{"/Satoshi:29.9.9/Knots:20270101/":1,"/Satoshi:29.4.2/Knots:20260508/":1,'
            '"/Satoshi:29.9.9/Knots:20270101/Plumb:18/":1}}']
    fp = build_policy_history(FAKE, POL, TAGS)[0]
    check("unreleased version -> pre", fp["buckets"]["pre"], 2)
    check("unreleased version not in a tier", fp["buckets"]["m180"], 0)
    check("the real release still counts", fp["buckets"]["m45"], 1)
    check("buckets still sum to reachable", sum(fp["buckets"].values()), 3)

    # Time-aware: a real v29.5.2.knots20260508 tagged at T must not lift a fork that wore that
    # version before T into a tier. Both bases (versions and versions_storage) are gated.
    from policy_model import tags_from_first_seen
    T = 5000
    TT = tags_from_first_seen({"v29.4.2.knots20260508": 0, "v29.5.2.knots20260508": T})
    F52 = "/Satoshi:29.5.2/Knots:20260508/"
    TL = ['{"ts":%d,"b2b_reachable":2,"b2b_polled_recently":2,"storage_archival":2,'
          '"storage_pruned":0,"storage_other":0,'
          '"versions":{"%s":1,"/Satoshi:29.4.2/Knots:20260508/":1},'
          '"versions_storage":{"%s":{"archival":1,"pruned":0,"other":0},'
          '"/Satoshi:29.4.2/Knots:20260508/":{"archival":1,"pruned":0,"other":0}}}'
          % (ts, F52, F52) for ts in (T - 1, T)]
    tp = build_policy_history(TL, POL, TT)
    check("before T: fork in pre", tp[0]["buckets"], {"pre": 1, "m45": 1, "m180": 0})
    check("before T: fork in pre (storage basis)", tp[0]["buckets_recent"],
          {"pre": 1, "m45": 1, "m180": 0})
    check("at T: fork in m180", tp[1]["buckets"], {"pre": 0, "m45": 1, "m180": 1})
    check("at T: fork in m180 (storage basis)", tp[1]["buckets_recent"],
          {"pre": 0, "m45": 1, "m180": 1})

    # Every point says which basis it carries, and a sample with no versions_storage says
    # "versions" rather than leaving the reader to infer it from a missing key.
    check("basis on every point", [p["basis"] for p in pts], ["versions"] * 3)
    check("no buckets_recent without versions_storage",
          any("buckets_recent" in p for p in pts), False)

    # --- the recently-polled basis, published alongside -----------------------------
    # Same releases, now with the per-version storage split. The storage population includes
    # pruned nodes, so its total is larger than b2b_reachable and the shares differ: that is
    # the step the basis field exists to let the page mark.
    VS = [
        # 5 rated good (3 m45 + 2 m180); 8 polled recently (4 m45 + 4 m180)
        '{"ts":10000,"b2b_reachable":5,"b2b_polled_recently":8,'
        '"storage_archival":5,"storage_pruned":3,"storage_other":0,'
        '"versions":{"/Satoshi:29.4.2/Knots:20260508/":3,'
        '"/Satoshi:29.5.0/Knots:20270101/":2},'
        '"versions_storage":{"/Satoshi:29.4.2/Knots:20260508/":'
        '{"archival":3,"pruned":1,"other":0},'
        '"/Satoshi:29.5.0/Knots:20270101/":{"archival":2,"pruned":2,"other":0}}}',
        # BROKEN split: storage_pruned says 3, the per-UA split says 1. The point survives on
        # the rated-good buckets; only the newer basis is withheld.
        '{"ts":11000,"b2b_reachable":2,"b2b_polled_recently":3,'
        '"storage_archival":2,"storage_pruned":3,"storage_other":0,'
        '"versions":{"/Satoshi:29.4.2/Knots:20260508/":2},'
        '"versions_storage":{"/Satoshi:29.4.2/Knots:20260508/":'
        '{"archival":2,"pruned":1,"other":0}}}',
        # Split that does not match b2b_polled_recently: same treatment.
        '{"ts":12000,"b2b_reachable":2,"b2b_polled_recently":99,'
        '"versions":{"/Satoshi:29.4.2/Knots:20260508/":2},'
        '"versions_storage":{"/Satoshi:29.4.2/Knots:20260508/":'
        '{"archival":2,"pruned":1,"other":0}}}',
        # An unverified official-shaped build falls to "pre" on the newer basis too.
        '{"ts":13000,"b2b_reachable":1,"b2b_polled_recently":2,'
        '"versions":{"/Satoshi:29.4.2/Knots:20260508/":1},'
        '"versions_storage":{"/Satoshi:29.4.2/Knots:20260508/":'
        '{"archival":1,"pruned":0,"other":0},'
        '"/Satoshi:29.9.9/Knots:20270101/":{"archival":0,"pruned":1,"other":0}}}',
    ]
    sp = build_policy_history(VS, POL, TAGS)
    check("storage fixture point count", len(sp), 4)
    check("basis per point", [p["basis"] for p in sp],
          ["storage", "versions", "versions", "storage"])
    check("rated-good buckets are untouched by the new basis",
          [p["buckets"] for p in sp],
          [{"pre": 0, "m45": 3, "m180": 2}, {"pre": 0, "m45": 2, "m180": 0},
           {"pre": 0, "m45": 2, "m180": 0}, {"pre": 0, "m45": 1, "m180": 0}])
    check("buckets_recent only where the split validates",
          [("buckets_recent" in p) for p in sp], [True, False, False, True])
    check("S1 buckets_recent", sp[0]["buckets_recent"], {"pre": 0, "m45": 4, "m180": 4})
    check("S1 total_recent", sp[0]["total_recent"], 8)
    check("buckets_recent sums to total_recent",
          all(sum(p["buckets_recent"].values()) == p["total_recent"]
              for p in sp if "buckets_recent" in p), True)
    check("total_recent equals the published b2b_polled_recently",
          [p["total_recent"] for p in sp if "total_recent" in p], [8, 2])
    check("total_recent >= b2b_reachable (pruned nodes are extra)",
          all(p["total_recent"] >= p["b2b_reachable"]
              for p in sp if "total_recent" in p), True)
    check("buckets still sums to b2b_reachable everywhere",
          all(sum(p["buckets"].values()) == p["b2b_reachable"] for p in sp), True)
    check("the unreleased version is 'pre' on the new basis too",
          sp[3]["buckets_recent"], {"pre": 1, "m45": 1, "m180": 0})
    check("the two bases really do differ",
          sp[0]["buckets"] != sp[0]["buckets_recent"], True)
    # A sample with no versions_storage at all: no key, basis "versions", nothing else moves.
    nov = build_policy_history([VS[0].replace('"versions_storage"', '"ignored_storage"')],
                               POL, TAGS)[0]
    check("no versions_storage -> versions basis", nov["basis"], "versions")
    check("no versions_storage -> no buckets_recent", "buckets_recent" in nov, False)
    check("no versions_storage -> buckets unchanged", nov["buckets"], sp[0]["buckets"])

    # --- decimation ---------------------------------------------------------------
    # Hourly points over 120 days, ending on an exact UTC midnight boundary + 23h so the
    # last day is complete. Everything inside 90 days of the newest point survives; before
    # that only the last point of each UTC day does.
    NEWEST = 200 * _DAY + 23 * 3600          # a UTC day number with hours in it
    series = [{"ts": NEWEST - k * 3600, "b2b_reachable": 1, "buckets": {"pre": 1}}
              for k in range(120 * 24)]
    series.reverse()                          # oldest first, as build_policy_history emits
    dec = decimate(series)
    cutoff = NEWEST - DECIMATE_AFTER_DAYS * _DAY
    recent = [p for p in series if p["ts"] >= cutoff]
    old = [p for p in series if p["ts"] < cutoff]
    dec_recent = [p for p in dec if p["ts"] >= cutoff]
    dec_old = [p for p in dec if p["ts"] < cutoff]
    # Compared as counts and booleans, not as lists: these series are thousands of points
    # long and printing them would bury every other line of the self-test.
    check("decimate keeps every recent point untouched", dec_recent == recent, True)
    check("decimate thins the old region to one point per UTC day",
          len(dec_old), len({p["ts"] // _DAY for p in old}))
    check("decimate leaves no old UTC day twice",
          len({p["ts"] // _DAY for p in dec_old}), len(dec_old))
    check("decimate keeps the LAST point of each old day",
          all(p["ts"] == max(q["ts"] for q in old if q["ts"] // _DAY == p["ts"] // _DAY)
              for p in dec_old), True)
    check("decimate stays sorted oldest first",
          [p["ts"] for p in dec] == sorted(p["ts"] for p in dec), True)
    check("decimate drops nothing inside the window", len(recent), DECIMATE_AFTER_DAYS * 24 + 1)
    check("decimate keeps the newest point", dec[-1]["ts"], NEWEST)
    check("decimate keeps the oldest day", dec[0]["ts"] // _DAY, series[0]["ts"] // _DAY)
    check("decimate shrinks 120 hourly days", len(dec), len(dec_old) + len(dec_recent))
    check("decimate is a real saving", len(dec) < len(series), True)
    check("decimate is idempotent", decimate(dec) == dec, True)
    check("decimate of nothing", decimate([]), [])
    check("decimate of one point", decimate(series[:1]) == series[:1], True)
    # A series entirely inside the window is returned unchanged, points and objects alike.
    check("decimate of a 10-day series", decimate(recent[-240:]) == recent[-240:], True)

    # Nodes that wore the version before it was released count as "pre" on both bases.
    _B = "/Satoshi:29.5.0/Knots:20270101/"
    pr = build_policy_history([json.dumps({
        "ts": 1000, "b2b_reachable": 5, "versions": {_B: 5}, "versions_prerelease": {_B: 2},
        "versions_storage": {_B: {"archival": 5, "pruned": 4}}, "b2b_polled_recently": 9,
        "versions_storage_prerelease": {_B: {"archival": 2, "pruned": 1}}})], POL, TAGS)[0]
    check("pre-release nodes bucket as pre", pr["buckets"], {"pre": 2, "m45": 0, "m180": 3})
    check("pre-release nodes bucket as pre, polled", pr["buckets_recent"],
          {"pre": 3, "m45": 0, "m180": 6})

    print("\n%s" % ("ALL PASS" if not failed else "%d FAILED" % failed))
    return 1 if failed else 0


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(_run_self_test())
    if len(sys.argv) != 3:
        print("usage: gen_policy_history.py CENSUS_JSONL POLICIES_JSON | --self-test",
              file=sys.stderr)
        sys.exit(2)
    with open(sys.argv[2], encoding="utf-8") as f:
        pol = parse_policies(f.read())
    with open(sys.argv[1], encoding="utf-8") as f:
        print(json.dumps(build_policy_history(f, pol), separators=(",", ":")))
