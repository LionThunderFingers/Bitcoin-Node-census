#!/usr/bin/env python3
"""Join the sanitised cesspool.lol block-grade cache with census.jsonl into spam-share.json.

Everything the page's "spam share and node versions" panel draws is aggregated here, not in the
browser. Two separate measurements on one UTC-day axis, never merged:
  spam:     per complete UTC day, the weight-weighted share of block weight cesspool.lol grades as
            sewage (sum(share*weight)/sum(weight), never a mean of per-block shares), plus the
            plain per-block mean and the block count;
  versions: per UTC day, the last valid census sample's rated-good nodes grouped by software
            version (newest few official versions, Plumb anywhere in the user agent, the rest as
            "other"), as percentages that sum to 100.0, in `s` with the node count in `c`.
            `s2` / `c2` (additive) are the same shares over the RECENTLY-POLLED population --
            archival and pruned together, the population every other panel on the page counts
            -- in the same `groups` order, present only for days whose census sample carries a
            reconcilable versions_storage. `s` and `c` keep their rated-good meaning: other
            sites read this file, and the two populations differ, so the shares step at the
            day the seed began publishing versions_storage. The page draws `s2` where it
            exists and marks that step rather than presenting it as a change in the network.
Eras start on the UTC day a FINAL official Knots release was first seen by the census (from
releases.json; release candidates and builds already running when the census began are
excluded); each era gets its weighted average and per-block mean. "Official" means the
version and knots date match a real tag in one of the two Knots repositories
(github.com/bitcoinknots/bitcoin or github.com/knots-dev/bitcoin, which carries the 29.4.3
candidates), not merely that the user agent is in the release shape: one node claiming an unreleased version used to be
enough to create a release marker, a version band and an era boundary out of nothing.
The partial UTC day of the newest block is never a daily point; `last24h` is its own figure.
Every time reference is the newest block's time, never the wall clock, so the same inputs
always give the same output. The cache is treated as untrusted input and re-validated here.

Spam by kind (additive): when cached blocks carry cesspool's `sewage_by_kind` map ({kind id:
sewage weight}), a day with EVERY block mapped gets `t`: each kind's share of that day's whole
block weight in percent, in the order of the top-level `types` (up to 6 kinds by peak daily share,
`unknown` always kept when present, the rest folded into "other", last). A day with any
unmapped block has no `t` (partial coverage would understate). `last24h.t` works the same way.
Without any maps `types` is [] and no `t` appears. `tv` (additive) sits next to every `t`, under
the same coverage rule and in the same order: each band's summed sewage weight / 4, i.e. the
block space it used in virtual bytes, an integer rounded half up ("other" again takes every
kind not named in `types`).

Real sizes (additive): `rb`, the summed size in bytes of a day's blocks, and `rt`, each band's
spam in bytes, in the order of `types`. These are what a full node stores, so `rt` sums to the
day's spam on disk. Both or neither, and only on a day where every block has cesspool's `size` and
`sewage_size_by_kind`. Never compare them with `b` and `tv`, which are weight / 4.

Fees (additive): `f`, the summed transaction fees of a day's blocks in sats, and `sf`, the part
paid by spam. Both or neither, and only on a day where every block has cesspool's pair.

Pools (additive, top level): `pools`, the last POOL_DAYS complete days per pool (see pools()), and
`half`, how few blocks hold half of all spam bytes (see half_of_spam()).

Also additive: `b`, a day's whole block size in virtual bytes (summed block weight / 4, rounded
half up), `z`, how many of its blocks have a sewage share of exactly 0, and `h`, how many have
one above 0.5 (more than half spam), all only when the day has blocks. Top level, `new_kinds`: [{kind, first, share}], the kinds that turned up in the
last NEW_KIND_DAYS complete days (see new_kinds()). It looks at every kind, because a small new
one is folded into "other" and would be invisible in `t`. Absent without any kind data.

Output (stdout): {source, grader_version, latest_block, last24h, first_partial, small_below,
groups, types, new_kinds, half, pools, days, releases, eras}. A missing or empty cache is not an error (days: []); an
unreadable census.jsonl exits non-zero; a missing or unreadable releases.json just means no
release markers.

Run: `python3 gen_spam_share.py CACHE_DIR CENSUS_JSONL [RELEASES_JSON]` writes JSON to stdout.
Test: `python3 gen_spam_share.py --self-test`.
"""
import json
import math
import os
import re
import stat
import sys
from datetime import date, timedelta

try:
    from policy_model import (is_verified_knots, load_known_tags, merge_versions_storage,
                              set_aside_prerelease, storage_total)
except ImportError:  # running from another directory
    sys.path.insert(0, __file__.rsplit("/", 1)[0] if "/" in __file__ else ".")
    from policy_model import (is_verified_knots, load_known_tags, merge_versions_storage,
                              set_aside_prerelease, storage_total)

_DAY = 86400
_EPOCH = date(1970, 1, 1)
MAX_VERSION_GROUPS = 5    # newest official versions drawn as their own band; older ones fold into "other"
GROUP_MIN_PEAK = 2.0      # a version needs this peak share (percent of one day's nodes) or a final release
SMALL_SAMPLE_NODES = 250  # census days with fewer rated-good nodes are drawn hatched
_MAX_BYTES = 2 * 1024 * 1024
_HASH = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"[A-Za-z0-9.+_-]{1,64}")
_KIND_ID = re.compile(r"[a-z0-9_-]{1,40}")
MAX_KIND_BANDS = 6        # spam kinds drawn as their own band; the rest fold into "other"
NEW_KIND_DAYS = 14        # a new kind must have turned up within this many complete days
NEW_KIND_MIN_HISTORY = 8  # days with a kind split needed before that day, or nothing is "new"
MAX_FEES = 21 * 10 ** 14   # every coin there can be, in sats
POOL_DAYS = 30            # complete days in the pool table
POOL_MIN_BLOCKS = 40      # a pool is named only with this many blocks and 1% of the window's
_POOL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+&()-]{0,39}")
_NO_POOL = re.compile(r"solo( .*)?|unknown \(.*", re.I)   # one miner's own block, not a pool
DATUM_NO_POOL = "DATUM miners"   # cesspool's name for DATUM blocks whose pool it does not know
_BATCH_NAME = re.compile(r"([0-9]{1,7})\.json")
_PLUMB = re.compile(r"plumb", re.I)
# first version-looking token (two-digit major, so dates like 11.16.2026 never match)
_UA_VERSION = re.compile(r"[:]([0-9]{2}\.[0-9]{1,2}\.[0-9]{1,2})(?![0-9])")
_FINAL_UA = re.compile(r"/Satoshi:([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})/Knots:[0-9]{8}/")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _valid_block(obj, lo, hi):
    if not isinstance(obj, dict):
        return None
    h, hsh, t = obj.get("height"), obj.get("hash"), obj.get("time")
    share, w = obj.get("sewage_share"), obj.get("weight")
    if not _is_int(h) or not (lo <= h <= hi):
        return None
    if not isinstance(hsh, str) or not _HASH.fullmatch(hsh):
        return None
    if not _is_int(t) or t <= 0:
        return None
    if isinstance(share, bool) or not isinstance(share, (int, float)):
        return None
    if not math.isfinite(share) or not (0 <= share <= 1):
        return None
    if not _is_int(w) or not (1 <= w <= 4000000):
        return None
    out = {"height": h, "hash": hsh, "time": t, "sewage_share": float(share), "weight": w}
    if "sewage_by_kind" in obj:
        m = _valid_kind_map(obj["sewage_by_kind"], w)
        if m is not None:
            out["sewage_by_kind"] = m
            size = obj.get("size")
            if _is_int(size) and size <= w <= 4 * size:
                r = _valid_kind_map(obj.get("sewage_size_by_kind"), size)
                if r is not None and r.keys() == m.keys():
                    out["size"], out["sewage_size_by_kind"] = size, r
    fees, sf, pool = obj.get("fees"), obj.get("sewage_fees"), obj.get("pool")
    if _is_int(fees) and _is_int(sf) and 0 <= sf <= fees <= MAX_FEES:
        out["fees"], out["sewage_fees"] = fees, sf
    if isinstance(pool, str) and _POOL.fullmatch(pool):
        out["pool"] = pool
    if isinstance(obj.get("datum_miner"), bool):
        out["datum_miner"] = obj["datum_miner"]
    return out


def _valid_kind_map(m, weight):
    """sewage_by_kind ({kind id: integer weight}) re-validated like tools/cesspool-fetch.py does,
    or None (the block is still used, just without a kind split)."""
    if not isinstance(m, dict) or len(m) > 64:
        return None
    total = 0
    for k, v in m.items():
        if not isinstance(k, str) or not _KIND_ID.fullmatch(k):
            return None
        if not _is_int(v) or not (0 <= v <= 4000000):
            return None
        total += v
    return dict(m) if total <= weight else None


_MAX_FILES = 5000


