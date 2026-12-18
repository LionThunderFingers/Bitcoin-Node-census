#!/usr/bin/env python3
"""Build the growing release-adoption table from census.jsonl.

One row per canonical release ever seen:
  {ua, first_ts, last_ts, peak_pct, peak_count, peak_ts, now_pct, now_count,
   nodes_peak, nodes_peak_ts, nodes_peak_pct, nodes_peak_basis,
   nodes_now, nodes_now_pct, nodes_now_basis, knots_release,
   days_to_25, days_to_50, days_to_75, days_to_basis}

A user agent in the official Knots release SHAPE that matches no real tag in either Knots
repository (github.com/bitcoinknots/bitcoin or github.com/knots-dev/bitcoin, where the
29.4.3 candidates were cut) gets NO ROW AT ALL: one node advertising
/Satoshi:29.5.2/Knots:20260508/, a version Knots has never released, otherwise minted a
release row here, which gen_spam_share.py then turned into a release marker, a version
band and a spam era. Deleting the row by hand did nothing, because this file is rebuilt
from the whole census.jsonl every hour. Renamed forks (/OracleKnots:..., /GrayersDad:...)
are NOT official-shaped and keep their rows exactly as before -- they never claimed to be
a Knots release. `knots_release` (additive) says which is which, so a reader does not have
to re-implement the classifier.

Dropping happens at ROW level, never at count level: the per-sample denominators still
cover every node measured, so no other row's share moves.

peak_* / now_* are the ORIGINAL fields and keep their original meaning, because other sites
read this file: peak = highest share over rated-good (versions) samples with at least
PEAK_FLOOR nodes; now = the latest such sample. Do not change them.

nodes_peak is the highest NODE COUNT a release ever reached, not the highest share: a share peak
moves when the denominator moves, so a release could "peak" at 90% of 70 nodes and never be
shown the day it actually ran on 880. nodes_peak therefore has no floor. nodes_peak_pct is that
sample's share, and it is null when the sample is below PEAK_FLOOR, so a handful of early
nodes still cannot read as 100%.

For nodes_*, each sample is counted on ONE of two bases, in this order:
  "storage"  -- versions_storage (per-version archival/pruned/other) summed per release,
                over every fork node polled inside the crawler's freshness window;
  "versions" -- the older versions map, over the seeder's rated-good set only.
The basis is recorded per row (nodes_peak_basis / nodes_now_basis) because the two populations differ:
the rated-good set excludes pruned nodes, so a release's count STEPS UP on the sample where
the seed first publishes versions_storage. That is a measurement change, not adoption, and
a row whose peak and now come from different bases says so rather than hiding it.

days_to_25 / _50 / _75 (additive) are the upgrade curve: days from first_ts to the first
sample at which the release held that share of the population, one decimal, null when it
never reached it. Only samples at or above PEAK_FLOOR are eligible -- when the crawler knew
six nodes the first release it saw held 100% of them within the hour, and "reached 75% in
0.0 days" would then be the headline figure. days_to_basis names the population the
crossings were measured over ("storage", "versions", or "mixed" when a release's own curve
spans the sample where the seed started publishing versions_storage), null when none was
reached.

Run: `python3 gen_releases.py CENSUS_JSONL` writes the JSON array to stdout.
Test: `python3 gen_releases.py --self-test`.
"""
import json
import sys

try:
    from policy_model import (PRERELEASE_PREFIX, canonicalize, is_verified_knots,
                              knots_first_seen, load_known_tags, merge_versions_storage,
                              set_aside_prerelease, storage_total, ua_tuple)
except ImportError:  # running from another directory
    sys.path.insert(0, __file__.rsplit("/", 1)[0] if "/" in __file__ else ".")
    from policy_model import (PRERELEASE_PREFIX, canonicalize, is_verified_knots,
                              knots_first_seen, load_known_tags, merge_versions_storage,
                              set_aside_prerelease, storage_total, ua_tuple)

PEAK_FLOOR = 50

# Upgrade speed: the shares a release has to reach for days_to_25 / _50 / _75.
UPGRADE_THRESHOLDS = (25, 50, 75)


