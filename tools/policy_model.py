#!/usr/bin/env python3
"""Policy model for the census: parse policies.json, bucket a node's user agent by the
newest policy its software enforces, and pick the current policy for a given height.

Standalone and dependency-free so it can be unit-tested with `python3 policy_model.py
--self-test` and imported by the seed-publish generators. The Knots-UA classifier helpers
are copied verbatim from seed-publish's COMMON_PY; at integration they come from the shared
block, not a second copy.
"""
import json
import os
import re
import sys

# --- copied verbatim from seed-publish COMMON_PY ---------------------------------
# The `date` and `rc` groups were added for the tag check below; the set of strings the
# pattern matches is unchanged, so every existing caller of .match() behaves exactly as
# before. Keep it that way: this is the one place the official release SHAPE is defined.
_OFFICIAL_KNOTS_UA = re.compile(
    r"/Satoshi:(?P<ver>[0-9]+\.[0-9]+(?:\.[0-9]+)?)"
    r"(?:\([A-Za-z0-9 .,;_?@-]*\))?"
    r"/Knots:(?P<date>[0-9]{8})(?:rc(?P<rc>[0-9]+))?/"
)


def _version_tuple(text):
    parts = [int(p) for p in text.split(".")]
    return tuple(parts + [0] * (3 - len(parts)))


def parse_min_version(text):
    if not re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", text or ""):
        raise SystemExit("enforcing_min_version must look like 29.4.2, got %r" % (text,))
    return _version_tuple(text)


# --- which official-SHAPED user agents are really official builds ----------------
# The shape above is only what FormatSubVersion() emits; anyone can type it. One node
# advertising /Satoshi:29.5.2/Knots:20260508/ -- a version Knots has never released --
# was enough to mint a release row, a release marker, a spam-share era and an
# "enforcing" verdict out of thin air, and every regeneration recreated it.
#
# So the shape is necessary but not sufficient: an official-looking user agent counts as
# an official build ONLY when it matches a real tag in one of the TWO repositories Knots
# cuts releases in -- github.com/bitcoinknots/bitcoin or github.com/knots-dev/bitcoin.
# The second one is not optional: the 29.4.3 release candidates were cut there and exist
# nowhere else, so a bitcoinknots-only list would have treated 29.4.3rc1..rc5 (real builds,
# up to 44 nodes at once) as unrecognised versions -- the same damage as inventing a
# release, in the other direction. A tag in either repository counts.
# Both sides are normalised to (major, minor, patch, knots_date, rc_number_or_None) with
# patch defaulting to 0, because the node reports 29.5.0 for the two-component tag
# v29.5.knots20260508. The knots DATE is part of the key: /Satoshi:29.5.1/Knots:20990101/
# is as unverified as a made-up version number.
#
# Measurement is NOT filtered by this. seed-census keeps writing raw user agents to
# census.jsonl; only the published interpretation of them ("official", "release",
# "enforcing") requires a tag. That separation is deliberate: a fork that renames itself
# tomorrow must still be visible in the raw series.
KNOTS_TAGS_CACHE_DEFAULT = "/var/lib/census-knots-tags/tags.json"
# Committed fallback, installed next to this module. The cache (written hourly by
# knots-tags-fetch) and the fallback are UNIONED: a tag in either counts, so a host whose
# fetcher has never run still recognises every release that existed at deploy time, and a
# release cut after the deploy is recognised as soon as the fetcher sees it.
DEFAULT_TAGS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "knots-tags.default.json")
# Strict: two or three version components, an 8-digit knots date, an optional rcN. Anything
# else in the repository's tag list (release-note tags, the four-component
# v0.19.0.1.knots20200104, the pre-Knots v0.12.0rc5) is not a release this census can see
# in a user agent anyway, and a loose pattern is exactly the hole this check exists to close.
KNOTS_TAG_NAME = re.compile(r"^v(\d{1,3})\.(\d{1,3})(?:\.(\d{1,3}))?\.knots(\d{8})(?:rc(\d{1,2}))?$")
_TAG_CACHE = {}


def tag_tuple(name):
    """(major, minor, patch, knots_date, rc_or_None) of a release tag name, or None when the
    name is not a release tag in the strict shape above."""
    m = KNOTS_TAG_NAME.match(name) if isinstance(name, str) else None
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0),
            m.group(4), int(m.group(5)) if m.group(5) is not None else None)


def ua_tuple(ua):
    """The same tuple for the LEADING official-shaped /Satoshi:.../Knots:.../ segment of a
    user agent, or None when the string is not in that shape. Trailing segments (/Plumb:18/,
    /PATUM:.../) are ignored exactly as classify_enforcing already ignores them, so a Plumb
    build is keyed by the Knots release it wraps."""
    m = _OFFICIAL_KNOTS_UA.match(ua) if isinstance(ua, str) else None
    if not m:
        return None
    parts = [int(p) for p in m.group("ver").split(".")]
    parts += [0] * (3 - len(parts))
    rc = m.group("rc")
    return (parts[0], parts[1], parts[2], m.group("date"),
            int(rc) if rc is not None else None)


def tags_from_names(names):
    """frozenset of normalised tuples from an iterable of tag names, silently dropping
    anything that is not a release tag. A plain frozenset carries no first-seen times, so
    every tag in it is trusted for all history (see KnownTags)."""
    out = set()
    for n in names or ():
        t = tag_tuple(n)
        if t is not None:
            out.add(t)
    return frozenset(out)


# --- when a tag appeared -----------------------------------------------------------
# A tag NAME existing is not enough on its own. Knots keeps one knots date across a whole
# point series (29.5, 29.5.1 are both knots20260508), so a fork that broadcasts
# /Satoshi:29.5.2/Knots:20260508/ today would match a real v29.5.2.knots20260508 the day it
# is tagged -- and because every history file is rebuilt from the whole census.jsonl each
# hour, the fork's ENTIRE past would then retroactively verify: a 29.5.2 release row starting
# weeks before 29.5.2 existed, and the fork counted as enforcing back then.
#
# So each tag carries the unix time this census first saw it (knots-tags-fetch records it in
# the cache's additive "first_seen" map). A user agent verifies AT TIME ts only when ts is at
# or after its tag's first_seen. 0 means "trusted for all history": every tag that was
# already in the cache when first_seen was introduced, and every tag in the committed
# fallback list, is historic and gets 0.
class KnownTags(frozenset):
    """A frozenset of normalised tag tuples, exactly as before (so `t in tags` and every
    existing caller keep working), plus `first_seen`: {tuple: unix seconds}. A tuple with no
    entry, or a plain frozenset with no attribute at all, is treated as 0."""
    first_seen = {}

    def __new__(cls, first_seen):
        obj = super().__new__(cls, first_seen.keys())
        obj.first_seen = dict(first_seen)
        return obj