def _read_json(path):
    """Read a cache file only if it is a regular file: no symlinks (the directory is writable by
    another user and this runs as root), no FIFOs or devices (they could block the read)."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            with os.fdopen(fd, "rb") as f:
                fd = -1
                raw = f.read(_MAX_BYTES + 1)
        finally:
            if fd >= 0:
                os.close(fd)
        if len(raw) > _MAX_BYTES:
            return None
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def load_cache(cache_dir):
    """(blocks sorted by height, grader_version or None). Deduped by height, newest `fetched`
    wins (ties: the higher batch number). Missing, corrupt or odd files are skipped."""
    try:
        names = os.listdir(cache_dir)
    except OSError:
        return [], None
    best = {}  # height -> (fetched, batch n, block)
    for name in sorted(names)[:_MAX_FILES]:
        m = _BATCH_NAME.fullmatch(name)
        if not m:
            continue
        n = int(m.group(1))
        d = _read_json(os.path.join(cache_dir, name))
        if not isinstance(d, dict) or not isinstance(d.get("blocks"), list):
            continue
        f, t = d.get("from"), d.get("to")
        lo, hi = n * 1000, n * 1000 + 999
        if not _is_int(f) or not _is_int(t) or not (lo <= f <= t <= hi):
            continue
        if len(d["blocks"]) > 1000:
            continue
        fetched = d.get("fetched")
        fetched = fetched if _is_int(fetched) else 0
        for b in d["blocks"]:
            v = _valid_block(b, f, t)
            if v is None:
                continue
            key = (fetched, n)
            cur = best.get(v["height"])
            if cur is None or key > cur[:2]:
                best[v["height"]] = (fetched, n, v)
    blocks = [best[h][2] for h in sorted(best)]
    gv = None
    st = _read_json(os.path.join(cache_dir, "state.json"))
    if isinstance(st, dict):
        s = st.get("grader_version")
        if isinstance(s, str) and _VERSION.fullmatch(s):
            gv = s
    return blocks, gv


def _weighted(blocks):
    w = sum(b["weight"] for b in blocks)
    return sum(b["sewage_share"] * b["weight"] for b in blocks) / w


def _mean(blocks):
    return sum(b["sewage_share"] for b in blocks) / len(blocks)


def _pct(x):
    """Fraction -> percent, one decimal."""
    return round(x * 100, 1)


def _newest(blocks):
    return max(blocks, key=lambda b: (b["height"], b["time"]))


def _iso(day):
    return (_EPOCH + timedelta(days=day)).isoformat()


def blocks_by_day(blocks):
    """{UTC day number: [blocks]} for COMPLETE days only. The UTC day of the newest block is
    partial and is left out."""
    if not blocks:
        return {}
    cur = _newest(blocks)["time"] // _DAY
    days = {}
    for b in blocks:
        d = b["time"] // _DAY
        if d < cur:
            days.setdefault(d, []).append(b)
    return days


def _last_24h_blocks(blocks):
    ref = _newest(blocks)["time"]
    return [b for b in blocks if b["time"] >= ref - _DAY]


def last_24h(blocks):
    """Weighted share of blocks with time >= newest_time - 86400, or None."""
    if not blocks:
        return None
    win = _last_24h_blocks(blocks)
    return {"blocks": len(win), "share": round(_weighted(win), 4)}


def kind_weights(blocks, key="sewage_by_kind"):
    """{kind id: summed sewage weight} over `blocks`, or None unless EVERY block carries a
    sewage_by_kind map (partial coverage would understate the shares). With
    key="sewage_size_by_kind" the sums are bytes."""
    tw = {}
    for b in blocks:
        m = b.get(key)
        if m is None:
            return None
        for k, v in m.items():
            tw[k] = tw.get(k, 0) + v
    return tw


def kind_bands(days):
    """Band order for the kind split from a list of (kind weights, day block weight) pairs, one
    per fully covered day: up to MAX_KIND_BANDS kinds ranked by PEAK daily share (max over days
    of kind weight / day weight), highest first (ties by id), so a kind that spikes for a couple
    of days gets its own band even if small in total. `unknown` is always included when it has
    any weight; the rest fold into "other", last, when used. A real kind literally called
    "other" is folded too."""
    peak = {}
    used = set()
    for tw, dw in days:
        for k, v in tw.items():
            if v > 0:
                used.add(k)
                peak[k] = max(peak.get(k, 0.0), v / dw)
    cand = sorted((k for k in peak if k != "other"), key=lambda k: (-peak[k], k))
    keep = cand[:MAX_KIND_BANDS]
    if "unknown" in cand and "unknown" not in keep:
        keep = sorted(keep[:MAX_KIND_BANDS - 1] + ["unknown"], key=lambda k: (-peak[k], k))
    if any(k not in keep for k in used):
        keep.append("other")
    return keep


def kind_band_weights(tw, types):
    """Each band's summed sewage weight, in `types` order; everything not named in `types`
    goes to "other"."""
    named = set(types)
    out = []
    for g in types:
        if g == "other":
            out.append(sum(x for k, x in tw.items() if k not in named or k == "other"))
        else:
            out.append(tw.get(g, 0))
    return out


def kind_shares(tw, total_weight, types):
    """Each band's share of `total_weight` in percent (_pct), in `types` order."""
    return [_pct(v / total_weight) for v in kind_band_weights(tw, types)]