def _as_int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _storage_counts(rec):
    """(denom, {canonical_ua: count}) from versions_storage, or None if this sample does not
    carry a usable one. The per-release count is archival + pruned + other.

    When the sample also publishes the storage_* aggregates, the two must agree: that sum
    invariant is what makes the page's totals row equal its headline figure, so a sample
    that breaks it is dropped rather than published as a release count nobody can reconcile.
    """
    raw = rec.get("versions_storage")
    if not isinstance(raw, dict) or not raw:
        return None
    merged = merge_versions_storage(raw)
    counts = {ua: storage_total(b) for ua, b in merged.items()}
    counts = {ua: n for ua, n in counts.items() if n > 0}
    denom = sum(counts.values())
    if not counts or denom <= 0:
        return None
    for field, key in (("storage_archival", "archival"), ("storage_pruned", "pruned"),
                       ("storage_other", "other")):
        if field in rec and sum(b[key] for b in merged.values()) != _as_int(rec.get(field)):
            return None
    # After the denominator is fixed: nodes that wore a version before its release leave that
    # release's row but stay in the population (see counted() in build_releases).
    return denom, set_aside_prerelease(counts, rec.get("versions_storage_prerelease"))


def _version_counts(rec):
    """(denom, {canonical_ua: count}) from the older versions map, or None. A sample is
    rejected unless the counts sum exactly to b2b_reachable (the seed-census invariant), so
    a torn line never fabricates a release or a spike."""
    versions = rec.get("versions")
    reach = _as_int(rec.get("b2b_reachable"))
    if reach <= 0 or not isinstance(versions, dict) or not versions:
        return None
    merged, total = {}, 0
    for ua, count in versions.items():
        n = _as_int(count)
        if n <= 0:
            continue
        key = canonicalize(str(ua))
        merged[key] = merged.get(key, 0) + n
        total += n
    if total != reach or not merged:
        return None
    return reach, set_aside_prerelease(merged, rec.get("versions_prerelease"))


def _parse_samples(lines):
    """Each VALID sample -> (ts, basis, denom, {canonical_ua: positive_count}).

    A sample that carries versions_storage is read on that basis ONLY: if its storage split
    does not validate the sample is skipped rather than quietly re-read on the narrower
    versions basis, which would put a step in every series for one bad line."""
    samples = []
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
        ts = _as_int(rec.get("ts"))
        if ts <= 0:
            continue
        if isinstance(rec.get("versions_storage"), dict) and rec["versions_storage"]:
            got, basis = _storage_counts(rec), "storage"
        else:
            got, basis = _version_counts(rec), "versions"
        if not got:
            continue
        denom, counts = got
        samples.append((ts, basis, denom, counts))
    samples.sort(key=lambda s: s[0])
    return samples


def _legacy_parse(lines):
    """(ts, reach, counts) over the versions map only -- the original basis of releases.json."""
    samples = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or _as_int(rec.get("ts")) <= 0:
            continue
        got = _version_counts(rec)
        if got:
            samples.append((_as_int(rec["ts"]), got[0], got[1]))
    samples.sort(key=lambda s: s[0])
    return samples