def tags_from_first_seen(name_ts):
    """KnownTags from {tag name: first_seen}. Names that are not release tags are dropped;
    two names for one tuple (none exist today) keep the EARLIER time."""
    out = {}
    for n, ts in (name_ts or {}).items():
        t = tag_tuple(n)
        if t is not None and (t not in out or ts < out[t]):
            out[t] = ts
    return KnownTags(out)


def _valid_ts(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _read_tags_file_first_seen(path):
    """{valid tag name: first_seen} for one {"fetched":..,"tags":[..],"first_seen":{..}}
    file, or {} for a file that is missing, unreadable, not JSON, or not that shape. Never
    raises: a broken cache must fall back to the committed list, not take the publish down.

    first_seen per name:
      - the file has no "first_seen" key at all (a cache written before it existed, or the
        committed fallback) -> 0 for every name: historic, trusted for all history, which is
        exactly how such a file was read before;
      - the map is there and holds a valid int >= 0 for the name -> that value;
      - the map is there but has no valid entry for the name (a hand edit; the fetcher always
        writes a complete map) -> the file's "fetched" time if valid, else 0. The tag was in
        the cache by then at the latest, and assuming later rather than earlier is the
        direction that cannot backdate a release.
    """
    try:
        with open(path, "rb") as f:
            raw = f.read(1 << 20)
        d = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return {}
    if not isinstance(d, dict) or not isinstance(d.get("tags"), list):
        return {}
    names = [n for n in d["tags"] if isinstance(n, str) and KNOTS_TAG_NAME.match(n)]
    if "first_seen" not in d:
        return {n: 0 for n in names}
    fs = d["first_seen"] if isinstance(d["first_seen"], dict) else {}
    fallback = d.get("fetched") if _valid_ts(d.get("fetched")) else 0
    return {n: (fs[n] if _valid_ts(fs.get(n)) else fallback) for n in names}


def _read_tags_file(path):
    """The valid tag names in one tags file, or [] (see _read_tags_file_first_seen)."""
    return list(_read_tags_file_first_seen(path))


def load_known_tag_first_seen(path=None, default_path=None):
    """{tag name: first_seen} over the fetched cache and the committed fallback: the union of
    the names, each with the MINIMUM first_seen any source gives it (the fallback always gives
    0). Same location rules and the same fail-closed SystemExit as load_known_tag_names."""
    cache = path or os.environ.get("KNOTS_TAGS_CACHE") or KNOTS_TAGS_CACHE_DEFAULT
    out = dict(_read_tags_file_first_seen(cache))
    for n, ts in _read_tags_file_first_seen(default_path or DEFAULT_TAGS_FILE).items():
        if n not in out or ts < out[n]:
            out[n] = ts
    if not out:
        raise SystemExit(
            "no Knots release tags available: neither the cache (%s) nor the committed "
            "fallback (%s) holds a usable tag list, so no user agent could be verified as "
            "an official release. Refusing to classify rather than trusting the shape."
            % (cache, default_path or DEFAULT_TAGS_FILE))
    return out


def load_known_tag_names(path=None, default_path=None):
    """Sorted union of the fetched cache and the committed fallback, as tag NAMES.

    `path` overrides the cache location (else $KNOTS_TAGS_CACHE, else the default). Raises
    SystemExit when neither source yields a single valid tag: that means the deploy is
    broken (the fallback ships beside this module), and failing closed is right -- the
    alternative, treating every official-shaped string as a release, is the bug this
    function exists to fix.
    """
    return sorted(load_known_tag_first_seen(path, default_path))


def load_known_tags(path=None, default_path=None):
    """The same list as normalised tuples (a KnownTags, carrying first_seen), memoized per
    (cache, fallback) pair so the generators do not re-read the files once per user agent."""
    key = (path or os.environ.get("KNOTS_TAGS_CACHE") or KNOTS_TAGS_CACHE_DEFAULT,
           default_path or DEFAULT_TAGS_FILE)
    if key not in _TAG_CACHE:
        _TAG_CACHE[key] = tags_from_first_seen(load_known_tag_first_seen(path, default_path))
    return _TAG_CACHE[key]


def tuple_tag_name(t):
    """The three-component tag name of a normalised tuple (tag_tuple's inverse), or None for a
    tuple no release tag could ever have, e.g. /Satoshi:9999.1.1/."""
    name = "v%d.%d.%d.knots%s%s" % (t[0], t[1], t[2], t[3], "" if t[4] is None else "rc%d" % t[4])
    return name if tag_tuple(name) == t else None


def tag_list_fetched(path=None):
    """When the fetched cache's tag list was downloaded (unix seconds), or None when there is no
    usable cache. Only the cache can answer "this tag did not exist at time t": the committed
    fallback is as old as the last deploy, so it never counts here."""
    cache = path or os.environ.get("KNOTS_TAGS_CACHE") or KNOTS_TAGS_CACHE_DEFAULT
    if not _read_tags_file_first_seen(cache):
        return None
    try:
        with open(cache, "rb") as f:
            fetched = json.loads(f.read(1 << 20).decode("utf-8")).get("fetched")
    except (OSError, ValueError, RecursionError):
        return None
    return fetched if _valid_ts(fetched) and fetched > 0 else None


def knots_first_seen(ua, tags=None):
    """None when `ua` is not a verified official build at all; else the first_seen of its
    tag (0 = trusted for all history). Lets a caller that scores one user agent across many
    samples do the tag lookup once."""
    t = ua_tuple(ua)
    if t is None:
        return None
    if tags is None:
        tags = load_known_tags()
    if t not in tags:
        return None
    return getattr(tags, "first_seen", {}).get(t, 0)


def is_verified_knots(ua, tags=None, ts=None):
    """True when `ua` is in the official release shape AND its (version, knots date, rc)
    matches a real Knots tag -- and, when `ts` (the sample's unix time) is given, that tag
    had already been seen by then. `tags` is a set of normalised tuples (load_known_tags());
    None loads the deployed list. ts=None checks existence only, the old behaviour: right for
    "is this a release at all", wrong for scoring a historic sample."""
    fs = knots_first_seen(ua, tags)
    return fs is not None and (ts is None or ts >= fs)


def classify_enforcing(ua, min_version, tags=None, ts=None):
    """Official Knots build at or above min_version. An official-SHAPED user agent that
    matches no release tag is NOT enforcing, however high the version number it claims, and
    nor is one whose tag first appeared after the sample time `ts` (when given)."""
    if not isinstance(ua, str):
        return False
    m = _OFFICIAL_KNOTS_UA.match(ua)
    if not m or not _version_tuple(m.group("ver")) >= min_version:
        return False
    return is_verified_knots(ua, tags, ts)


def canonicalize(ua):
    """Drop the -uacomment from the LEADING /Satoshi:X(comment)/ segment and keep every
    following segment exactly as reported, so two nodes on the same build differ only by
    their operator's vanity string collapse onto one key.

    The comment is stripped regardless of what follows. It used to be stripped only when a
    /Knots:.../ segment was the LAST thing in the string (the pattern was anchored with $),
    so /Satoshi:29.4.3(Cypherpunk Is Alive)/Knots:20260508/Plumb:8/ stayed separate from
    /Satoshi:29.4.3/Knots:20260508/Plumb:8/ -- one release split across several rows, and the
    page's "releases no longer seen" list filled up with vanity strings.

    Only the leading segment's comment goes. A comment in a LATER segment (a wrapper's own
    parenthesis, e.g. /BLAKE2B(Firing the miners)/) is part of how that wrapper identifies
    itself, not an operator's -uacomment, and is left alone.

    A string that does not start /Satoshi:<version>(...)/ is returned unchanged, so a
    renamed fork, a string with no comment, and anything malformed all stay as reported.
    """
    m = re.match(r"^(/Satoshi:[0-9]+(?:\.[0-9]+)*)\([^)]*\)(/.*)$", ua)
    return m.group(1) + m.group(2) if m else ua


# --- policy model ---------------------------------------------------------------
def parse_policies(text):
    """Parse policies.json text into a validated list of epoch dicts, in the strictly
    increasing activation order they must be given in. Each dict is
    {id, name, short, activation:int, end:int, min_version:tuple}. Raises SystemExit on any
    malformation, so a bad file makes the caller fail closed rather than publish nonsense.
    """
    try:
        raw = json.loads(text)
    except ValueError as e:
        raise SystemExit("policies.json is not valid JSON: %s" % e)
    if not isinstance(raw, list) or not raw:
        raise SystemExit("policies.json must be a non-empty list of policy epochs")
    out = []
    seen_ids = set()
    prev_activation = prev_end = None
    prev_min = None
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise SystemExit("policy %d is not an object" % i)
        for key in ("id", "name", "short", "activation", "end", "enforcing_min_version"):
            if key not in item:
                raise SystemExit("policy %d is missing %r" % (i, key))
        pid = item["id"]
        if not isinstance(pid, str) or not pid:
            raise SystemExit("policy %d has a non-string or empty id" % i)
        if pid == "pre":
            raise SystemExit("policy id 'pre' is reserved for the catch-all bucket")
        if pid in seen_ids:
            raise SystemExit("duplicate policy id %r" % pid)
        seen_ids.add(pid)
        # bool is an int subclass, so reject it explicitly; floats/strings are rejected too, so
        # a value like 29.40 (a JSON number, not a string) cannot silently become "29.4".
        for k in ("activation", "end"):
            if not isinstance(item[k], int) or isinstance(item[k], bool):
                raise SystemExit("policy %r has a non-integer %s" % (pid, k))
        activation, end = item["activation"], item["end"]
        # Optional: a rule that ends by time (median time past, unix seconds) rather than at a
        # height, e.g. at RDTS expiry. "end" then stays the height bound for bucketing only.
        end_time = item.get("end_time")
        if end_time is not None and (not isinstance(end_time, int) or isinstance(end_time, bool)
                                     or end_time <= 0):
            raise SystemExit("policy %r has a non-positive or non-integer end_time" % pid)
        if not isinstance(item["enforcing_min_version"], str):
            raise SystemExit("policy %r enforcing_min_version must be a string" % pid)
        min_version = parse_min_version(item["enforcing_min_version"])
        if end <= activation:
            raise SystemExit("policy %r has end <= activation" % pid)
        if prev_activation is not None and activation <= prev_activation:
            raise SystemExit("policies must be in strictly increasing activation order "
                             "(policy %r breaks it)" % pid)
        if prev_end is not None and activation < prev_end:
            raise SystemExit("policy %r overlaps the previous epoch (its activation is before "
                             "the previous end)" % pid)
        if prev_min is not None and min_version <= prev_min:
            raise SystemExit("policy %r enforcing_min_version must be strictly greater than the "
                             "previous epoch's (newer software, newer rule)" % pid)
        prev_activation, prev_end, prev_min = activation, end, min_version
        out.append({
            "id": pid, "name": str(item["name"]), "short": str(item["short"]),
            "activation": activation, "end": end, "end_time": end_time,
            "min_version": min_version,
        })
    return out


def policy_bucket(ua, policies, tags=None, ts=None):
    """The id of the highest-activation policy whose enforcing_min_version this node's
    software satisfies, else 'pre'. Exclusive: a node is counted in exactly one bucket.
    An unverified official-shaped user agent falls to 'pre' like any other fork, and so does
    one whose tag first appeared after the sample time `ts` (when given).
    """
    if tags is None:
        tags = load_known_tags()
    for p in sorted(policies, key=lambda x: x["activation"], reverse=True):
        if classify_enforcing(ua, p["min_version"], tags, ts):
            return p["id"]
    return "pre"


def current_policy(policies, max_height):
    """The epoch whose [activation, end) contains max_height; else the latest already
    activated (max_height >= activation); else None (before the first activation).
    """
    ordered = sorted(policies, key=lambda x: x["activation"])
    for p in ordered:
        if p["activation"] <= max_height < p["end"]:
            return p
    activated = [p for p in ordered if p["activation"] <= max_height]
    return activated[-1] if activated else None


def next_policy(policies, max_height):
    """The first epoch that has NOT activated yet at max_height, i.e. the lowest activation
    strictly greater than it; None once the last epoch has activated.

    Strictly greater, not >=: at exactly the activation height the rule is already in force
    (current_policy returns it), so a countdown to it would read "0 blocks remaining" for a
    rule that is live. The page needs the two to be mutually exclusive.
    """
    for p in sorted(policies, key=lambda x: x["activation"]):
        if p["activation"] > max_height:
            return p
    return None


# --- per-version storage split --------------------------------------------------
_STORAGE_KEYS = ("archival", "pruned", "other")


def _as_int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def merge_versions_storage(raw):
    """versions_storage from a census line, with its keys canonicalized the same way
    d["versions"] is, counts summed on collision.

    Returns {} for anything that is not a dict, and skips entries that are not dicts, so a
    torn line degrades to "this sample has no split" rather than to fabricated zeros. Only
    the three known sub-keys are kept: an unknown one would silently leave the archival +
    pruned + other == total invariant the page relies on.
    """
    if not isinstance(raw, dict):
        return {}
    out = {}
    for ua, buckets in raw.items():
        if not isinstance(buckets, dict):
            continue
        key = canonicalize(str(ua))
        slot = out.setdefault(key, {k: 0 for k in _STORAGE_KEYS})
        for k in _STORAGE_KEYS:
            slot[k] += _as_int(buckets.get(k))
    return out


def storage_total(buckets):
    """archival + pruned + other of one versions_storage entry."""
    if not isinstance(buckets, dict):
        return 0
    return sum(_as_int(buckets.get(k)) for k in _STORAGE_KEYS)


# --- nodes that wore a version before it was released ------------------------------
# seed-census remembers, per address, which nodes broadcast an official-shaped version before
# its tag existed, and publishes how many of each count they are in a parallel "<field>_prerelease"
# map. Once the tag is real the user agent itself verifies, so those nodes have to be taken out
# of it before anything is classified. They are moved under a key no user agent can have (census
# strings hold no control characters) and that is not official-shaped, so every classifier in
# this file treats them as unrecognised and every sum stays exact.
PRERELEASE_PREFIX = "\x01prerelease "


def count_of(value):
    """Nodes in one per-version entry: a plain count, or a dict of bucket counts."""
    if isinstance(value, dict):
        return sum(_as_int(v) for v in value.values())
    return _as_int(value)


def set_aside_prerelease(counts, marked):
    """`counts` ({user agent: n}) with the pre-release nodes moved to PRERELEASE_PREFIX + user
    agent. `marked` is the sample's "<field>_prerelease" map, its keys raw or canonical. Absent
    or malformed (every sample older than the field) returns `counts` unchanged, and it can
    never take out more nodes than a row has."""
    if not isinstance(marked, dict) or not marked:
        return counts
    out = dict(counts)
    for raw, value in marked.items():
        ua = raw if raw in out else canonicalize(raw)
        have = _as_int(out.get(ua))
        m = min(count_of(value), have)
        if m <= 0:
            continue
        out[ua] = have - m
        if not out[ua]:
            del out[ua]
        out[PRERELEASE_PREFIX + ua] = _as_int(out.get(PRERELEASE_PREFIX + ua)) + m
    return out


# --- what data.json publishes about the policies ---------------------------------
def policy_summary(policy):
    """The naming half of a policy epoch, for the page's section titles. Deliberately
    without min_version: the page must never re-derive enforcement from a version number
    in JS, only read the generated enforcing list.
    """
    if not policy:
        return None
    return {"id": policy["id"], "name": policy["name"], "short": policy["short"]}


def enforcing_versions(uas, min_version, tags=None, ts=None):
    """Every user agent in uas that classifies as enforcing at min_version (at sample time
    `ts`, when given), sorted for a stable diff between runs."""
    if tags is None:
        tags = load_known_tags()
    return sorted(ua for ua in uas if classify_enforcing(ua, min_version, tags, ts))


def next_policy_block(policies, max_height, uas, tags=None, ts=None):
    """data.json's next_policy: the epoch that has not activated yet at max_height, with
    the readiness list scored against ITS minimum version over the same user agents the
    sample publishes. None once the last epoch has activated.

    enforcing_versions is generated here rather than left to the page because the page
    must not parse version numbers out of user-agent strings -- that is the one piece of
    consensus-sensitive classification, and it has exactly one home.
    """
    p = next_policy(policies, max_height)
    if not p:
        return None
    out = policy_summary(p)
    out.update({
        "activation": p["activation"],
        "end": p["end"],
        "enforcing_versions": enforcing_versions(uas, p["min_version"], tags, ts),
    })
    if p.get("end_time") is not None:
        out["end_time"] = p["end_time"]
    return out


# --- self-test ------------------------------------------------------------------
def _run_self_test():
    failed = 0

    def check(label, got, want):
        nonlocal failed
        ok = got == want
        failed += not ok
        print("%s  %-6s want %-6s  %s" % ("ok  " if ok else "FAIL", got, want, label))

    def expect_raises(label, fn):
        nonlocal failed
        try:
            fn()
            failed += 1
            print("FAIL  (no raise)  %s" % label)
        except SystemExit:
            print("ok    (raised)    %s" % label)

    POL = parse_policies(
        '[{"id":"m45","name":"45d","short":"45d","activation":973440,"end":979920,'
        '"enforcing_min_version":"29.4.2"},'
        '{"id":"m180","name":"180d","short":"180d","activation":979920,"end":1005840,'
        '"enforcing_min_version":"29.5.0"}]'
    )
    # The tag set every classification below is scored against. Passed explicitly so these
    # checks do not depend on which tags the host happens to have cached, and so the
    # fixture's invented versions (29.5.0/20270101, 30.0) can be "real" here. The shipped
    # list is exercised separately, further down.
    TAGS = tags_from_names([
        "v29.4.1.knots20260508", "v29.4.1.knots20260508rc4",
        "v29.4.2.knots20260508", "v29.4.2.knots20260508rc1",
        "v29.4.3.knots20260508", "v29.5.knots20270101", "v29.5.1.knots20270101",
        "v30.0.knots20270101",
    ])
    # bucketing (highest tier satisfied, exclusive)
    check("29.4.2 -> m45", policy_bucket("/Satoshi:29.4.2/Knots:20260508/", POL, TAGS), "m45")
    check("29.4.3 -> m45", policy_bucket("/Satoshi:29.4.3/Knots:20260508/", POL, TAGS), "m45")
    check("29.5.0 -> m180", policy_bucket("/Satoshi:29.5.0/Knots:20270101/", POL, TAGS), "m180")
    check("30.0 -> m180", policy_bucket("/Satoshi:30.0/Knots:20270101/", POL, TAGS), "m180")
    check("29.4.1 -> pre", policy_bucket("/Satoshi:29.4.1/Knots:20260508/", POL, TAGS), "pre")
    check("OracleKnots -> pre",
          policy_bucket("/OracleKnots:29.5.0/OracleKnots:20270101/", POL, TAGS), "pre")
    check("comment+trailer -> m45",
          policy_bucket("/Satoshi:29.4.2(x)/Knots:20260508/Plumb:6/", POL, TAGS), "m45")
    # THE regression: an official-SHAPED user agent for a version Knots never released is
    # not enforcing and does not get a policy bucket, however high the number.
    check("unreleased 29.9.9 -> pre",
          policy_bucket("/Satoshi:29.9.9/Knots:20270101/", POL, TAGS), "pre")
    check("unreleased patch 29.5.2 -> pre",
          policy_bucket("/Satoshi:29.5.2/Knots:20270101/", POL, TAGS), "pre")
    check("real version, wrong knots date -> pre",
          policy_bucket("/Satoshi:29.4.2/Knots:20990101/", POL, TAGS), "pre")
    check("unverified Plumb build -> pre",
          policy_bucket("/Satoshi:29.5.2/Knots:20270101/Plumb:18/", POL, TAGS), "pre")
    # canonicalize: the leading -uacomment goes whatever follows it, every following
    # segment survives, and anything else is returned untouched.
    check("canon: comment, Knots last",
          canonicalize("/Satoshi:29.4.2(vanity)/Knots:20260508/"),
          "/Satoshi:29.4.2/Knots:20260508/")
    # THE regression: a trailing segment used to block the strip, splitting one release
    # across a row per vanity string.
    check("canon: comment, trailing segment",
          canonicalize("/Satoshi:29.4.3(Cypherpunk Is Alive)/Knots:20260508/Plumb:8/"),
          "/Satoshi:29.4.3/Knots:20260508/Plumb:8/")
    check("canon: two vanity strings agree",
          canonicalize("/Satoshi:29.4.3(Cypherpunk Is Alive)/Knots:20260508/Plumb:8/") ==
          canonicalize("/Satoshi:29.4.3(PyBLOCK-BIP110)/Knots:20260508/Plumb:8/") ==
          "/Satoshi:29.4.3/Knots:20260508/Plumb:8/", True)
    check("canon: several trailing segments",
          canonicalize("/Satoshi:29.4.2(x)/Knots:20260508/PATUM:1.0.1(https://b.xyz:8443)/Crew/"),
          "/Satoshi:29.4.2/Knots:20260508/PATUM:1.0.1(https://b.xyz:8443)/Crew/")
    # A parenthesis in a LATER segment belongs to that wrapper, not to -uacomment: kept.
    check("canon: later segment keeps its own parens",
          canonicalize("/Satoshi:29.4.2(BitcoinIsMoney)/Knots:20260508/BLAKE2B(Firing the miners)/"),
          "/Satoshi:29.4.2/Knots:20260508/BLAKE2B(Firing the miners)/")
    check("canon: empty comment",
          canonicalize("/Satoshi:29.4.2()/Knots:20260508/"), "/Satoshi:29.4.2/Knots:20260508/")
    check("canon: no Knots segment at all",
          canonicalize("/Satoshi:29.4.2(x)/"), "/Satoshi:29.4.2/")
    check("canon: no comment is untouched",
          canonicalize("/Satoshi:29.4.2/Knots:20260508/Plumb:8/"),
          "/Satoshi:29.4.2/Knots:20260508/Plumb:8/")
    check("canon: renamed fork untouched",
          canonicalize("/OracleKnots:29.4.2(Forever Money)/OracleKnots:20260508/"),
          "/OracleKnots:29.4.2(Forever Money)/OracleKnots:20260508/")
    check("canon: not anchored at the start -> untouched",
          canonicalize("/Fake:1.0/Satoshi:29.4.2(x)/Knots:20260508/"),
          "/Fake:1.0/Satoshi:29.4.2(x)/Knots:20260508/")
    check("canon: comment not followed by a segment -> untouched",
          canonicalize("/Satoshi:29.4.2(x)"), "/Satoshi:29.4.2(x)")
    check("canon: empty string", canonicalize(""), "")
    check("canon: garbage", canonicalize("garbage"), "garbage")
    # Canonicalizing an already-canonical key is a no-op, so republishing a file that was
    # written by an older build of this module converges instead of drifting.
    check("canon: idempotent",
          canonicalize(canonicalize("/Satoshi:29.4.3(v)/Knots:20260508/Plumb:8/")),
          "/Satoshi:29.4.3/Knots:20260508/Plumb:8/")
    # Stripping the comment must never change the enforcement verdict: the classifier
    # already ignores a well-formed comment, so both forms score the same.
    for _ua in ("/Satoshi:29.4.3(Cypherpunk Is Alive)/Knots:20260508/Plumb:8/",
                "/Satoshi:29.4.1(MiniBolt node)/Knots:20260508/",
                "/OracleKnots:29.4.2(Forever Money)/OracleKnots:20260508/"):
        check("canon keeps the verdict for %s" % _ua,
              classify_enforcing(canonicalize(_ua), _version_tuple("29.4.2"), TAGS),
              classify_enforcing(_ua, _version_tuple("29.4.2"), TAGS))
    # current_policy by height
    check("h=973440 -> m45", current_policy(POL, 973440)["id"], "m45")
    check("h=979919 -> m45", current_policy(POL, 979919)["id"], "m45")
    check("h=979920 -> m180", current_policy(POL, 979920)["id"], "m180")
    check("h=2000000 -> m180", current_policy(POL, 2000000)["id"], "m180")
    check("h=900000 -> None", current_policy(POL, 900000), None)
    # next_policy: the countdown target. Mutually exclusive with current_policy at every
    # height, and absent once the last epoch has activated.
    check("next h=900000 -> m45", next_policy(POL, 900000)["id"], "m45")
    check("next h=973439 -> m45", next_policy(POL, 973439)["id"], "m45")
    check("next h=973440 -> m180", next_policy(POL, 973440)["id"], "m180")
    check("next h=979919 -> m180", next_policy(POL, 979919)["id"], "m180")
    check("next h=979920 -> None", next_policy(POL, 979920), None)
    check("next h=2000000 -> None", next_policy(POL, 2000000), None)
    check("next != current at h=973440",
          next_policy(POL, 973440)["id"] != current_policy(POL, 973440)["id"], True)
    # versions_storage: canonical merge, and the per-entry total the page sums
    VS = merge_versions_storage({
        "/Satoshi:29.4.2/Knots:20260508/": {"archival": 5, "pruned": 2, "other": 0},
        "/Satoshi:29.4.2(vanity)/Knots:20260508/": {"archival": 1, "pruned": 3},
        "/OracleKnots:29.4.3/OracleKnots:20260508/": {"other": 4},
        "/Satoshi:29.4.1/Knots:20260508/": "not a dict",
    })
    check("vs canonical merge", VS["/Satoshi:29.4.2/Knots:20260508/"],
          {"archival": 6, "pruned": 5, "other": 0})
    check("vs missing sub-key -> 0", VS["/OracleKnots:29.4.3/OracleKnots:20260508/"],
          {"archival": 0, "pruned": 0, "other": 4})
    check("vs non-dict entry dropped", "/Satoshi:29.4.1/Knots:20260508/" in VS, False)
    check("vs merge preserves the sum", sum(storage_total(v) for v in VS.values()), 15)
    check("vs row count after merge", len(VS), 2)
    check("vs not a dict -> {}", merge_versions_storage(None), {})
    # The same merge through versions_storage, for the trailing-segment case that used to
    # keep one release on a row per vanity string.
    VS2 = merge_versions_storage({
        "/Satoshi:29.4.3(Cypherpunk Is Alive)/Knots:20260508/Plumb:8/": {"archival": 2},
        "/Satoshi:29.4.3(PyBLOCK-BIP110)/Knots:20260508/Plumb:8/": {"pruned": 1},
        "/Satoshi:29.4.3/Knots:20260508/Plumb:8/": {"archival": 3, "other": 1},
    })
    check("vs trailing-segment merge row count", len(VS2), 1)
    check("vs trailing-segment merge counts", VS2["/Satoshi:29.4.3/Knots:20260508/Plumb:8/"],
          {"archival": 5, "pruned": 1, "other": 1})
    check("storage_total of junk", storage_total("x"), 0)
    # next_policy_block: what data.json publishes for the countdown. The user-agent set is
    # the union of versions and versions_storage keys, as seed-publish assembles it.
    UAS = ["/Satoshi:29.4.1/Knots:20260508/", "/Satoshi:29.4.2/Knots:20260508/",
           "/Satoshi:29.5.0/Knots:20270101/", "/OracleKnots:29.5.0/OracleKnots:20270101/",
           "/Satoshi:29.5.2/Knots:20270101/"]
    NB = next_policy_block(POL, 973440, UAS, TAGS)
    check("next block id", NB["id"], "m180")
    check("next block activation", NB["activation"], 979920)
    check("next block end", NB["end"], 1005840)
    # scored at m180's own minimum (29.5.0), so 29.4.2 is NOT ready for it, the renamed fork
    # never is, and the unreleased 29.5.2 is left out although its number clears the minimum.
    check("next block enforcing", NB["enforcing_versions"], ["/Satoshi:29.5.0/Knots:20270101/"])
    check("next block has no min_version", "min_version" in NB, False)
    check("next block before any activation", next_policy_block(POL, 900000, UAS, TAGS)["id"], "m45")
    check("next block after the last", next_policy_block(POL, 979920, UAS, TAGS), None)
    check("current summary", policy_summary(current_policy(POL, 979919)),
          {"id": "m45", "name": "45d", "short": "45d"})
    check("summary of None", policy_summary(None), None)
    check("enforcing list sorted + filtered",
          enforcing_versions(UAS, _version_tuple("29.4.2"), TAGS),
          ["/Satoshi:29.4.2/Knots:20260508/", "/Satoshi:29.5.0/Knots:20270101/"])
    # --- tag <-> user-agent normalisation -------------------------------------------
    check("tag: three components", tag_tuple("v29.5.1.knots20260508"),
          (29, 5, 1, "20260508", None))
    check("tag: TWO components mean patch 0", tag_tuple("v29.5.knots20260508"),
          (29, 5, 0, "20260508", None))
    check("tag: rc", tag_tuple("v29.4.1.knots20260508rc5"), (29, 4, 1, "20260508", 5))
    check("tag: old release", tag_tuple("v27.1.knots20240621"), (27, 1, 0, "20240621", None))
    for _bad in ("v29.3.knots20260507-release-notes", "v0.19.0.1.knots20200104",
                 "v0.12.0rc5", "v0.14.0.knots20170227.rc2", "29.5.1.knots20260508",
                 "v29.5.1.knots2026050", "v29.5.1.knots20260508rc", "", None, 7,
                 "v29.5.1.knots20260508rc123", "v29.5.1.knots20260508 "):
        check("tag rejected %r" % (_bad,), tag_tuple(_bad), None)
    check("ua: 29.5.0 keys the two-component tag",
          ua_tuple("/Satoshi:29.5.0/Knots:20260508/"), (29, 5, 0, "20260508", None))
    check("ua: 29.5 and 29.5.0 agree",
          ua_tuple("/Satoshi:29.5/Knots:20260508/") == ua_tuple("/Satoshi:29.5.0/Knots:20260508/"),
          True)
    check("ua: comment ignored", ua_tuple("/Satoshi:29.5.1(vanity)/Knots:20260508/"),
          (29, 5, 1, "20260508", None))
    check("ua: trailing segments ignored",
          ua_tuple("/Satoshi:29.5.1/Knots:20260508/Plumb:18/"), (29, 5, 1, "20260508", None))
    check("ua: PATUM trailer ignored",
          ua_tuple("/Satoshi:29.5.1/Knots:20260508/PATUM:1.0.7(https://b.x:8443)/Crew/"),
          (29, 5, 1, "20260508", None))
    check("ua: rc", ua_tuple("/Satoshi:29.4.1/Knots:20260508rc4/"), (29, 4, 1, "20260508", 4))
    for _bad in ("/OracleKnots:29.5.1/OracleKnots:20260508/", "/Satoshi:29.5.1/",
                 "/Fake:1.0/Satoshi:29.5.1/Knots:20260508/", "/GrayersDad:11.16.2026=BLAKE2b/",
                 "/Satoshi:29.5.1/Knots:20260508.plumb15/", "", None, 7):
        check("ua not official-shaped %r" % (_bad,), ua_tuple(_bad), None)
    # the normaliser is what makes the two sides comparable at all
    check("tag and ua meet", ua_tuple("/Satoshi:29.5.0/Knots:20260508/") ==
          tag_tuple("v29.5.knots20260508"), True)

    # --- verification ---------------------------------------------------------------
    check("verified: real release", is_verified_knots("/Satoshi:29.4.2/Knots:20260508/", TAGS), True)
    check("verified: real release, Plumb trailer",
          is_verified_knots("/Satoshi:29.4.2/Knots:20260508/Plumb:6/", TAGS), True)
    check("NOT verified: unreleased patch",
          is_verified_knots("/Satoshi:29.5.2/Knots:20270101/", TAGS), False)
    check("NOT verified: wrong knots date",
          is_verified_knots("/Satoshi:29.4.2/Knots:20990101/", TAGS), False)
    check("NOT verified: rc that was never tagged",
          is_verified_knots("/Satoshi:29.4.2/Knots:20260508rc9/", TAGS), False)
    check("NOT verified: renamed fork",
          is_verified_knots("/OracleKnots:29.4.2/OracleKnots:20260508/", TAGS), False)
    check("empty tag set verifies nothing",
          is_verified_knots("/Satoshi:29.4.2/Knots:20260508/", frozenset()), False)
    # classify_enforcing: shape AND version AND tag. The version check alone is what the
    # 29.5.2 fork exploited.
    _m442 = _version_tuple("29.4.2")
    check("enforcing: real release", classify_enforcing("/Satoshi:29.4.3/Knots:20260508/", _m442, TAGS), True)
    check("enforcing: unreleased version is NOT enforcing",
          classify_enforcing("/Satoshi:29.5.2/Knots:20270101/", _m442, TAGS), False)
    check("enforcing: unreleased version, Plumb trailer",
          classify_enforcing("/Satoshi:29.5.2/Knots:20270101/Plumb:18/", _m442, TAGS), False)
    check("enforcing: below the minimum, real tag",
          classify_enforcing("/Satoshi:29.4.1/Knots:20260508/", _m442, TAGS), False)

    # --- verification is time-aware (first_seen) -----------------------------------
    # THE hole: a fork already broadcasts /Satoshi:29.5.2/Knots:20260508/. When a real
    # v29.5.2.knots20260508 is tagged at T, only samples at or after T may verify; the fork's
    # earlier history must stay unrecognised. rc tags behave the same.
    _T = 1_800_000_000
    TT = tags_from_first_seen({"v29.4.2.knots20260508": 0, "v29.5.1.knots20260508": 0,
                               "v29.5.2.knots20260508": _T,
                               "v29.5.3.knots20260508rc1": _T})
    _F = "/Satoshi:29.5.2/Knots:20260508/"
    _R = "/Satoshi:29.5.3/Knots:20260508rc1/"
    check("first_seen: KnownTags still answers `in`", tag_tuple("v29.5.2.knots20260508") in TT, True)
    check("first_seen: no ts -> existence only", is_verified_knots(_F, TT), True)
    check("first_seen: before T -> NOT verified", is_verified_knots(_F, TT, _T - 1), False)
    check("first_seen: at T -> verified", is_verified_knots(_F, TT, _T), True)
    check("first_seen: after T -> verified", is_verified_knots(_F, TT, _T + 3600), True)
    check("first_seen: Plumb wrapper before T -> NOT verified",
          is_verified_knots(_F[:-1] + "/Plumb:18/", TT, _T - 1), False)
    check("first_seen: rc before T -> NOT verified", is_verified_knots(_R, TT, _T - 1), False)
    check("first_seen: rc at T -> verified", is_verified_knots(_R, TT, _T), True)
    check("first_seen: historic tag (0) verified at any ts",
          is_verified_knots("/Satoshi:29.5.1/Knots:20260508/", TT, 1), True)
    check("first_seen: enforcing before T -> no", classify_enforcing(_F, _m442, TT, _T - 1), False)
    check("first_seen: enforcing at T -> yes", classify_enforcing(_F, _m442, TT, _T), True)
    check("first_seen: bucket before T -> pre", policy_bucket(_F, POL, TT, _T - 1), "pre")
    check("first_seen: bucket at T -> m180", policy_bucket(_F, POL, TT, _T), "m180")
    check("first_seen: enforcing list before T",
          enforcing_versions([_F, "/Satoshi:29.4.2/Knots:20260508/"], _m442, TT, _T - 1),
          ["/Satoshi:29.4.2/Knots:20260508/"])
    check("first_seen: next block before T leaves the fork out",
          next_policy_block(POL, 973440, [_F], TT, _T - 1)["enforcing_versions"], [])
    check("first_seen: knots_first_seen", knots_first_seen(_F, TT), _T)
    check("first_seen: knots_first_seen of a fork", knots_first_seen("/OracleKnots:1/", TT), None)
    check("first_seen: plain frozenset is trusted for all history",
          is_verified_knots("/Satoshi:29.4.2/Knots:20260508/", TAGS, 1), True)
    check("first_seen: two names for one tuple keep the earlier time",
          tags_from_first_seen({"v29.5.knots20260508": 50,
                                "v29.5.0.knots20260508": 7}).first_seen,
          {(29, 5, 0, "20260508", None): 7})

    # --- nodes that wore the version before it was released -----------------------------
    _P = PRERELEASE_PREFIX
    _G = "/Satoshi:29.4.2/Knots:20260508/"
    check("marks: absent -> the same object", set_aside_prerelease({_F: 3}, None), {_F: 3})
    check("marks: malformed -> unchanged", set_aside_prerelease({_F: 3}, [1]), {_F: 3})
    check("marks: part of a row set aside", set_aside_prerelease({_F: 3, _G: 2}, {_F: 1}),
          {_F: 2, _P + _F: 1, _G: 2})
    check("marks: a whole row set aside leaves no zero row",
          set_aside_prerelease({_F: 1}, {_F: 1}), {_P + _F: 1})
    check("marks: never more than the row has", set_aside_prerelease({_F: 2}, {_F: 9}),
          {_P + _F: 2})
    check("marks: negative and junk counts ignored",
          set_aside_prerelease({_F: 2}, {_F: -1, _G: "x"}), {_F: 2})
    check("marks: bucket dicts are summed",
          set_aside_prerelease({_F: 5}, {_F: {"archival": 1, "pruned": 2, "other": 0}}),
          {_F: 2, _P + _F: 3})
    check("marks: raw vanity keys land on the canonical row",
          set_aside_prerelease({_F: 5}, {"/Satoshi:29.5.2(a)/Knots:20260508/": 1,
                                         "/Satoshi:29.5.2(b)/Knots:20260508/": 1}),
          {_F: 3, _P + _F: 2})
    check("marks: a marked node never verifies", is_verified_knots(_P + _F, TT, _T), False)
    check("marks: a marked node never enforces", classify_enforcing(_P + _F, _m442, TT, _T), False)
    check("marks: a marked node buckets as pre", policy_bucket(_P + _F, POL, TT, _T), "pre")
    for _ua in (_F, _R, "/Satoshi:29.5/Knots:20260508/", "/Satoshi:29.5.0(x)/Knots:20260508/Plumb:1/"):
        check("tuple_tag_name round-trips %s" % _ua, tag_tuple(tuple_tag_name(ua_tuple(_ua))),
              ua_tuple(_ua))
    check("tuple_tag_name: 29.5 and 29.5.0 are one name",
          tuple_tag_name(ua_tuple("/Satoshi:29.5/Knots:20260508/")), "v29.5.0.knots20260508")
    check("tuple_tag_name: a version no tag can have",
          tuple_tag_name(ua_tuple("/Satoshi:9999.1.1/Knots:20260508/")), None)

    # --- loading the deployed list ----------------------------------------------------
    import tempfile as _tf

    def _tagfile(path, names, extra=None):
        obj = {"fetched": 1, "tags": names}
        if extra:
            obj.update(extra)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(obj, f)

    _d = _tf.mkdtemp()
    try:
        _cache = os.path.join(_d, "tags.json")
        _fb = os.path.join(_d, "fallback.json")
        _tagfile(_fb, ["v29.4.2.knots20260508", "v29.5.knots20260508", "not-a-tag"])
        check("fallback only (no cache)", load_known_tag_names(_cache, _fb),
              ["v29.4.2.knots20260508", "v29.5.knots20260508"])
        _tagfile(_cache, ["v29.5.1.knots20260508", "v29.4.2.knots20260508"])
        check("cache UNIONed with fallback", load_known_tag_names(_cache, _fb),
              ["v29.4.2.knots20260508", "v29.5.1.knots20260508", "v29.5.knots20260508"])
        check("tag_list_fetched reads the cache", tag_list_fetched(_cache), 1)
        _tagfile(_cache, [])
        check("tag_list_fetched: a cache with no tags proves nothing", tag_list_fetched(_cache), None)
        _tagfile(_cache, ["v29.5.knots20260508"], {"fetched": "now"})
        check("tag_list_fetched: bad time", tag_list_fetched(_cache), None)
        for _junk in ("{not json", "[]", '{"tags":"v29.5.knots20260508"}', '{"nope":1}'):
            with open(_cache, "w", encoding="utf-8", newline="\n") as f:
                f.write(_junk)
            check("junk cache falls back to the committed list (%s)" % _junk[:12],
                  load_known_tag_names(_cache, _fb),
                  ["v29.4.2.knots20260508", "v29.5.knots20260508"])
        os.remove(_cache)
        os.remove(_fb)
        check("tag_list_fetched: no cache", tag_list_fetched(_cache), None)
        expect_raises("no tag list at all fails closed",
                      lambda: load_known_tag_names(_cache, _fb))
        _tagfile(_fb, [])
        expect_raises("empty tag list fails closed", lambda: load_known_tag_names(_cache, _fb))
        # first_seen loading: a file without the map is historic (0 for every name); a map
        # value is taken as is; the fallback list always contributes 0 and the MIN wins; a
        # name missing from a present map gets the file's `fetched`, never something earlier.
        _tagfile(_fb, ["v29.4.2.knots20260508"])
        _tagfile(_cache, ["v29.4.2.knots20260508", "v29.5.1.knots20260508"])
        check("legacy cache (no first_seen) -> all 0", load_known_tag_first_seen(_cache, _fb),
              {"v29.4.2.knots20260508": 0, "v29.5.1.knots20260508": 0})
        _tagfile(_cache, ["v29.4.2.knots20260508", "v29.5.1.knots20260508",
                          "v29.5.2.knots20260508", "v29.6.knots20270101"],
                 {"fetched": 900, "first_seen": {"v29.4.2.knots20260508": 500,
                                                 "v29.5.1.knots20260508": 0,
                                                 "v29.5.2.knots20260508": 777,
                                                 "v29.6.knots20270101": True}})
        check("first_seen read, fallback's 0 wins the min, bad entry -> fetched",
              load_known_tag_first_seen(_cache, _fb),
              {"v29.4.2.knots20260508": 0, "v29.5.1.knots20260508": 0,
               "v29.5.2.knots20260508": 777, "v29.6.knots20270101": 900})
        check("names unchanged by first_seen", load_known_tag_names(_cache, _fb),
              ["v29.4.2.knots20260508", "v29.5.1.knots20260508",
               "v29.5.2.knots20260508", "v29.6.knots20270101"])
        _kt = load_known_tags(_cache, _fb)
        check("load_known_tags carries first_seen",
              is_verified_knots("/Satoshi:29.5.2/Knots:20260508/", _kt, 776), False)
        check("...and verifies from that time on",
              is_verified_knots("/Satoshi:29.5.2/Knots:20260508/", _kt, 777), True)
    finally:
        import shutil as _sh
        _sh.rmtree(_d)
    # The list that actually ships beside this module, i.e. what the seed host will use.
    _live = load_known_tag_names()
    check("shipped list has the current release", "v29.5.1.knots20260508" in _live, True)
    check("shipped list has the two-component tag", "v29.5.knots20260508" in _live, True)
    check("shipped list has no 29.5.2", any(n.startswith("v29.5.2.") for n in _live), False)
    check("shipped list parses to tuples", len(load_known_tags()), len(_live))
    check("29.5.1 verified against the shipped list",
          is_verified_knots("/Satoshi:29.5.1/Knots:20260508/"), True)
    check("29.5.0 (tag v29.5) verified against the shipped list",
          is_verified_knots("/Satoshi:29.5.0/Knots:20260508/"), True)
    check("THE BUG: 29.5.2 is not verified against the shipped list",
          is_verified_knots("/Satoshi:29.5.2/Knots:20260508/"), False)
    check("THE BUG: 29.5.2 is not enforcing against the shipped list",
          classify_enforcing("/Satoshi:29.5.2/Knots:20260508/", _version_tuple("29.4.2")), False)
    # The other direction: the 29.4.3 candidates were cut in knots-dev/bitcoin and exist in no
    # other repository. A bitcoinknots-only list would un-verify real builds that ran on up to
    # 44 nodes, which is the same damage as inventing a release.
    for _rc in range(1, 6):
        check("29.4.3rc%d (cut in knots-dev) verified against the shipped list" % _rc,
              is_verified_knots("/Satoshi:29.4.3/Knots:20260508rc%d/" % _rc), True)
    check("29.4.3rc6, which was never cut, is not verified",
          is_verified_knots("/Satoshi:29.4.3/Knots:20260508rc6/"), False)
    check("the shipped list records both repositories",
          sorted(json.load(open(DEFAULT_TAGS_FILE)).get("sources") or {}),
          ["bitcoinknots/bitcoin", "knots-dev/bitcoin"])

    # validation failures
    expect_raises("empty list", lambda: parse_policies("[]"))
    expect_raises("not a list", lambda: parse_policies('{"id":"x"}'))
    expect_raises("out of order", lambda: parse_policies(
        '[{"id":"b","name":"b","short":"b","activation":979920,"end":1005840,"enforcing_min_version":"29.5.0"},'
        '{"id":"a","name":"a","short":"a","activation":973440,"end":979920,"enforcing_min_version":"29.4.2"}]'))
    expect_raises("bad version", lambda: parse_policies(
        '[{"id":"a","name":"a","short":"a","activation":973440,"end":979920,"enforcing_min_version":"29.x"}]'))
    expect_raises("end<=activation", lambda: parse_policies(
        '[{"id":"a","name":"a","short":"a","activation":979920,"end":979920,"enforcing_min_version":"29.4.2"}]'))
    _base = '{"id":"a","name":"a","short":"a","activation":973440,"end":979920,"enforcing_min_version":"29.4.2"}'
    expect_raises("duplicate id", lambda: parse_policies('[%s,%s]' % (_base,
        '{"id":"a","name":"b","short":"b","activation":979920,"end":985000,"enforcing_min_version":"29.5.0"}')))
    expect_raises("id 'pre' reserved", lambda: parse_policies(
        '[{"id":"pre","name":"a","short":"a","activation":973440,"end":979920,"enforcing_min_version":"29.4.2"}]'))
    expect_raises("overlapping epochs", lambda: parse_policies('[%s,%s]' % (_base,
        '{"id":"b","name":"b","short":"b","activation":979000,"end":985000,"enforcing_min_version":"29.5.0"}')))
    expect_raises("non-monotonic min version", lambda: parse_policies('[%s,%s]' % (_base,
        '{"id":"b","name":"b","short":"b","activation":979920,"end":985000,"enforcing_min_version":"29.4.1"}')))
    expect_raises("numeric (unquoted) version", lambda: parse_policies(
        '[{"id":"a","name":"a","short":"a","activation":973440,"end":979920,"enforcing_min_version":29.40}]'))
    expect_raises("float activation", lambda: parse_policies(
        '[{"id":"a","name":"a","short":"a","activation":973440.5,"end":979920,"enforcing_min_version":"29.4.2"}]'))
    # optional end_time: absent -> None, present -> carried through to next_policy
    check("end_time absent", parse_policies('[%s]' % _base)[0]["end_time"], None)
    _timed = parse_policies('[%s,%s]' % (_base,
        '{"id":"b","name":"b","short":"b","activation":979920,"end":1050000,"end_time":1819756800,'
        '"enforcing_min_version":"29.5.0"}'))
    check("end_time parsed", _timed[1]["end_time"], 1819756800)
    check("end_time in next_policy",
          next_policy_block(_timed, 975000, [], TAGS)["end_time"], 1819756800)
    check("no end_time key when absent",
          "end_time" in next_policy_block(_timed, 970000, [], TAGS), False)
    expect_raises("string end_time", lambda: parse_policies(
        '[{"id":"a","name":"a","short":"a","activation":973440,"end":979920,"end_time":"2027",'
        '"enforcing_min_version":"29.4.2"}]'))
    expect_raises("bool end_time", lambda: parse_policies(
        '[{"id":"a","name":"a","short":"a","activation":973440,"end":979920,"end_time":true,'
        '"enforcing_min_version":"29.4.2"}]'))

    print("\n%s" % ("ALL PASS" if not failed else "%d FAILED" % failed))
    return 1 if failed else 0


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(_run_self_test())
    print("usage: policy_model.py --self-test", file=sys.stderr)
    sys.exit(2)