def kind_vbytes(tw, types):
    """Each band's virtual bytes (weight / 4, rounded half up to an integer), in `types` order."""
    return [(v + 2) // 4 for v in kind_band_weights(tw, types)]


def new_kinds(day_kinds, last):
    """Spam kinds that are new, as [{"kind", "first", "share"}] sorted by first day, then kind.

    `day_kinds` is {day number: (kind weights, day block weight)} for the days with a kind
    split; `last` is the last complete day. A kind is new when a day within the last
    NEW_KIND_DAYS complete days has it at 0.5% of the day's block weight or more, and no day
    before the first such day has it above 0.05%. `share` is its highest daily percent since.
    Compared in whole weight units, so no rounding decides."""
    order = sorted(day_kinds)
    out = []
    for kind in sorted({k for tw, _ in day_kinds.values() for k in tw}):
        first = next((d for d in order if d > last - NEW_KIND_DAYS
                      and day_kinds[d][0].get(kind, 0) * 200 >= day_kinds[d][1]), None)
        if first is None:
            continue
        before = [day_kinds[d] for d in order if d < first]
        if len(before) < NEW_KIND_MIN_HISTORY:
            continue
        if any(tw.get(kind, 0) * 2000 > w for tw, w in before):
            continue
        share = max(tw.get(kind, 0) / w for d, (tw, w) in day_kinds.items() if d >= first)
        out.append({"kind": kind, "first": _iso(first), "share": _pct(share)})
    return sorted(out, key=lambda r: (r["first"], r["kind"]))


def _spam_bytes(b):
    return sum(b["sewage_size_by_kind"].values())


def half_of_spam(blocks):
    """{"blocks", "of"}: the fewest blocks that together hold at least half of all spam bytes, and
    how many blocks there are. None unless every block has sizes and there is some spam."""
    if not all("size" in b for b in blocks):
        return None
    spam = sorted(map(_spam_bytes, blocks), reverse=True)
    total, got = sum(spam), 0
    for i, v in enumerate(spam, 1):
        got += v
        if v and got * 2 >= total:
            return {"blocks": i, "of": len(blocks)}
    return None


def pools(byday, last):
    """The last POOL_DAYS complete days per pool: {"start", "end", "list": [{"name", "own", "via"}],
    "rest": {"own", "via"}}, most spam bytes first. `own` and `via` are [blocks, bytes, spam bytes]
    of the blocks the pool built itself and of those its miners built with their own DATUM
    gateways, where the pool did not pick the transactions.

    Names are tags that miners choose for themselves, so only one with enough blocks is printed;
    solo miners, unknown ones and the small ones are summed in `rest`. None unless every block has
    sizes and `datum_miner`, and at least 90% have a usable name."""
    days = [d for d in range(last - POOL_DAYS + 1, last + 1) if d in byday]
    blocks = [b for d in days for b in byday[d]]
    if not all("size" in b and "datum_miner" in b for b in blocks):
        return None
    if sum("pool" not in b for b in blocks) * 10 > len(blocks):
        return None
    tally = {}
    for b in blocks:
        name = b.get("pool")
        side = "via" if b["datum_miner"] or name == DATUM_NO_POOL else "own"
        row = tally.setdefault(name, {"own": [0, 0, 0], "via": [0, 0, 0]})[side]
        for i, v in enumerate((1, b["size"], _spam_bytes(b))):
            row[i] += v
    named, rest = [], {"own": [0, 0, 0], "via": [0, 0, 0]}
    for name, r in tally.items():
        n = r["own"][0] + r["via"][0]
        if name is not None and not _NO_POOL.fullmatch(name) and n >= POOL_MIN_BLOCKS and n * 100 >= len(blocks):
            named.append({"name": name, "own": r["own"], "via": r["via"]})
        else:
            for side in rest:
                rest[side] = [x + y for x, y in zip(rest[side], r[side])]
    named.sort(key=lambda r: (-r["own"][2] - r["via"][2], r["name"]))
    return {"start": _iso(days[0]), "end": _iso(last), "list": named, "rest": rest}


def _as_int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def census_samples(lines, day_ts=None):
    """({UTC day number: {user agent: count}}, ts of the first valid sample or None). Each day
    keeps its last valid sample. A sample is valid when ts > 0, b2b_reachable > 0 and the
    version counts sum to it (torn samples are skipped). When `day_ts` is a dict it is filled
    with {UTC day number: ts of the sample that day's counts come from}, so each day can be
    verified at the time it was actually measured (tag first_seen)."""
    samples = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(rec, dict):
            continue
        ts, reach = _as_int(rec.get("ts")), _as_int(rec.get("b2b_reachable"))
        versions = rec.get("versions")
        if ts <= 0 or reach <= 0 or not isinstance(versions, dict) or not versions:
            continue
        vs = {}
        for ua, count in versions.items():
            n = _as_int(count)
            if n > 0:
                vs[str(ua)] = n
        if sum(vs.values()) != reach:
            continue
        # Nodes that wore a version before its release move to a key ua_group() does not
        # verify, so they fold into "other" (or Plumb), never into the release's band.
        samples.append((ts, set_aside_prerelease(vs, rec.get("versions_prerelease"))))
    samples.sort(key=lambda p: p[0])
    out = {}
    for ts, vs in samples:
        out[ts // _DAY] = vs
        if day_ts is not None:
            day_ts[ts // _DAY] = ts
    return out, (samples[0][0] if samples else None)


def census_storage_samples(lines, day_ts=None):
    """The same thing over the RECENTLY-POLLED population: ({UTC day: {user agent: count}},
    ts of the first such sample or None), from versions_storage rather than versions.

    Only samples whose split reconciles are kept, validated exactly as gen_releases does it:
    where the sample publishes the storage_* aggregates or b2b_polled_recently, the per-user-
    agent split has to agree with them. A sample that fails is skipped on this basis only;
    its rated-good counts are unaffected, because census_samples reads them independently.
    `day_ts` works as in census_samples.
    """
    samples = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(rec, dict):
            continue
        ts = _as_int(rec.get("ts"))
        raw = rec.get("versions_storage")
        if ts <= 0 or not isinstance(raw, dict) or not raw:
            continue
        merged = merge_versions_storage(raw)
        if not merged:
            continue
        bad = False
        for field, key in (("storage_archival", "archival"), ("storage_pruned", "pruned"),
                           ("storage_other", "other")):
            if field in rec and sum(b[key] for b in merged.values()) != _as_int(rec.get(field)):
                bad = True
        if bad:
            continue
        vs = {ua: storage_total(b) for ua, b in merged.items()}
        vs = {ua: n for ua, n in vs.items() if n > 0}
        total = sum(vs.values())
        if total <= 0:
            continue
        if "b2b_polled_recently" in rec and total != _as_int(rec.get("b2b_polled_recently")):
            continue
        samples.append((ts, set_aside_prerelease(vs, rec.get("versions_storage_prerelease"))))
    samples.sort(key=lambda p: p[0])
    out = {}
    for ts, vs in samples:
        out[ts // _DAY] = vs
        if day_ts is not None:
            day_ts[ts // _DAY] = ts
    return out, (samples[0][0] if samples else None)


def ua_group(ua, tags=None, ts=None):
    """"Plumb" (anywhere in the user agent), else the version of a VERIFIED official Knots
    build, else None. None folds into "other" in build().

    A build only gets a version band if it really is that release: the leading
    /Satoshi:X.Y.Z/Knots:DATE/ segment has to match a real tag in
    github.com/bitcoinknots/bitcoin. Two things fail that, and both used to pass:

      - an official-SHAPED user agent for a version Knots never released
        (/Satoshi:29.5.2/Knots:20260508/), which was already excluded;
      - a RENAMED build that is not in the official shape at all, but carries a
        version-looking token anyway (/OracleKnots:29.5.1/OracleKnots:20260508/). The shape
        check was only applied when the string was official-shaped, so this fell through to
        the bare version-token search and was counted inside the real 29.5.1 band -- a fork
        whose source nobody can verify, drawn as if it were the release.

    Plumb is still decided first, and deliberately so: a Plumb wrapper is identified by its
    own token rather than by a release claim, and lumping Plumb nodes into "other" would lose
    the one band the panel has for them.

    `ts` is the time of the sample being grouped. A user agent whose tag first appeared AFTER
    it (policy_model.KnownTags.first_seen) is not that release yet and folds into "other":
    a fork wearing /Satoshi:29.5.2/Knots:20260508/ for weeks before a real 29.5.2 was tagged
    must not grow a 29.5.2 band back to the day it appeared. None checks existence only.
    """
    if _PLUMB.search(ua):
        return "Plumb"
    if not is_verified_knots(ua, load_known_tags() if tags is None else tags, ts):
        return None
    m = _UA_VERSION.search(ua)
    return m.group(1) if m else None


def _vkey(v):
    return tuple(int(p) for p in v.split("."))


def version_groups(day_counts, finals):
    """Band order for the version stack: up to MAX_VERSION_GROUPS official versions, oldest
    first, then "Plumb" and "other". A version is a candidate when it is a final release or
    reached GROUP_MIN_PEAK percent of some day's nodes; the newest candidates win."""
    cand = set(finals)
    for counts in day_counts.values():
        tot = sum(counts.values())
        for g, c in counts.items():
            if g is not None and g != "Plumb" and c * 100.0 >= GROUP_MIN_PEAK * tot:
                cand.add(g)
    keep = sorted(cand, key=_vkey)[-MAX_VERSION_GROUPS:]
    return keep + ["Plumb", "other"]


def _tenths(counts, groups):
    """Shares of one day in percent, one decimal, in `groups` order, summing to exactly 100.0
    (largest remainder on tenths of a percent)."""
    tot = sum(counts.values())
    raw = [1000.0 * counts.get(g, 0) / tot for g in groups]
    fl = [int(math.floor(v)) for v in raw]
    left = 1000 - sum(fl)
    order = sorted(range(len(raw)), key=lambda i: (-(raw[i] - fl[i]), i))
    for i in order[:max(0, left)]:
        fl[i] += 1
    return [v / 10.0 for v in fl]


def release_markers(releases, first_ts, tags=None):
    """[{"v": version, "ts": first_ts}], oldest first, for final official Knots builds
    (/Satoshi:X.Y.Z/Knots:DATE/: no release candidates, no Plumb or renamed builds), earliest
    sighting per version. A build first seen within an hour of the first census sample was
    already running when the census began, so it is not a release event and is skipped.

    The shape is not enough: the version and knots date must also match a real tag in one of
    the two Knots repositories (bitcoinknots/bitcoin or knots-dev/bitcoin, where some release
    candidates are cut). A single node advertising /Satoshi:29.5.2/Knots:20260508/
    otherwise created a "29.5.2" marker, a "29.5.2" version band and a whole spam era dated
    from the day that one node appeared. gen_releases.py already drops such rows, so this is
    belt and braces -- it also protects a releases.json written by an older publisher.
    """
    if tags is None:
        tags = load_known_tags()
    best = {}
    for r in releases if isinstance(releases, list) else []:
        if not isinstance(r, dict):
            continue
        ua, ts = r.get("ua"), r.get("first_ts")
        m = _FINAL_UA.fullmatch(ua) if isinstance(ua, str) else None
        if not m or not _is_int(ts) or ts <= 0:
            continue
        # ...and verified AT its first sighting: a row dated before its tag's first_seen
        # (only possible in a releases.json written by an older publisher) is skipped rather
        # than allowed to start an era before the release existed.
        if not is_verified_knots(ua, tags, ts):
            continue
        if first_ts is not None and ts <= first_ts + 3600:
            continue
        v = m.group(1)
        if v not in best or ts < best[v]:
            best[v] = ts
    return sorted(({"v": v, "ts": t} for v, t in best.items()),
                  key=lambda r: (r["ts"], _vkey(r["v"])))


def build_eras(byday, first, last, markers):
    """Era averages over the complete block days first..last (day numbers). `markers` is
    [{"v", "day"}] oldest first, each inside first..last. Eras without blocks are dropped."""
    starts = [(None, first)] + [(m["v"], m["day"]) for m in markers]
    eras = []
    for k, (v, start) in enumerate(starts):
        end = starts[k + 1][1] - 1 if k + 1 < len(starts) else last
        if k > 0:
            name = v
        else:
            name = "before " + starts[1][0] if len(starts) > 1 else "all days"
        bs = [b for d in range(start, end + 1) for b in byday.get(d, [])]
        if not bs:
            continue
        eras.append({"name": name, "start": _iso(start), "end": _iso(end),
                     "w": _pct(_weighted(bs)), "m": _pct(_mean(bs)), "n": len(bs)})
    return eras


def build(cache_dir, census_lines, releases=None, tags=None):
    if tags is None:
        tags = load_known_tags()
    blocks, gv = load_cache(cache_dir)
    latest = _newest(blocks) if blocks else None
    byday = blocks_by_day(blocks)
    out = {
        "source": {"name": "cesspool.lol", "url": "https://cesspool.lol/"},
        "grader_version": gv,
        "latest_block": {"height": latest["height"], "time": latest["time"]} if latest else None,
        "last24h": last_24h(blocks),
        "first_partial": False,
        "small_below": SMALL_SAMPLE_NODES,
        "groups": [],
        "types": [],
        "days": [],
        "releases": [],
        "eras": [],
    }
    if not byday:
        return out
    first, last = min(byday), max(byday)
    out["first_partial"] = min(b["time"] for b in byday[first]) % _DAY > 3600
    census_lines = list(census_lines)
    # Each day is scored at the time of the sample its counts come from (the day's last valid
    # sample), not at the day's start: the exact time is known, so there is nothing to round.
    # A day whose sample predates a tag's first_seen counts that user agent as "other".
    day_ts, day_ts_r = {}, {}
    samples, first_ts = census_samples(census_lines, day_ts)
    # The same grouping over the recently-polled population (archival AND pruned), which is
    # what every other panel on the page counts. Additive: `s`/`c` keep their rated-good
    # meaning for existing readers of this file and `s2`/`c2` carry the wider basis, so
    # nothing that already reads spam-share.json sees a number change under it.
    samples_r, _ = census_storage_samples(census_lines, day_ts_r)

    def _group(day_samples, when):
        out = {}
        for d in range(first, last + 1):
            if d in day_samples:
                c = {}
                for ua, n in day_samples[d].items():
                    g = ua_group(ua, tags, when[d])
                    c[g] = c.get(g, 0) + n
                out[d] = c
        return out

    day_counts = _group(samples, day_ts)        # census day -> {version group or None: nodes}
    day_counts_r = _group(samples_r, day_ts_r)
    marks = release_markers(releases, first_ts, tags)
    for m in marks:
        m["day"] = m["ts"] // _DAY
    marks = [m for m in marks if first <= m["day"] <= last]
    # ONE band list for both bases, chosen over the union of the two, so the legend, the
    # colours and the stacking order are identical whichever a day carries. The keys are
    # made disjoint because version_groups only ever reads .values().
    union = {("v", d): c for d, c in day_counts.items()}
    union.update({("s", d): c for d, c in day_counts_r.items()})
    groups = version_groups(union, [m["v"] for m in marks])
    vset = set(groups)

    # spam by kind: only days where every block carries sewage_by_kind
    dtw = {d: kind_weights(bs) for d, bs in byday.items()}
    day_kinds = {d: (tw, sum(b["weight"] for b in byday[d]))
                 for d, tw in dtw.items() if tw is not None}
    types = kind_bands(list(day_kinds.values()))
    if day_kinds:
        out["new_kinds"] = new_kinds(day_kinds, last)
    for key, v in (("half", half_of_spam([b for bs in byday.values() for b in bs])),
                   ("pools", pools(byday, last))):
        if v is not None:
            out[key] = v
    if types and out["last24h"] is not None:
        win = _last_24h_blocks(blocks)
        tw = kind_weights(win)
        if tw is not None:
            out["last24h"]["t"] = kind_shares(tw, sum(b["weight"] for b in win), types)
            out["last24h"]["tv"] = kind_vbytes(tw, types)

    days = []
    for d in range(first, last + 1):
        row = {"d": _iso(d)}
        bs = byday.get(d)
        if bs:
            row.update(w=_pct(_weighted(bs)), m=_pct(_mean(bs)), n=len(bs),
                       b=(sum(b["weight"] for b in bs) + 2) // 4,
                       z=sum(b["sewage_share"] == 0 for b in bs),
                       h=sum(b["sewage_share"] > 0.5 for b in bs))
            if types and dtw[d] is not None:
                row["t"] = kind_shares(dtw[d], sum(b["weight"] for b in bs), types)
                row["tv"] = kind_vbytes(dtw[d], types)
                real = kind_weights(bs, "sewage_size_by_kind")
                if real is not None:
                    row["rb"] = sum(b["size"] for b in bs)
                    row["rt"] = kind_band_weights(real, types)
            if all("fees" in b for b in bs):
                row["f"] = sum(b["fees"] for b in bs)
                row["sf"] = sum(b["sewage_fees"] for b in bs)
        else:
            row["n"] = 0
        def _fold(counts):
            folded = {}
            for g, n in counts.items():
                k = g if g in vset else "other"
                folded[k] = folded.get(k, 0) + n
            return folded

        if d in day_counts:
            row["s"] = _tenths(_fold(day_counts[d]), groups)
            row["c"] = sum(day_counts[d].values())
        # s2/c2: the same shares over the recently-polled population, in the same `groups`
        # order, present only for days that have one. The page prefers them and marks the
        # day the basis changes.
        if d in day_counts_r:
            row["s2"] = _tenths(_fold(day_counts_r[d]), groups)
            row["c2"] = sum(day_counts_r[d].values())
        days.append(row)
    out["groups"] = groups
    out["types"] = types
    out["days"] = days
    out["releases"] = [{"v": m["v"], "d": _iso(m["day"])} for m in marks]
    out["eras"] = build_eras(byday, first, last, marks)
    return out


def _run_self_test():
    import shutil
    import tempfile
    from policy_model import tags_from_names
    failed = 0

    # The tag set every check below is scored against, passed explicitly so the fixtures do
    # not depend on which tags the host has cached. 29.5.2 and 29.5.3 are deliberately NOT
    # in it: they are the made-up versions the guard exists for.
    TAGS = tags_from_names([
        "v29.1.knots20260508", "v29.4.1.knots20260508", "v29.5.knots20260508",
        "v29.5.knots20260601", "v29.5.1.knots20260508", "v29.5.1.knots20260508rc1",
        "v29.6.knots20260508",
    ])

    def check(label, got, want):
        nonlocal failed
        ok = got == want
        failed += not ok
        print("%s  %-34s got %r want %r" % ("ok  " if ok else "FAIL", label, got, want))

    H = "a" * 64

    def blk(h, t, s, w):
        return {"height": h, "hash": H, "time": t, "sewage_share": s, "weight": w}

    def write_batch(d, n, blocks, fetched=1, lo=None, hi=None):
        with open(os.path.join(d, "%d.json" % n), "w") as f:
            json.dump({"from": n * 1000 if lo is None else lo,
                       "to": n * 1000 + 999 if hi is None else hi,
                       "fetched": fetched, "blocks": blocks}, f)

    def write_state(d, gv):
        with open(os.path.join(d, "state.json"), "w") as f:
            json.dump({"grader_version": gv, "last_full_refresh": 1, "tip_height": 1}, f)

    D0 = 20000 * _DAY

    def test_weighted_share():
        bl = [blk(1, D0 + 10, 1.0, 100), blk(2, D0 + 20, 0.0, 300), blk(3, D0 + _DAY + 5, 0.5, 10)]
        bd = blocks_by_day(bl)
        check("only the complete day", sorted(bd), [20000])
        check("weighted share (not mean)", _pct(_weighted(bd[20000])), 25.0)
        check("per-block mean", _pct(_mean(bd[20000])), 50.0)

    def test_partial_day_excluded():
        newest = D0 + 3 * _DAY + 5000
        bl = [blk(1, D0 + 100, 0.2, 10), blk(2, newest - 90000, 0.4, 10),
              blk(3, newest - 86400, 1.0, 10), blk(4, newest - 100, 0.0, 10),
              blk(5, newest, 0.5, 20)]
        days = sorted(blocks_by_day(bl))
        check("partial day not in days", (newest // _DAY) in days, False)
        check("complete days kept", days, [20000, 20002])
        # window is inclusive at exactly newest-86400: blocks 3,4,5
        check("last24h window", last_24h(bl), {"blocks": 3, "share": round((10 + 0 + 10) / 40, 4)})
        check("last24h empty", last_24h([]), None)

    def test_grouping_and_rounding():
        check("plain version", ua_group("/Satoshi:29.5.1/Knots:20260508/", TAGS), "29.5.1")
        check("rc folds into its version", ua_group("/Satoshi:29.5.1/Knots:20260508rc1/", TAGS),
              "29.5.1")
        check("plumb anywhere wins", ua_group("/Satoshi:29.5.1/Knots:20260508/Plumb:14/", TAGS),
              "Plumb")
        check("plumb, case-insensitive", ua_group("/OracleKnots:29.5.0/x.PLUMB12/", TAGS), "Plumb")
        check("date-like token is not a version",
              ua_group("/GrayersDad:11.16.2026=BLAKE2b/", TAGS), None)
        check("no version at all", ua_group("/btcwire:1.0/", TAGS), None)
        # A RENAMED build is not an official build, whatever version number it advertises.
        # These used to be counted INSIDE the real release's band: the tag check only ran on
        # official-shaped strings, and a renamed fork is not one, so it fell through to the
        # bare version-token search. A fork whose source nobody can verify was then drawn as
        # the release it had named itself after.
        check("renamed fork claiming a real version -> other",
              ua_group("/OracleKnots:29.5.1/OracleKnots:20260508/", TAGS), None)
        check("renamed fork with a uacomment -> other",
              ua_group("/OracleKnots:29.5.1(Forever Money)/OracleKnots:20260508/", TAGS), None)
        check("Satoshi with no Knots segment -> other",
              ua_group("/Satoshi:29.5.1/", TAGS), None)
        check("a git build -> other",
              ua_group("/Satoshi:29.5.1/Knots:20260508-abc1234/", TAGS), None)
        check("anything in front of the official segment -> other",
              ua_group("/Fake:1.0/Satoshi:29.5.1/Knots:20260508/", TAGS), None)
        check("a wrapper around a real release still counts",
              ua_group("/Satoshi:29.5.1/Knots:20260508/PATUM:1.0/", TAGS), "29.5.1")
        # An official-SHAPED user agent for a version Knots never released gets no group of
        # its own and is NOT added to a real release's group: None folds into "other".
        check("unreleased version -> other", ua_group("/Satoshi:29.5.2/Knots:20260508/", TAGS), None)
        check("real version, wrong knots date -> other",
              ua_group("/Satoshi:29.5.1/Knots:20990101/", TAGS), None)
        check("untagged rc -> other", ua_group("/Satoshi:29.5.1/Knots:20260508rc9/", TAGS), None)
        # Plumb is still decided first, verified base or not: unchanged behaviour.
        check("unreleased version with a Plumb token is still Plumb",
              ua_group("/Satoshi:29.5.2/Knots:20260508/Plumb:18/", TAGS), "Plumb")
        check("empty tag set groups no official build",
              ua_group("/Satoshi:29.5.1/Knots:20260508/", frozenset()), None)
        check("tenths sum to 100.0", _tenths({"a": 1, "b": 1, "c": 1}, ["a", "b", "c"]),
              [33.4, 33.3, 33.3])
        check("tenths, missing group", _tenths({"a": 3}, ["a", "b"]), [100.0, 0.0])
        fin = ["29.%d.0" % i for i in range(1, 8)]
        check("newest 5 versions kept", version_groups({}, fin),
              ["29.3.0", "29.4.0", "29.5.0", "29.6.0", "29.7.0", "Plumb", "other"])
        check("peak share promotes a version",
              version_groups({1: {"29.9.0": 5, "29.1.0": 99, "Plumb": 50}, 2: {"29.8.0": 1, None: 99}}, []),
              ["29.1.0", "29.9.0", "Plumb", "other"])

    def test_release_markers():
        rel = [
            {"ua": "/Satoshi:29.4.1/Knots:20260508/", "first_ts": D0 + 100},            # running at start
            {"ua": "/Satoshi:29.5.0/Knots:20260508rc1/", "first_ts": D0 + _DAY},        # candidate
            {"ua": "/Satoshi:29.5.0/Knots:20260508/", "first_ts": D0 + 2 * _DAY + 5},
            {"ua": "/Satoshi:29.5.0/Knots:20260601/", "first_ts": D0 + 2 * _DAY + 9},   # later build date
            {"ua": "/Satoshi:29.5.1/Knots:20260508/Plumb:14/", "first_ts": D0 + 3 * _DAY},
            {"ua": "/OracleKnots:29.5.1/OracleKnots:20260508/", "first_ts": D0 + 3 * _DAY},
            {"ua": "/Satoshi:29.5.1/Knots:20260508/", "first_ts": D0 + 4 * _DAY},
            {"ua": "/Satoshi:29.5.2/Knots:20260508/", "first_ts": True},
            {"ua": 7, "first_ts": D0 + _DAY}, "junk", {"ua": "/Satoshi:29.5.3/Knots:20260508/"},
            # Properly typed, in the final release shape, later than every real marker --
            # and for a version Knots never released. THE row that used to mint an era.
            {"ua": "/Satoshi:29.5.2/Knots:20260508/", "first_ts": D0 + 5 * _DAY},
            {"ua": "/Satoshi:29.5.1/Knots:20990101/", "first_ts": D0 + 5 * _DAY},  # wrong date
        ]
        got = release_markers(rel, D0 + 100, TAGS)
        check("finals only, once each", [(m["v"], m["ts"]) for m in got],
              [("29.5.0", D0 + 2 * _DAY + 5), ("29.5.1", D0 + 4 * _DAY)])
        check("no marker for an unreleased version", [m["v"] for m in got].count("29.5.2"), 0)
        check("not a list", release_markers({"a": 1}, D0, TAGS), [])
        check("no first sample known", [m["v"] for m in release_markers(rel[:1], None, TAGS)], ["29.4.1"])
        check("no tags -> no markers at all", release_markers(rel, D0 + 100, frozenset()), [])

    def test_full_build():
        d = tempfile.mkdtemp()
        try:
            # days 20000..20005 complete (two blocks each: share a at weight 300, share 0 at 100),
            # day 20006 holds the newest block and is partial. The cache starts at 02:00 UTC.
            a = [0.4, 0.4, 0.8, 0.8, 0.2, 0.2]
            bl = []
            for i, ai in enumerate(a):
                t = D0 + i * _DAY + (7200 if i == 0 else 600)
                bl.append(blk(100 + 2 * i, t, ai, 300))
                bl.append(blk(101 + 2 * i, t + 60, 0.0, 100))
            bl.append(blk(200, D0 + 6 * _DAY + 50, 1.0, 100))
            write_batch(d, 0, bl, lo=0, hi=999)
            U = {"x0": "/Satoshi:29.5.0/Knots:20260508/", "x1": "/Satoshi:29.5.1/Knots:20260508rc1/",
                 "pl": "/Satoshi:29.5.1/Knots:20260508/Plumb:14/", "old": "/Satoshi:29.1.0/",
                 "gd": "/GrayersDad:11.16.2026=BLAKE2b/"}

            def line(ts, vs):
                return json.dumps({"ts": ts, "b2b_reachable": sum(vs.values()), "versions": vs})
            cen = [
                line(D0 + _DAY + 10, {U["x0"]: 40, U["old"]: 60}),                 # replaced later that day
                line(D0 + _DAY + 99, {U["x0"]: 50, U["x1"]: 30, U["pl"]: 10, U["old"]: 1, U["gd"]: 9}),
                json.dumps({"ts": D0 + _DAY + 200, "b2b_reachable": 7, "versions": {U["x0"]: 1}}),
                "garbage",
                line(D0 + 2 * _DAY + 1, {U["x0"]: 4}),
                line(D0 + 4 * _DAY + 1, {U["x0"]: 1, U["x1"]: 1, U["pl"]: 1}),
                line(D0 + 5 * _DAY + 1, {U["x1"]: 2}),
                line(D0 + 6 * _DAY + 1, {U["x1"]: 9}),                             # partial day: not drawn
            ]
            rel = [{"ua": U["x0"].replace("29.5.0", "29.4.1"), "first_ts": D0 + _DAY + 10},
                   {"ua": "/Satoshi:29.5.0/Knots:20260508rc1/", "first_ts": D0 + _DAY + 99},
                   {"ua": U["x0"], "first_ts": D0 + 2 * _DAY + 1},
                   {"ua": "/Satoshi:29.5.1/Knots:20260508/", "first_ts": D0 + 4 * _DAY + 1},
                   {"ua": "/Satoshi:29.6.0/Knots:20260508/", "first_ts": D0 + 6 * _DAY + 1}]
            out = build(d, cen, rel, TAGS)
            check("six complete days", [r["d"] for r in out["days"]], [_iso(20000 + i) for i in range(6)])
            check("first day is partial", out["first_partial"], True)
            check("weighted/mean/blocks", [(r["w"], r["m"], r["n"]) for r in out["days"]][:3],
                  [(30.0, 20.0, 2), (30.0, 20.0, 2), (60.0, 40.0, 2)])
            check("groups", out["groups"], ["29.5.0", "29.5.1", "Plumb", "other"])
            sv = {r["d"]: r.get("s") for r in out["days"]}
            check("no version data: first day", sv[_iso(20000)], None)
            check("no version data: gap day", sv[_iso(20003)], None)
            check("last sample of the day wins", sv[_iso(20001)], [50.0, 30.0, 10.0, 10.0])
            check("node count", [r.get("c") for r in out["days"]], [None, 100, 4, None, 3, 2])
            check("rc and 29.5.1 fold together", sv[_iso(20004)], [33.4, 33.3, 33.3, 0.0])
            check("sums to 100", all(abs(sum(s) - 100.0) < 1e-9 for s in sv.values() if s), True)
            check("markers: finals in range, not rc, not preexisting, not future",
                  out["releases"], [{"v": "29.5.0", "d": _iso(20002)}, {"v": "29.5.1", "d": _iso(20004)}])
            check("era boundaries", [(e["name"], e["start"], e["end"], e["w"], e["m"], e["n"])
                                     for e in out["eras"]],
                  [("before 29.5.0", _iso(20000), _iso(20001), 30.0, 20.0, 4),
                   ("29.5.0", _iso(20002), _iso(20003), 60.0, 40.0, 4),
                   ("29.5.1", _iso(20004), _iso(20005), 15.0, 10.0, 4)])
            check("last24h from newest block", out["last24h"]["blocks"], 1 + 2)
            # no releases at all: one era over every day
            out2 = build(d, cen, None, TAGS)
            check("no releases -> one era", [(e["name"], e["n"]) for e in out2["eras"]], [("all days", 12)])
            check("no releases -> no markers", out2["releases"], [])
            # ---- end to end: one node claiming a version Knots never released ----------
            # Exactly the live 29.5.2 case. Before the tag check this added a "29.5.2" band,
            # a "29.5.2" release marker on day 20005 and a "29.5.2" era that swallowed the
            # tail of the series. Everything else must be byte-identical to the run above.
            FAKE = "/Satoshi:29.5.2/Knots:20260508/"
            cen_f = cen[:-2] + [line(D0 + 5 * _DAY + 1, {U["x1"]: 2, FAKE: 1}), cen[-1]]
            rel_f = rel + [{"ua": FAKE, "first_ts": D0 + 5 * _DAY + 1}]
            outf = build(d, cen_f, rel_f, TAGS)
            check("fake release: no band", "29.5.2" in outf["groups"], False)
            check("fake release: groups unchanged", outf["groups"], out["groups"])
            check("fake release: no marker", outf["releases"], out["releases"])
            check("fake release: eras unchanged",
                  [(e["name"], e["start"], e["end"]) for e in outf["eras"]],
                  [(e["name"], e["start"], e["end"]) for e in out["eras"]])
            # its one node is still COUNTED, in "other": the shares stay honest about the
            # population, they just do not call it a release.
            fv = {r["d"]: r.get("s") for r in outf["days"]}
            check("fake release: counted in other", fv[_iso(20005)], [0.0, 66.7, 0.0, 33.3])
            check("fake release: node count includes it",
                  [r.get("c") for r in outf["days"]][5], 3)
            check("fake release: day shares still sum to 100",
                  all(abs(sum(s) - 100.0) < 1e-9 for s in fv.values() if s), True)
            # ---- the same fork, and then a REAL v29.5.2.knots20260508 is tagged ---------
            # The fork broadcasts on day 20001 and day 20005; the tag first appears at T, the
            # START of day 20005. Each day is scored at its own sample's ts, so day 20001
            # (before T) keeps the fork in "other" and only day 20005 gives it a 29.5.2
            # share. A releases.json row dated before T (an older publisher) makes no marker;
            # one dated at/after T does. rc tags go through the same gate (ua_group checks).
            from policy_model import tags_from_first_seen
            T = D0 + 5 * _DAY
            TT = tags_from_first_seen(dict(
                {n: 0 for n in ("v29.1.knots20260508", "v29.4.1.knots20260508",
                                "v29.5.knots20260508", "v29.5.knots20260601",
                                "v29.5.1.knots20260508", "v29.5.1.knots20260508rc1",
                                "v29.6.knots20260508")},
                **{"v29.5.2.knots20260508": T, "v29.5.3.knots20260508rc1": T}))
            check("ua_group: 29.5.2 before T -> other", ua_group(FAKE, TT, T - 1), None)
            check("ua_group: 29.5.2 at T -> 29.5.2", ua_group(FAKE, TT, T), "29.5.2")
            check("ua_group: rc before T -> other",
                  ua_group("/Satoshi:29.5.3/Knots:20260508rc1/", TT, T - 1), None)
            check("ua_group: rc at T -> its version",
                  ua_group("/Satoshi:29.5.3/Knots:20260508rc1/", TT, T), "29.5.3")
            cen_t = list(cen_f)
            cen_t[1] = line(D0 + _DAY + 99, {U["x0"]: 50, U["x1"]: 30, U["pl"]: 10,
                                              U["old"]: 1, FAKE: 9})
            outt = build(d, cen_t, rel + [{"ua": FAKE, "first_ts": D0 + _DAY + 99}], TT)
            tv = {r["d"]: r.get("s") for r in outt["days"]}
            check("tagged later: 29.5.2 band exists (day 20005 counts)",
                  "29.5.2" in outt["groups"], True)
            _i = outt["groups"].index("29.5.2")
            check("tagged later: day 20001 (before T) has NO 29.5.2 share",
                  tv[_iso(20001)][_i], 0.0)
            check("tagged later: day 20005 (after T) has it", tv[_iso(20005)][_i], 33.3)
            check("tagged later: a row dated before T makes no marker",
                  [m["v"] for m in outt["releases"]].count("29.5.2"), 0)
            outt2 = build(d, cen_t, rel + [{"ua": FAKE, "first_ts": T + 1}], TT)
            check("tagged later: a row dated after T makes its marker on day 20005",
                  [m for m in outt2["releases"] if m["v"] == "29.5.2"],
                  [{"v": "29.5.2", "d": _iso(20005)}])
            # contrast: existence-only tags give the fork a share on day 20001 too
            outo = build(d, cen_t, rel, tags_from_names(list(
                "v29.1.knots20260508 v29.4.1.knots20260508 v29.5.knots20260508 "
                "v29.5.knots20260601 v29.5.1.knots20260508 v29.5.1.knots20260508rc1 "
                "v29.6.knots20260508 v29.5.2.knots20260508".split())))
            check("contrast: without first_seen day 20001 shows 29.5.2",
                  {r["d"]: r.get("s") for r in outo["days"]}[_iso(20001)]
                  [outo["groups"].index("29.5.2")] > 0, True)
            # missing block day inside the range stays a gap, not a zero
            write_batch(d, 0, [b for b in bl if b["time"] // _DAY != 20003], lo=0, hi=999)
            gap = [r for r in build(d, cen, rel, TAGS)["days"] if r["d"] == _iso(20003)][0]
            check("empty day is a gap", gap, {"d": _iso(20003), "n": 0})
        finally:
            shutil.rmtree(d)

    def test_storage_basis():
        """s2 / c2: the same version shares over the recently-polled population."""
        d = tempfile.mkdtemp()
        try:
            bl = []
            for i in range(3):
                bl.append(blk(300 + i, D0 + i * _DAY + 600, 0.2, 300))
            bl.append(blk(400, D0 + 3 * _DAY + 50, 0.2, 100))   # partial day
            write_batch(d, 0, bl, lo=0, hi=999)
            A = "/Satoshi:29.5.0/Knots:20260508/"
            B = "/Satoshi:29.5.1/Knots:20260508/"

            def good(ts, vs):
                return json.dumps({"ts": ts, "b2b_reachable": sum(vs.values()), "versions": vs})

            def both(ts, vs, split, extra=None):
                rec = {"ts": ts, "b2b_reachable": sum(vs.values()), "versions": vs,
                       "versions_storage": split,
                       "storage_archival": sum(b["archival"] for b in split.values()),
                       "storage_pruned": sum(b["pruned"] for b in split.values()),
                       "storage_other": sum(b["other"] for b in split.values())}
                if extra:
                    rec.update(extra)
                return json.dumps(rec)

            cen = [
                # day 20000: rated-good counts only, as every sample before the split existed
                good(D0 + 10, {A: 60, B: 40}),
                # day 20001: both, and the two populations disagree -- 100 rated good, 160
                # polled, because 60 pruned nodes are never rated good
                both(D0 + _DAY + 10, {A: 60, B: 40},
                     {A: {"archival": 60, "pruned": 20, "other": 0},
                      B: {"archival": 40, "pruned": 40, "other": 0}},
                     {"b2b_polled_recently": 160}),
                # day 20002: a split that does not reconcile with b2b_polled_recently. The
                # rated-good shares survive; only the newer basis is withheld for that day.
                both(D0 + 2 * _DAY + 10, {A: 50, B: 50},
                     {A: {"archival": 50, "pruned": 10, "other": 0},
                      B: {"archival": 50, "pruned": 10, "other": 0}},
                     {"b2b_polled_recently": 999}),
            ]
            out = build(d, cen, None, TAGS)
            rows = {r["d"]: r for r in out["days"]}
            check("storage basis: three complete days", sorted(rows), [_iso(20000 + i) for i in range(3)])
            check("one band list serves both bases", out["groups"],
                  ["29.5.0", "29.5.1", "Plumb", "other"])
            # s / c are the rated-good view on every day, exactly as before.
            check("s on every day", [bool(rows[_iso(20000 + i)].get("s")) for i in range(3)],
                  [True, True, True])
            check("c is the rated-good count",
                  [rows[_iso(20000 + i)]["c"] for i in range(3)], [100, 100, 100])
            check("day 20001 rated-good shares", rows[_iso(20001)]["s"], [60.0, 40.0, 0.0, 0.0])
            # s2 / c2 only where the split reconciles.
            check("s2 only on the day whose split reconciles",
                  [("s2" in rows[_iso(20000 + i)]) for i in range(3)], [False, True, False])
            check("c2 is the polled count", rows[_iso(20001)]["c2"], 160)
            check("c2 > c (pruned nodes are extra)",
                  rows[_iso(20001)]["c2"] > rows[_iso(20001)]["c"], True)
            # 80/160 and 80/160: the same two releases, a different population, so the shares
            # really do move. That step is what the basis marking on the page is for.
            check("day 20001 polled shares", rows[_iso(20001)]["s2"], [50.0, 50.0, 0.0, 0.0])
            check("the two bases differ on that day",
                  rows[_iso(20001)]["s"] != rows[_iso(20001)]["s2"], True)
            check("s2 sums to 100 wherever it exists",
                  all(abs(sum(r["s2"]) - 100.0) < 1e-9 for r in out["days"] if "s2" in r), True)
            check("s2 is in the same order and length as s",
                  all(len(r["s2"]) == len(r["s"]) == len(out["groups"])
                      for r in out["days"] if "s2" in r), True)
            # Nodes that wore 29.5.1 before it was released: "other" on both bases, and a
            # wrapper that names itself Plumb stays Plumb. The node counts do not move.
            BP = B + "Plumb:18/"
            row = build(d, cen[:1] + [both(
                D0 + _DAY + 10, {A: 60, B: 30, BP: 10},
                {A: {"archival": 60, "pruned": 20, "other": 0},
                 B: {"archival": 40, "pruned": 30, "other": 0},
                 BP: {"archival": 10, "pruned": 0, "other": 0}},
                {"versions_prerelease": {B: 10, BP: 10},
                 "versions_storage_prerelease": {B: {"archival": 10, "pruned": 6}}})],
                None, TAGS)["days"][1]
            check("pre-release nodes fold into other (rated good)",
                  (row["s"], row["c"]), ([60.0, 20.0, 10.0, 10.0], 100))
            check("pre-release nodes fold into other (polled)",
                  (row["s2"], row["c2"]), ([50.0, 33.8, 6.2, 10.0], 160))
            # A renamed fork claiming a real version lands in "other" on BOTH bases, which is
            # the whole point of the ua_group fix: it must not inflate the release band in
            # either population.
            FORK = "/OracleKnots:29.5.1/OracleKnots:20260508/"
            cen_f = cen[:1] + [both(D0 + _DAY + 10, {A: 60, B: 20, FORK: 20},
                                    {A: {"archival": 60, "pruned": 20, "other": 0},
                                     B: {"archival": 20, "pruned": 20, "other": 0},
                                     FORK: {"archival": 20, "pruned": 20, "other": 0}},
                                    {"b2b_polled_recently": 160})] + cen[2:]
            outf = build(d, cen_f, None, TAGS)
            rf = {r["d"]: r for r in outf["days"]}[_iso(20001)]
            check("fork is 'other' on the rated-good basis", rf["s"], [60.0, 20.0, 0.0, 20.0])
            check("fork is 'other' on the polled basis", rf["s2"], [50.0, 25.0, 0.0, 25.0])
            check("the fork gets no band of its own", "29.5.1" in outf["groups"], True)
            check("fork: both bases still sum to 100",
                  (abs(sum(rf["s"]) - 100.0) < 1e-9, abs(sum(rf["s2"]) - 100.0) < 1e-9),
                  (True, True))
            # A series with no versions_storage anywhere produces no s2 at all, and `s` is
            # byte-identical to what it has always been.
            outg = build(d, [cen[0]], None, TAGS)
            check("no storage anywhere -> no s2",
                  any("s2" in r for r in outg["days"]), False)
            check("no storage anywhere -> s unchanged",
                  {r["d"]: r.get("s") for r in outg["days"]}[_iso(20000)],
                  [60.0, 40.0, 0.0, 0.0])
        finally:
            shutil.rmtree(d)

    def test_no_cache():
        d = tempfile.mkdtemp()
        try:
            out = build(d, [], None, TAGS)
            check("no cache days", out["days"], [])
            check("no cache eras", (out["eras"], out["releases"], out["groups"]), ([], [], []))
            check("no cache latest", out["latest_block"], None)
            check("no cache last24h", out["last24h"], None)
            check("missing dir ok", build(os.path.join(d, "nope"), [], None, TAGS)["days"], [])
            write_batch(d, 5, [])
            check("empty batch ok", build(d, [], None, TAGS)["latest_block"], None)
        finally:
            shutil.rmtree(d)

    def test_grader_version_rejected():
        d = tempfile.mkdtemp()
        try:
            for bad in ["<b>x</b>", "v1\n", "", "a" * 65]:
                write_state(d, bad)
                check("gv rejected %r" % bad[:8], build(d, [], None, TAGS)["grader_version"], None)
            write_state(d, "v29.5.1.knots20260508.plumb15+g2")
            check("gv accepted", build(d, [], None, TAGS)["grader_version"],
                  "v29.5.1.knots20260508.plumb15+g2")
        finally:
            shutil.rmtree(d)

    def test_cache_dedupe_and_junk():
        d = tempfile.mkdtemp()
        try:
            write_batch(d, 1, [blk(1000, D0 + 1, 0.1, 10), blk(1001, D0 + 2, 0.1, 10)], fetched=1)
            write_batch(d, 2, [blk(2000, D0 + 3, 0.2, 10)], fetched=5)
            # newer rewrite of batch 1 wins for 1000; 1001 is gone from it
            with open(os.path.join(d, "1.json"), "w") as f:
                json.dump({"from": 1000, "to": 1999, "fetched": 9, "blocks": [
                    blk(1000, D0 + 1, 0.9, 10), {"height": "x"},
                    blk(1500, D0 + 4, float("nan"), 10),
                    blk(5000, D0 + 4, 0.5, 10), blk(1002, D0 + 4, 1.5, 10)]}, f)
            write_batch(d, 7, [blk(7000, D0 + 4, 0.3, 10)], fetched=0)
            with open(os.path.join(d, "3.json"), "w") as f:
                f.write("{not json")
            with open(os.path.join(d, "4.json.tmp"), "w") as f:
                f.write("{}")
            write_batch(d, 6, [blk(6000, D0 + 4, 0.5, 10)], lo=6500, hi=6999)  # outside from/to
            bl, _ = load_cache(d)
            check("dedupe + validate", [(b["height"], b["sewage_share"]) for b in bl],
                  [(1000, 0.9), (2000, 0.2), (7000, 0.3)])
        finally:
            shutil.rmtree(d)

    def test_unsafe_files_skipped():
        d = tempfile.mkdtemp()
        o = tempfile.mkdtemp()
        try:
            write_batch(o, 1, [blk(1000, D0 + 1, 0.5, 10)])
            real = os.path.join(o, "1.json")
            made = False
            try:
                os.symlink(real, os.path.join(d, "1.json"))
                made = True
            except (OSError, NotImplementedError, AttributeError):
                print("skip  symlink test (cannot create symlinks here)")
            if made:
                check("symlinked batch ignored", load_cache(d)[0], [])
            if hasattr(os, "mkfifo"):
                os.mkfifo(os.path.join(d, "2.json"))
                check("FIFO batch skipped, no hang", load_cache(d)[0], [])
            else:
                print("skip  FIFO test (no mkfifo on this platform)")
            write_batch(d, 3, [blk(3000, D0 + 2, 0.5, 10)])
            check("regular file still read", [b["height"] for b in load_cache(d)[0]], [3000])
        finally:
            shutil.rmtree(d)
            shutil.rmtree(o)

    def test_corrupt_cache_exit():
        d = tempfile.mkdtemp()
        try:
            write_state(d, "v1")
            with open(os.path.join(d, "961.json"), "w") as f:
                f.write("{not json")
            cen = os.path.join(d, "census.jsonl")
            open(cen, "w").close()
            check("state ok but no blocks -> exit 1", main(["x", d, cen]), 1)
            d2 = tempfile.mkdtemp()
            try:
                check("no cache at all -> exit 0", main(["x", d2, cen]), 0)
            finally:
                shutil.rmtree(d2)
        finally:
            shutil.rmtree(d)

    def test_types():
        d = tempfile.mkdtemp()
        try:
            # days 20000..20003 complete, 20004 holds the newest block (partial).
            # day 20001 has one unmapped block; every other day is fully mapped.
            # 2 blocks per day, weight 1000 each, share 0.5 and 0.1 -> sewage weight 600/day.
            def mk(i, with_map, m):
                t = D0 + i * _DAY
                b1, b2 = blk(100 + 4 * i, t + 10, 0.5, 1000), blk(101 + 4 * i, t + 20, 0.1, 1000)
                if with_map:
                    b1["sewage_by_kind"], b2["sewage_by_kind"] = m
                return [b1, b2]
            bl = []
            # 8 types plus a tiny unknown: unknown must displace the 6th type; f,g,h fold to other
            m1 = {"a": 200, "b": 100, "c": 60, "d": 50, "e": 40, "f": 20, "g": 15, "h": 10, "unknown": 5}  # 500
            m2 = {"a": 60, "b": 40}                                      # 100
            for i in range(4):
                bl += mk(i, i != 1, (m1, m2))
            bl[2]["sewage_by_kind"] = {"a": 1}                           # day 20001: block 0 mapped,
            bl[3].pop("sewage_by_kind", None)                            # block 1 not -> partial
            bl.append(blk(500, D0 + 4 * _DAY + 5, 0.0, 1000))            # newest, unmapped
            write_batch(d, 0, bl, lo=0, hi=999)
            out = build(d, [], None, TAGS)
            rows = {r["d"]: r for r in out["days"]}
            ty = out["types"]
            check("types: top 6 by weight + unknown + other",
                  ty, ["a", "b", "c", "d", "e", "unknown", "other"])
            check("types: unknown kept though tiny", "unknown" in ty, True)
            check("types: other last", ty[-1], "other")
            check("partial day omits t", "t" in rows[_iso(20001)], False)
            check("full days carry t", [("t" in rows[_iso(20000 + i)]) for i in (0, 2, 3)], [True] * 3)
            for i in (0, 2, 3):
                r = rows[_iso(20000 + i)]
                check("t length == types", len(r["t"]), len(ty))
                check("t sums to w within rounding", abs(sum(r["t"]) - r["w"]) <= 0.05 * len(ty), True)
            r = rows[_iso(20000)]
            check("t values (shares of 2000 weight)", r["t"],
                  [_pct(260 / 2000), _pct(140 / 2000), _pct(60 / 2000), _pct(50 / 2000), _pct(40 / 2000),
                   _pct(5 / 2000), _pct((20 + 15 + 10) / 2000)])
            check("tv values (weight / 4)", r["tv"], [65, 35, 15, 13, 10, 1, 11])
            check("tv only where t is", [("tv" in r) == ("t" in r) for r in out["days"]], [True] * 4)
            check("tv matches t * day weight / 4",
                  all(abs(v - p / 100 * 2000 / 4) <= 0.5 + 0.05 / 100 * 2000 / 4
                      for v, p in zip(r["tv"], r["t"])), True)
            check("last24h without maps has no t", "t" in out["last24h"], False)
            check("last24h without maps has no tv", "tv" in out["last24h"], False)
            # no maps at all
            plain = [{k: v for k, v in b.items() if k != "sewage_by_kind"} for b in bl]
            write_batch(d, 0, plain, lo=0, hi=999)
            o2 = build(d, [], None, TAGS)
            check("no maps -> types []", o2["types"], [])
            check("no maps -> no t anywhere", any("t" in r for r in o2["days"]) or "t" in o2["last24h"], False)
            check("no maps -> no tv anywhere", any("tv" in r for r in o2["days"]) or "tv" in o2["last24h"], False)
            # only the last two complete days have maps, newest block mapped: last24h.t present
            part = [dict(b) for b in plain]
            for b in part:
                if b["time"] >= D0 + 3 * _DAY:
                    b["sewage_by_kind"] = {"x_type": 100} if b["height"] != 500 else {}
            write_batch(d, 0, part, lo=0, hi=999)
            o3 = build(d, [], None, TAGS)
            check("recent-only maps: one type", o3["types"], ["x_type"])
            check("recent-only maps: last24h.t present", o3["last24h"].get("t"), [_pct(200 / 3000)])
            check("recent-only maps: last24h.tv", o3["last24h"].get("tv"), [50])
            check("recent-only maps: older days plain", [("t" in r) for r in o3["days"]],
                  [False, False, False, True])
            # a type id invalid -> map dropped for that block -> day without t
            bad = [dict(b) for b in part]
            for b in bad:
                if b["height"] == 101 + 4 * 3:
                    b["sewage_by_kind"] = {"BAD": 1}
            write_batch(d, 0, bad, lo=0, hi=999)
            o4 = build(d, [], None, TAGS)
            check("invalid map -> day loses t", [("t" in r) for r in o4["days"]][3], False)
            check("invalid map -> day loses tv", "tv" in o4["days"][3], False)
            check("invalid map -> block still counted", o4["days"][3]["n"], 2)
            ov = [dict(b) for b in part]
            ov[-3]["sewage_by_kind"] = {"x_type": 2000}                  # > block weight
            write_batch(d, 0, ov, lo=0, hi=999)
            check("map over block weight dropped", "t" in build(d, [], None, TAGS)["days"][3], False)
            # a real type named "other" is folded, and unknown outside the top 6 still wins a slot
            fo = [dict(b) for b in plain]
            for b in fo:
                b["sewage_by_kind"] = {"other": 10, "unknown": 1, "p": 9, "q": 8, "r": 7, "s": 6, "t": 5, "u": 4}
            write_batch(d, 0, fo, lo=0, hi=999)
            o5 = build(d, [], None, TAGS)
            check("unknown kept below the cut, other folds", o5["types"],
                  ["p", "q", "r", "s", "t", "unknown", "other"])
            row = o5["days"][0]
            check("folded other share", row["t"][-1], _pct(2 * (10 + 4) / 2000))
            check("folded other vbytes", row["tv"][-1], 7)
            check("tv rounds half up", kind_vbytes({"a": 2, "b": 6, "c": 5}, ["a", "b", "c"]), [1, 2, 1])
            # peak beats total: 'spike' is tiny in total (one day) but has the highest single-day share
            sp = [dict(b) for b in plain]
            for b in sp:
                m = {c: 10 for c in "pqrstuv"}                           # steady: 7 types
                if b["time"] // _DAY == 20002:
                    m["spike"] = 400
                b["sewage_by_kind"] = m
            write_batch(d, 0, sp, lo=0, hi=999)
            o6 = build(d, [], None, TAGS)
            check("spike type gets a band, ranked first", o6["types"][0], "spike")
            check("max 6 named + other", (len(o6["types"]), o6["types"][-1]), (7, "other"))
            check("spike share on its day", o6["days"][2]["t"][0], _pct(800 / 2000))
            # the pre-rename key is not read
            ol = [{k: v for k, v in b.items()} for b in plain]
            for b in ol:
                b["sewage_by_type"] = {"a": 10}
            write_batch(d, 0, ol, lo=0, hi=999)
            oo = build(d, [], None, TAGS)
            check("old sewage_by_type ignored", (oo["types"], "t" in oo["days"][0]), ([], False))
            # real cesspool ids use hyphens
            hy = [dict(b) for b in plain]
            for b in hy:
                b["sewage_by_kind"] = {"fake-multisig-padded": 30, "fake-multisig": 20, "unknown": 5}
            write_batch(d, 0, hy, lo=0, hi=999)
            o7 = build(d, [], None, TAGS)
            check("hyphenated ids kept as bands", o7["types"], ["fake-multisig-padded", "fake-multisig", "unknown"])
            check("hyphenated ids carry t", "t" in o7["days"][0], True)
        finally:
            shutil.rmtree(d)

    def test_real_sizes():
        d = tempfile.mkdtemp()
        try:
            def mk(h, day, size, kinds, sizes):
                return dict(blk(h, D0 + day * _DAY + h, 0.5, 1000), size=size, sewage_by_kind=kinds,
                            sewage_size_by_kind=sizes)
            many = {k: 10 for k in "abcdefgh"}
            bl = [mk(1, 0, 400, many, {k: i for i, k in enumerate("abcdefgh")}),
                  mk(2, 0, 301, {"a": 50}, {"a": 40}),
                  mk(3, 1, 400, {"a": 50}, {"a": 40}), mk(4, 1, 400, {"a": 50}, {"b": 40}),
                  mk(5, 2, 1001, {"a": 50}, {"a": 40}), mk(6, 3, 1000, {}, {}),
                  mk(7, 4, 400, {}, {})]
            write_batch(d, 0, bl, lo=0, hi=999)
            out = build(d, [], None, TAGS)
            r = out["days"]
            check("rt: same bands as t, rest in other", (out["types"], r[0].get("rt")),
                  (["a", "b", "c", "d", "e", "f", "other"], [40, 1, 2, 3, 4, 5, 13]))
            check("rb: summed bytes", r[0].get("rb"), 701)
            check("one block with other kinds: no rb or rt that day", ("rb" in r[1], "rt" in r[1], "tv" in r[1]),
                  (False, False, True))
            check("size over weight: no rb or rt that day", ("rb" in r[2], "rt" in r[2], "tv" in r[2]),
                  (False, False, True))
            check("a day without spam", (r[3].get("rb"), r[3].get("rt")), (1000, [0] * 7))
            # nothing published before may change
            old = [{k: v for k, v in b.items() if k not in ("size", "sewage_size_by_kind")} for b in bl]
            write_batch(d, 0, old, lo=0, hi=999)
            was = build(d, [], None, TAGS)
            for x in r:
                x.pop("rb", None), x.pop("rt", None)
            check("everything else is the same without the sizes", out, was)
        finally:
            shutil.rmtree(d)

    def test_fees_half_and_pools():
        d = tempfile.mkdtemp()
        try:
            def mk(h, day, spam=0, pool="A", dm=False, fees=10, sf=1):
                return dict(blk(h, D0 + day * _DAY + h, 0.5, 1000), size=400, sewage_by_kind={"a": spam},
                            sewage_size_by_kind={"a": spam}, fees=fees, sewage_fees=sf, pool=pool, datum_miner=dm)
            def run(bl):
                write_batch(d, 0, bl, lo=0, hi=999)
                return build(d, [], None, TAGS)
            end = mk(999, 40)    # the partial day
            # day 0 is outside the 30 days; days 10 to 39 are in
            bl = ([mk(0, 0, 300, "Old")] + [mk(h, 10, 100, "A", h % 2 == 0) for h in range(1, 61)]
                  + [mk(h, 39, 200, "DATUM miners") for h in range(61, 101)]
                  + [mk(h, 39, 0, "Few") for h in range(101, 140)]
                  + [mk(h, 39, 50, "Solo bc1qxyz") for h in range(140, 190)]
                  + [mk(h, 39, 0, "Unknown (bc1q)") for h in range(190, 240)]
                  + [mk(h, 39, 0, "SOLO", True) for h in range(240, 290)]
                  + [mk(h, 39, 0, "Soloist") for h in range(290, 330)] + [end])
            out = run(bl)
            p = out["pools"]
            check("pool window", (p["start"], p["end"]), (_iso(20010), _iso(20039)))
            check("pools: most spam first, own and via apart, small and solo ones left out", p["list"],
                  [{"name": "DATUM miners", "own": [0, 0, 0], "via": [40, 16000, 8000]},
                   {"name": "A", "own": [30, 12000, 3000], "via": [30, 12000, 3000]},
                   {"name": "Soloist", "own": [40, 16000, 0], "via": [0, 0, 0]}])
            check("pools: everyone else", p["rest"], {"own": [139, 55600, 2500], "via": [50, 20000, 0]})
            # 300 + 8000 + 6000 + 2500 = 16800; 300 + 40 * 200 = 8300, and one of 100 reaches 8400
            check("half of all spam", out["half"], {"blocks": 42, "of": 330})
            check("fees", (out["days"][0]["f"], out["days"][0]["sf"], out["days"][10]["f"]), (10, 1, 600))
            check("no fees on a day without blocks", "f" in out["days"][1], False)
            # 40 blocks but under 1% of the window
            many = [mk(h, 39) for h in range(1, 960)] + [end]
            check("one pool with everything", len(run(many)["pools"]["list"]), 1)
            old_min, globals()["POOL_MIN_BLOCKS"] = POOL_MIN_BLOCKS, 1
            check("under 1% of the blocks: not named",
                  [r["name"] for r in run(many[:-1] + [mk(h, 39, 0, "B") for h in range(960, 969)] + [end])["pools"]["list"]],
                  ["A"])
            globals()["POOL_MIN_BLOCKS"] = old_min

            def without(b, *keys):
                return {k: v for k, v in b.items() if k not in keys}
            def has(o):
                return ("pools" in o, "half" in o, "f" in o["days"][39], "sf" in o["days"][39], "f" in o["days"][10])
            for label, x, want in (
                    ("one block without fees", without(bl[100], "fees"), (True, True, False, False, True)),
                    ("spam fees over fees", dict(bl[100], sewage_fees=11), (True, True, False, False, True)),
                    ("fees a bool", dict(bl[100], fees=True), (True, True, False, False, True)),
                    ("one block without a size", without(bl[100], "size"), (False, False, True, True, True)),
                    ("datum_miner not a bool", dict(bl[100], datum_miner=1), (False, True, True, True, True)),
                    ("one bad pool name", dict(bl[100], pool="<b>"), (True, True, True, True, True))):
                got = run(bl[:100] + [x] + bl[101:])
                check(label, has(got), want)
            check("a bad name never gets out", "<b>" in json.dumps(got), False)
            bad = [dict(b, pool="<b>") if b["height"] in range(290, 324) else b for b in bl]
            check("over 10% without a usable name: no pools", "pools" in run(bad), False)
            check("no spam: no half", "half" in run([mk(h, 39) for h in range(5)] + [end]), False)
            # nothing published before may change
            was = run([without(b, "fees", "sewage_fees", "pool", "datum_miner") for b in bl])
            check("nothing new without the new inputs", ("pools" in was, any("f" in x for x in was["days"])), (False, False))
            out.pop("pools")
            for x in out["days"]:
                x.pop("f", None), x.pop("sf", None)
            check("everything else is the same without the new inputs", out, was)
        finally:
            shutil.rmtree(d)

    def test_size_and_clean_blocks():
        d = tempfile.mkdtemp()
        try:
            write_batch(d, 0, [
                blk(1, D0 + 10, 0.0, 1001), blk(2, D0 + 20, 0.0, 1001), blk(3, D0 + 30, 0.0001, 1000),
                blk(4, D0 + 2 * _DAY + 10, 0.5, 3), blk(5, D0 + 2 * _DAY + 20, 0.5001, 2),
                blk(6, D0 + 3 * _DAY, 0.0, 999)], lo=0, hi=999)
            rows = build(d, [], None, TAGS)["days"]
            check("b: summed first, then / 4, half up", [r.get("b") for r in rows], [751, None, 1])
            check("z: only blocks at exactly 0", [r.get("z") for r in rows], [2, None, 0])
            check("h: only blocks above one half", [r.get("h") for r in rows], [0, None, 1])
            check("no blocks -> no b, z or h", rows[1], {"d": _iso(20001), "n": 0})
        finally:
            shutil.rmtree(d)

    def test_new_kinds():
        # 30 complete days of one block of weight 100000 each, so 0.5% is 500 and 0.05% is 50.
        # The last complete day is 20029: "the last 14" are 20016..20029.
        W, N = 100000, 30

        def run(kinds, n=N, unmapped=()):
            """`kinds` is {kind: {day index: weight}}; returns the whole output."""
            d = tempfile.mkdtemp()
            try:
                bl = []
                for i in range(n):
                    b = blk(100 + i, D0 + i * _DAY + 5, 0.5, W)
                    if i not in unmapped:
                        b["sewage_by_kind"] = {k: v[i] for k, v in kinds.items() if i in v}
                    bl.append(b)
                newest = blk(100 + n, D0 + n * _DAY + 5, 0.5, W)
                newest["sewage_by_kind"] = {"partial-day-kind": 40000}
                write_batch(d, 0, bl + [newest], lo=0, hi=999)
                return build(d, [], None, TAGS)
            finally:
                shutil.rmtree(d)

        def got(kinds, **kw):
            return [(r["kind"], r["first"], r["share"]) for r in run(kinds, **kw)["new_kinds"]]

        big = {"big-%d" % j: {i: 2000 + j for i in range(N)} for j in range(7)}
        o = run(dict(big, tiny={27: 500, 28: 700, 29: 600}))
        check("new kind: folded into other", ("tiny" in o["types"], o["types"][-1]), (False, "other"))
        check("new kind: still reported", o["new_kinds"],
              [{"kind": "tiny", "first": _iso(20027), "share": 0.7}])
        check("new kind: the partial day does not count", got(big), [])
        check("new kind: just under 0.5% is not enough", got({"k": {29: 499}}), [])
        check("new kind: an earlier 0.06% day rules it out", got({"k": {3: 60, 28: 900}}), [])
        check("new kind: an earlier 0.05% day does not", got({"k": {3: 50, 28: 900}}),
              [("k", _iso(20028), 0.9)])
        check("new kind: a slow start inside the window rules it out",
              got({"k": {20: 60, 28: 900}}), [])
        check("new kind: 14th day back is in", got({"k": {16: 900}}), [("k", _iso(20016), 0.9)])
        check("new kind: 15th day back is out", got({"k": {15: 900}}), [])
        check("new kind: 15th and 14th day back is out", got({"k": {15: 900, 16: 900}}), [])
        check("new kind: unknown counts too", got({"unknown": {28: 3000}}),
              [("unknown", _iso(20028), 3.0)])
        check("new kind: sorted by first day, then kind",
              [r[0] for r in got({"c": {25: 900}, "b": {26: 900}, "a": {26: 900}})], ["c", "a", "b"])
        check("new kind: 8 days before it is enough", got({"k": {8: 900}}, n=10),
              [("k", _iso(20008), 0.9)])
        check("new kind: 7 days before it is not", got({"k": {7: 900}}, n=10), [])
        check("new kind: a day with no kind map is skipped",
              got({"k": {27: 900, 28: 800}}, unmapped=(5, 27)), [("k", _iso(20028), 0.8)])
        check("new kind: days with no map are not history",
              got({"k": {8: 900}}, n=10, unmapped=(2,)), [])
        o = run({}, unmapped=range(N))
        check("no kind data -> no new_kinds", ("new_kinds" in o, o["types"]), (False, []))
        check("kind data, nothing new -> []", run({})["new_kinds"], [])

    for t in (test_real_sizes, test_fees_half_and_pools, test_size_and_clean_blocks, test_new_kinds, test_types, test_unsafe_files_skipped, test_corrupt_cache_exit, test_weighted_share, test_partial_day_excluded,
              test_grouping_and_rounding, test_release_markers, test_full_build,
              test_storage_basis, test_no_cache, test_grader_version_rejected, test_cache_dedupe_and_junk):
        t()
    print("\n%s" % ("ALL PASS" if not failed else "%d FAILED" % failed))
    return 1 if failed else 0


def main(argv):
    if "--self-test" in argv:
        return _run_self_test()
    if len(argv) not in (3, 4):
        print("usage: gen_spam_share.py CACHE_DIR CENSUS_JSONL [RELEASES_JSON] | --self-test",
              file=sys.stderr)
        return 2
    try:
        with open(argv[2], encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        print("gen_spam_share: cannot read census: %s" % e, file=sys.stderr)
        return 1
    releases = _read_json(argv[3]) if len(argv) == 4 else None   # unreadable: no release markers
    out = build(argv[1], lines, releases)
    if out["grader_version"] is not None and out["latest_block"] is None:
        # a valid state.json but not one readable block: a corrupt cache, not a fresh install
        print("gen_spam_share: cache has state.json but no readable blocks", file=sys.stderr)
        return 1
    print(json.dumps(out, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