def build_releases(lines, tags=None):
    """peak_* / now_* keep their original meaning for external readers of releases.json
    (xbtstats): highest SHARE over rated-good samples at or above PEAK_FLOOR, and the
    rated-good share now. The page's node-count view is published alongside as nodes_*."""
    if tags is None:
        tags = load_known_tags()
    lines = list(lines)
    samples = _parse_samples(lines)
    legacy = _legacy_parse(lines)
    if not samples and not legacy:
        return []

    acc = {}  # ua -> aggregate

    # Time-aware verification: an official-SHAPED user agent only contributes the samples
    # taken at or after its tag's first_seen (policy_model.KnownTags). A fork that wore
    # /Satoshi:29.5.2/Knots:20260508/ for weeks before a real v29.5.2.knots20260508 was tagged
    # therefore cannot start the 29.5.2 row, set its peak or seed its upgrade curve before
    # the tag existed. Anything not in the official shape is unaffected. The skipped samples
    # still sit in every denominator, exactly like an unverified row (dropped per ROW).
    since = {}

    def counted(ua, ts):
        if ua.startswith(PRERELEASE_PREFIX):
            return False        # wore this version before it was released: never the release
        if ua not in since:
            since[ua] = (0 if ua_tuple(ua) is None
                         else knots_first_seen(ua, tags))
        s = since[ua]
        return s is not None and ts >= s

    def row(ua, ts):
        return acc.setdefault(ua, {
            "ua": ua, "first_ts": ts, "last_ts": ts,
            "peak_pct": None, "peak_count": None, "peak_ts": None,
            "now_pct": 0.0, "now_count": 0,
            "nodes_peak": None, "nodes_peak_ts": None, "nodes_peak_pct": None,
            "nodes_peak_basis": None, "nodes_now": 0, "nodes_now_pct": 0.0,
            "nodes_now_basis": None,
            # Upgrade speed (additive): days from first_ts to the first sample at which this
            # release held 25 / 50 / 75 percent of the population, null when it never did.
            # _thr_ts / _thr_basis are working state and are dropped before the row is
            # emitted.
            "days_to_25": None, "days_to_50": None, "days_to_75": None,
            "days_to_basis": None,
            "_thr_ts": {}, "_thr_basis": {},
            # Additive. True only for a user agent whose leading /Satoshi:X.Y.Z/Knots:DATE/
            # segment matches a real Knots tag; false for every fork and wrapper. Rows for
            # which it would be false AND the shape is official are not emitted at all.
            "knots_release": is_verified_knots(ua, tags),
        })

    # Original fields, unchanged semantics.
    if legacy:
        l_ts, l_reach, l_counts = next((s for s in reversed(legacy) if s[1] >= PEAK_FLOOR),
                                       legacy[-1])
        for ts, reach, counts in legacy:
            for ua, count in counts.items():
                if not counted(ua, ts):
                    continue
                a = row(ua, ts)
                a["first_ts"] = min(a["first_ts"], ts)
                a["last_ts"] = max(a["last_ts"], ts)
                if reach >= PEAK_FLOOR:
                    pct = count / reach * 100.0
                    if a["peak_pct"] is None or pct > a["peak_pct"]:
                        a["peak_pct"], a["peak_count"], a["peak_ts"] = pct, count, ts

    # Node-count view. "Now" comes from the latest sample whose population clears the floor,
    # so a tiny or torn final sample cannot drive every release's current share.
    if samples:
        now_ts, now_basis, now_denom, now_counts = next(
            (s for s in reversed(samples) if s[2] >= PEAK_FLOOR), samples[-1])
        for ts, basis, denom, counts in samples:
            for ua, count in counts.items():
                if not counted(ua, ts):
                    continue
                a = row(ua, ts)
                a["first_ts"] = min(a["first_ts"], ts)
                a["last_ts"] = max(a["last_ts"], ts)
                # Strictly greater, so a count reached twice is dated to the FIRST time it
                # was reached. No floor on the count; the share stays null below the floor.
                if a["nodes_peak"] is None or count > a["nodes_peak"]:
                    a["nodes_peak"], a["nodes_peak_ts"], a["nodes_peak_basis"] = count, ts, basis
                    a["nodes_peak_pct"] = count / denom * 100.0 if denom >= PEAK_FLOOR else None
                # Earliest sample at which this release held each threshold share. Only
                # samples at or above PEAK_FLOOR count: when the crawler knew 6 nodes, the
                # first release it saw held 100% of them within the hour, and calling that
                # "reached 75% in 0.0 days" would be the headline of the panel.
                if denom >= PEAK_FLOOR:
                    share = count / denom * 100.0
                    for thr in UPGRADE_THRESHOLDS:
                        if share >= thr and thr not in a["_thr_ts"]:
                            a["_thr_ts"][thr] = ts
                            a["_thr_basis"][thr] = basis

    for ua, a in acc.items():
        if legacy:
            # The "now" sample is gated like every other: a sample from before the tag's
            # first_seen counts zero for it (only reachable when that sample is older than a
            # later, sub-floor one that does count).
            c = l_counts.get(ua, 0) if counted(ua, l_ts) else 0
            a["now_count"] = c
            a["now_pct"] = c / l_reach * 100.0 if l_reach > 0 else 0.0
        if samples:
            c = now_counts.get(ua, 0) if counted(ua, now_ts) else 0
            a["nodes_now"], a["nodes_now_basis"] = c, now_basis
            a["nodes_now_pct"] = c / now_denom * 100.0 if now_denom > 0 else 0.0
        # Days from first sighting to each threshold, one decimal. Measured from first_ts,
        # which is the min over every valid sample, so a crossing can never predate it and
        # the figure can never be negative; the max() is belt and braces.
        #
        # days_to_basis says which population the crossings were measured over, so a release
        # whose curve spans the sample where the seed began publishing versions_storage reads
        # as "mixed" rather than quietly comparing a rated-good share with a polled one.
        bases = set()
        for thr in UPGRADE_THRESHOLDS:
            ts = a["_thr_ts"].get(thr)
            if ts is None:
                continue
            a["days_to_%d" % thr] = round(max(0, ts - a["first_ts"]) / 86400.0, 1)
            bases.add(a["_thr_basis"][thr])
        if bases:
            a["days_to_basis"] = bases.pop() if len(bases) == 1 else "mixed"
        del a["_thr_ts"], a["_thr_basis"]

    # An official-SHAPED user agent that matches no release tag is a fork wearing a release
    # number, not a release: no row. Anything not in that shape is left exactly as it was.
    rows = [a for a in acc.values()
            if a["knots_release"] or ua_tuple(a["ua"]) is None]
    rows.sort(key=lambda r: (r["now_pct"], r["peak_pct"] or 0.0), reverse=True)
    return rows


def _run_self_test():
    from policy_model import tags_from_names
    A = "/Satoshi:29.4.2/Knots:20260508/"
    B = "/Satoshi:29.5.0/Knots:20270101/"
    C = "/Satoshi:29.4.1/Knots:20260508/"
    FAKE = "/Satoshi:29.9.9/Knots:20270101/"       # official shape, no such release
    FORK = "/OracleKnots:29.9.9/OracleKnots:20270101/"   # not official-shaped: keeps its row
    # Passed explicitly so these checks do not depend on the host's cached tag list.
    TAGS = tags_from_names(["v29.4.1.knots20260508", "v29.4.2.knots20260508",
                            "v29.5.knots20270101"])
    rel = lambda ls: build_releases(ls, TAGS)
    FIX = [
        '{"ts":1000,"b2b_reachable":5,"versions":{"%s":5}}' % C,          # C: sub-floor only
        'garbage not json',                                               # skipped
        '{"ts":1500,"b2b_reachable":500}',                                # torn: no versions
        '{"ts":2000,"b2b_reachable":100,"versions":{"%s":90,"%s":10}}' % (A, B),
        '{"ts":3000,"b2b_reachable":120,"versions":{"/Satoshi:29.4.2(mempool)/Knots:20260508/":12,"%s":108}}' % B,
        '{"ts":4000,"b2b_reachable":5,"versions":{"%s":5}}' % A,          # sub-floor LATEST
    ]
    rows = {r["ua"]: r for r in rel(FIX)}
    failed = 0

    def check(label, got, want):
        nonlocal failed
        ok = got == want
        failed += not ok
        print("%s  %-34s got %r want %r" % ("ok  " if ok else "FAIL", label, got, want))

    # --- original fields: exact pre-nodes_* semantics (external readers) ----------
    check("A.peak_pct (S2 90/100)", rows[A]["peak_pct"], 90.0)
    check("A.peak_count", rows[A]["peak_count"], 90)
    # now ignores the sub-floor S4 (reach 5) and uses S3: canonical variant merged
    check("A.now_count (floor skips S4)", rows[A]["now_count"], 12)
    check("A.first_ts", rows[A]["first_ts"], 2000)
    check("A.last_ts", rows[A]["last_ts"], 4000)
    check("B.now_count", rows[B]["now_count"], 108)
    check("B.now_pct", round(rows[B]["now_pct"], 1), 90.0)
    check("B.peak_pct", rows[B]["peak_pct"], 90.0)
    # C seen only in a sub-floor sample -> legacy peak is null across the board, now is zero
    check("C.peak_pct null", rows[C]["peak_pct"], None)
    check("C.peak_count null", rows[C]["peak_count"], None)
    check("C.now_count", rows[C]["now_count"], 0)
    check("release count (A,B,C)", len(rows), 3)
    check("every row flagged a real release", {r["knots_release"] for r in rows.values()}, {True})

    # --- an official-SHAPED user agent for a version that was never released -------
    # THE regression this guard exists for. One node, one sample: it used to mint a full
    # release row (and through it a release marker, a version band and a spam era). It must
    # get no row -- while leaving every other row's counts and shares exactly as they were,
    # because it is dropped per ROW, not out of the denominators.
    FAKED = FIX + ['{"ts":5000,"b2b_reachable":101,"versions":{"%s":100,"%s":1}}' % (A, FAKE)]
    frows = {r["ua"]: r for r in rel(FAKED)}
    check("fake release gets no row", FAKE in frows, False)
    check("but its sample still counts for the others", frows[A]["now_count"], 100)
    check("and the denominator is not shrunk to fit",
          round(frows[A]["now_pct"], 4), round(100 / 101 * 100, 4))
    # A renamed fork is NOT official-shaped, so it keeps its row exactly as before: it never
    # claimed to be a Knots release, and dropping it would lose real history.
    FORKED = FIX + ['{"ts":5000,"b2b_reachable":101,"versions":{"%s":100,"%s":1}}' % (A, FORK)]
    krows = {r["ua"]: r for r in rel(FORKED)}
    check("renamed fork keeps its row", FORK in krows, True)
    check("fork row is flagged not-a-release", krows[FORK]["knots_release"], False)
    check("fork row still carries its counts", krows[FORK]["now_count"], 1)
    # An rc that was never tagged is as unverified as a made-up version number.
    UNTAGGED_RC = "/Satoshi:29.4.2/Knots:20260508rc9/"
    rcrows = {r["ua"] for r in rel(
        FIX + ['{"ts":5000,"b2b_reachable":101,"versions":{"%s":100,"%s":1}}'
               % (A, UNTAGGED_RC)])}
    check("untagged rc gets no row", UNTAGGED_RC in rcrows, False)
    # A Plumb wrapper around a REAL release keeps its row (its base verifies); around a fake
    # one it does not.
    PL_OK, PL_BAD = A + "Plumb:18/", FAKE + "Plumb:18/"
    plrows = {r["ua"] for r in rel(
        FIX + ['{"ts":5000,"b2b_reachable":102,"versions":{"%s":100,"%s":1,"%s":1}}'
               % (A, PL_OK, PL_BAD)])}
    check("Plumb on a real release keeps its row", PL_OK in plrows, True)
    check("Plumb on a fake release gets no row", PL_BAD in plrows, False)
    # With no tag list at all nothing official-shaped is a release; forks are untouched.
    none_rows = {r["ua"] for r in build_releases(FORKED, frozenset())}
    check("empty tag set drops every official-shaped row", A in none_rows, False)
    check("empty tag set keeps the fork", FORK in none_rows, True)

    # --- time-aware verification (tag first_seen) ------------------------------------
    # The hole: a fork broadcast /Satoshi:29.5.2/Knots:20260508/ for weeks before a real
    # v29.5.2.knots20260508 existed. Once the tag appears at T, its row may only be built from
    # samples at or after T: no first_ts, peak or upgrade crossing before T. Same for an rc.
    from policy_model import tags_from_first_seen
    F52, R53 = "/Satoshi:29.5.2/Knots:20260508/", "/Satoshi:29.5.3/Knots:20260508rc1/"
    T = 7000
    TT = tags_from_first_seen({"v29.4.2.knots20260508": 0, "v29.5.2.knots20260508": T,
                               "v29.5.3.knots20260508rc1": T})
    HIST = ['{"ts":%d,"b2b_reachable":100,"versions":{"%s":%d,"%s":%d,"%s":%d}}'
            % (ts, A, 100 - f - r, F52, f, R53, r)
            for ts, f, r in ((5000, 80, 5), (6000, 60, 5), (6999, 50, 5),
                             (7000, 10, 2), (8000, 20, 3))]
    trows = {r["ua"]: r for r in build_releases(HIST, TT)}
    check("fork row exists once the tag does", F52 in trows, True)
    check("fork row cannot start before T", trows[F52]["first_ts"], T)
    check("fork peak only from samples >= T",
          (trows[F52]["peak_count"], trows[F52]["peak_ts"]), (20, 8000))
    check("fork nodes_peak only from samples >= T", trows[F52]["nodes_peak"], 20)
    check("fork never 'reached 25%' (the 80% was before T)", trows[F52]["days_to_25"], None)
    check("fork now counts", trows[F52]["now_count"], 20)
    check("rc row cannot start before T", trows[R53]["first_ts"], T)
    check("rc peak only from samples >= T", trows[R53]["peak_count"], 3)
    check("denominators untouched: A's peak share is over all 100 nodes",
          trows[A]["peak_pct"], 88.0)
    # all history before T: no row at all
    pre = {r["ua"] for r in build_releases(HIST[:3], TT)}
    check("all samples before T -> no fork row", F52 in pre, False)
    check("all samples before T -> no rc row", R53 in pre, False)
    # existence-only (old) behaviour for comparison: the plain set backdates the row
    old = {r["ua"]: r for r in build_releases(HIST, tags_from_names(
        ["v29.4.2.knots20260508", "v29.5.2.knots20260508", "v29.5.3.knots20260508rc1"]))}
    check("contrast: without first_seen the row starts at 5000", old[F52]["first_ts"], 5000)

    # --- nodes_*: peak is the node count, not the share ---------------------------
    # Extra sample where the network is 10x larger: A's share is lower (50%) but its count
    # is higher (500). Legacy keeps the 90% share peak; nodes_peak moves to 500.
    big = {r["ua"]: r for r in rel(
        FIX + ['{"ts":2500,"b2b_reachable":1000,"versions":{"%s":500,"%s":500}}' % (A, B)])}
    check("legacy peak stays max share", (big[A]["peak_pct"], big[A]["peak_count"]), (90.0, 90))
    check("nodes_peak is max count", (big[A]["nodes_peak"], big[A]["nodes_peak_ts"]), (500, 2500))
    check("nodes_peak_pct share at that sample", big[A]["nodes_peak_pct"], 50.0)
    check("C nodes_peak (no floor)", rows[C]["nodes_peak"], 5)
    check("C nodes_peak_pct null below floor", rows[C]["nodes_peak_pct"], None)
    check("nodes_peak >= nodes_now (all rows)",
          all(r["nodes_peak"] >= r["nodes_now"] for r in big.values()), True)
    check("one basis throughout", {r["nodes_now_basis"] for r in rows.values()}, {"versions"})

    # --- versions_storage basis -------------------------------------------------
    # Same releases, now with the per-version split published. The storage population
    # includes pruned nodes, so the counts are LARGER than the rated-good versions map
    # would give for the same moment -- the deploy-time step the basis fields exist to show.
    VS = [
        '{"ts":5000,"b2b_reachable":100,"versions":{"%s":60,"%s":40},'
        '"storage_archival":100,"storage_pruned":40,"storage_other":0,'
        '"versions_storage":{"%s":{"archival":60,"pruned":30,"other":0},'
        '"%s":{"archival":40,"pruned":10,"other":0}}}' % (A, B, A, B),
        # canonical variant merges into A; invariant holds (90+50 == 140 archival/pruned)
        '{"ts":6000,"b2b_reachable":100,"versions":{"%s":60,"%s":40},'
        '"storage_archival":100,"storage_pruned":60,"storage_other":0,'
        '"versions_storage":{"/Satoshi:29.4.2(vanity)/Knots:20260508/":{"archival":20,"pruned":20,"other":0},'
        '"%s":{"archival":40,"pruned":20,"other":0},'
        '"%s":{"archival":40,"pruned":20,"other":0}}}' % (A, B, A, B),
        # BROKEN invariant (storage_pruned says 60, the split says 30): dropped from nodes_*,
        # and NOT re-read on the versions basis there
        '{"ts":7000,"b2b_reachable":100,"versions":{"%s":100},'
        '"storage_archival":100,"storage_pruned":60,"storage_other":0,'
        '"versions_storage":{"%s":{"archival":100,"pruned":30,"other":0}}}' % (A, A),
    ]
    srows = {r["ua"]: r for r in rel(VS)}
    check("storage basis recorded", srows[A]["nodes_now_basis"], "storage")
    # S6: A = (20+20) + (40+20) = 100 nodes; denominator 100 + 60 = 160
    check("A nodes_now (merged)", srows[A]["nodes_now"], 100)
    check("A nodes_peak", srows[A]["nodes_peak"], 100)
    check("A nodes_peak_ts (S6)", srows[A]["nodes_peak_ts"], 6000)
    check("A nodes_now_pct", round(srows[A]["nodes_now_pct"], 1), 62.5)
    check("B nodes_now", srows[B]["nodes_now"], 60)
    # legacy fields ignore versions_storage entirely: S7's versions map is valid, so it is
    # the legacy "now" (A 100/100), exactly as before versions_storage existed
    check("legacy now ignores storage", (srows[A]["now_count"], srows[B]["now_count"]), (100, 0))
    check("nodes_peak >= nodes_now (storage)",
          all(r["nodes_peak"] >= r["nodes_now"] for r in srows.values()), True)
    # A series that spans the deploy: a row whose peak and now come from different
    # populations reports both, and the page captions that step rather than presenting it as
    # adoption. A ran on 90 rated-good nodes at ts 2000 and on 90 recently-polled nodes at ts
    # 5000: equal counts, so the peak stays on the FIRST sample that reached it.
    mixed = {r["ua"]: r for r in rel([FIX[3], VS[0]])}
    check("mixed series reports both bases",
          (mixed[A]["nodes_peak_basis"], mixed[A]["nodes_now_basis"]), ("versions", "storage"))
    check("mixed A nodes_peak", mixed[A]["nodes_peak"], 90)
    check("mixed B switches basis",
          (mixed[B]["nodes_peak_basis"], mixed[B]["nodes_peak"]), ("storage", 50))

    # --- upgrade speed: days_to_25 / _50 / _75 ------------------------------------
    # Day-scale timestamps, because the figure is in days and the fixtures above span
    # seconds. C is the incumbent at 100%; A appears a day in and climbs past each
    # threshold on a known day, so every number below is checkable by hand.
    T0 = 1700000000
    D = 86400
    UP = [
        '{"ts":%d,"b2b_reachable":100,"versions":{"%s":100}}' % (T0, C),
        '{"ts":%d,"b2b_reachable":100,"versions":{"%s":90,"%s":10}}' % (T0 + 1 * D, C, A),
        '{"ts":%d,"b2b_reachable":100,"versions":{"%s":75,"%s":25}}' % (T0 + 2 * D, C, A),
        '{"ts":%d,"b2b_reachable":100,"versions":{"%s":50,"%s":50}}' % (T0 + 5 * D, C, A),
        '{"ts":%d,"b2b_reachable":100,"versions":{"%s":25,"%s":75}}' % (T0 + 10 * D, C, A),
        '{"ts":%d,"b2b_reachable":100,"versions":{"%s":10,"%s":65,"%s":25}}'
        % (T0 + 12 * D, C, A, B),
        # Sub-floor: B is 100% of 10 nodes. It must not be credited with 50% or 75%.
        '{"ts":%d,"b2b_reachable":10,"versions":{"%s":10}}' % (T0 + 13 * D, B),
    ]
    up = {r["ua"]: r for r in rel(UP)}
    check("A first_ts is the day it appeared", up[A]["first_ts"], T0 + 1 * D)
    check("A days_to_25", up[A]["days_to_25"], 1.0)
    check("A days_to_50", up[A]["days_to_50"], 4.0)
    check("A days_to_75", up[A]["days_to_75"], 9.0)
    check("A days_to_basis", up[A]["days_to_basis"], "versions")
    check("the incumbent crossed everything on day 0",
          (up[C]["days_to_25"], up[C]["days_to_50"], up[C]["days_to_75"]), (0.0, 0.0, 0.0))
    # B reached 25% once and never more. Its 100%-of-10-nodes sample is below the floor and
    # must not fill in the other two.
    check("B days_to_25", up[B]["days_to_25"], 0.0)
    check("B never reached 50", up[B]["days_to_50"], None)
    check("B never reached 75", up[B]["days_to_75"], None)
    check("days_to are monotone where they exist",
          all(r["days_to_25"] <= r["days_to_50"] <= r["days_to_75"]
              for r in up.values()
              if r["days_to_75"] is not None), True)
    check("no days_to is negative",
          all(v >= 0 for r in up.values() for v in
              (r["days_to_25"], r["days_to_50"], r["days_to_75"]) if v is not None), True)
    check("the working state is not published",
          any(k.startswith("_thr") for r in up.values() for k in r), False)
    # A release the floor never let through at all: every threshold is null, not 0.
    tiny = {r["ua"]: r for r in rel(['{"ts":1000,"b2b_reachable":5,"versions":{"%s":5}}' % A])}
    check("sub-floor-only release has no upgrade curve",
          (tiny[A]["days_to_25"], tiny[A]["days_to_basis"]), (None, None))

    # "mixed": a release whose own curve spans the sample where versions_storage arrived, so
    # its 25% was measured over the rated-good set and its 50% over the wider polled one.
    MIX = [
        '{"ts":%d,"b2b_reachable":100,"versions":{"%s":70,"%s":30}}' % (T0, C, A),
        '{"ts":%d,"b2b_reachable":100,"versions":{"%s":40,"%s":60},'
        '"storage_archival":100,"storage_pruned":0,"storage_other":0,'
        '"versions_storage":{"%s":{"archival":40,"pruned":0,"other":0},'
        '"%s":{"archival":60,"pruned":0,"other":0}}}' % (T0 + 3 * D, C, A, C, A),
    ]
    mx = {r["ua"]: r for r in rel(MIX)}
    check("mixed-basis release", mx[A]["days_to_basis"], "mixed")
    check("mixed 25 on the first sample", mx[A]["days_to_25"], 0.0)
    check("mixed 50 on the storage sample", mx[A]["days_to_50"], 3.0)
    # The same series with the storage split alone: one basis throughout, named as such.
    st_only = {r["ua"]: r for r in rel([MIX[1]])}
    check("storage-only release", st_only[A]["days_to_basis"], "storage")

    # Nodes that wore the version before it was released (the *_prerelease fields), both bases.
    # 60 nodes wear 29.5.0; 10 of them (20 of 80 polled) had it before its tag.
    def early(ts, n, m, sn, sm):
        return json.dumps({
            "ts": ts, "b2b_reachable": 40 + n, "versions": {A: 40, B: n},
            "versions_prerelease": {B: m} if m else {},
            "versions_storage": {A: {"archival": 40}, B: {"archival": sn}},
            "versions_storage_prerelease": {B: {"archival": sm}} if sm else {},
            "storage_archival": 40 + sn})
    e = {r["ua"]: r for r in rel([early(5000, 10, 10, 20, 20), early(6000, 60, 10, 80, 20)])}
    check("pre-release nodes cannot start the row", e[B]["first_ts"], 6000)
    check("...nor count on the rated-good basis", (e[B]["now_count"], e[B]["peak_count"]), (50, 50))
    check("...nor on the storage basis", (e[B]["nodes_now"], e[B]["nodes_peak"]), (60, 60))
    check("...but stay in both denominators", (e[B]["now_pct"], e[B]["nodes_now_pct"]), (50.0, 50.0))
    check("other rows do not move", (e[A]["now_count"], e[A]["nodes_now"]), (40, 40))
    check("no row of their own", sorted(e), sorted([A, B]))
    check("only pre-release nodes: no row at all",
          B in {r["ua"] for r in rel([early(5000, 10, 10, 20, 20)])}, False)

    print("\n%s" % ("ALL PASS" if not failed else "%d FAILED" % failed))
    return 1 if failed else 0


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(_run_self_test())
    if len(sys.argv) != 2:
        print("usage: gen_releases.py CENSUS_JSONL | --self-test", file=sys.stderr)
        sys.exit(2)
    with open(sys.argv[1], encoding="utf-8") as f:
        print(json.dumps(build_releases(f), separators=(",", ":")))
