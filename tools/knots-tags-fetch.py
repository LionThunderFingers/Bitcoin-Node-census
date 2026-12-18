#!/usr/bin/env python3
"""Fetch the release tag names of the two Knots repositories into a small cache.

policy_model.py needs this list to tell an official Knots build from a fork wearing an
official-looking version number: one node advertising /Satoshi:29.5.2/Knots:20260508/, a
version Knots has never released, used to mint a release row, a release marker, a
spam-share era and an "enforcing" verdict. The shape of a user agent is necessary but not
sufficient; a real tag is what makes it sufficient.

TWO repositories, unioned, because Knots cuts releases in both:
  bitcoinknots/bitcoin  -- the finals and most release candidates;
  knots-dev/bitcoin     -- where the release engineer cuts some candidates. The 29.4.3 rcs
                           live ONLY here: bitcoinknots/bitcoin has v29.4.3.knots20260508 and
                           no rc tag for it at all, so a bitcoinknots-only list would have
                           classified 29.4.3rc1..rc5 -- real builds, up to 44 nodes at once --
                           as unrecognised versions. That is the same damage as inventing a
                           release, in the other direction.
A tag in EITHER repository counts. The strict name filter still applies to both, so
knots-dev's v29.3.knots20260508.lts / v29.3.knots20260717.lts are dropped: no node reports
an .lts suffix in a user agent, and a loose pattern is the hole this check exists to close.

Runs unprivileged (system user census-tags) and writes only its cache file. Nothing but tag
NAMES is kept, and only names matching ^v<1-3>.<1-3>[.<1-3>].knots<8 digits>[rc<1-2>]$ -- no
text from the API reaches the cache. Unauthenticated: 4 requests an hour against a 60/hour
limit, and the tag list of a public repository needs no credentials.

Cache layout:
  CACHE  {"fetched": <unix>, "tags": [sorted union],
          "sources": {"<owner>/<repo>": [sorted names], ...},
          "first_seen": {"<tag>": <unix>, ...}}
`tags` is the union; `sources` is there so a human can see which repository a tag came from
without re-querying GitHub. `first_seen` (additive) is when this fetcher first saw each tag,
and policy_model only verifies a user agent in samples taken at or after it: without it, a
fork already broadcasting /Satoshi:29.5.2/Knots:20260508/ would retroactively verify over its
whole history the day a real v29.5.2.knots20260508 is tagged. Rules:
  - a tag already in the cache keeps its first_seen EXACTLY, run after run;
  - a tag new in this run gets this run's time;
  - migration: a cache written before first_seen existed has every one of its tags set to 0
    ("trusted for all history" -- they were all historic when this was introduced); tags new
    in that same run still get this run's time;
  - a cached tag missing from a present map (a hand edit) gets the cache's `fetched` time,
    which is what policy_model assumes for it too.

Exit 0 on success, 1 on ANY failure -- network, HTTP error, rate limit, a redirect, a bad
shape, a repository that yields no valid tag, or a union that is MISSING a tag the cache
already holds. All-or-nothing across BOTH repositories: if either one fails, nothing is
written. The cache is left untouched in every one of those cases, and policy_model falls back
to (in fact unions with) the committed tools/knots-tags.default.json, so a fetch outage can
never silently un-verify a release that used to verify.

Run: `python3 knots-tags-fetch.py [--cache FILE]` (default /var/lib/census-knots-tags/tags.json,
overridden by $KNOTS_TAGS_CACHE, which is the same variable policy_model reads).
Test: `python3 knots-tags-fetch.py --self-test`.
"""
import json
import os
import re
import sys
import time
import urllib.request

REPOS = ("bitcoinknots/bitcoin", "knots-dev/bitcoin")
API_HOST = "https://api.github.com"
MAX_PAGES = 10            # 100 tags a page; the bigger repo has ~225, so this is ~4x headroom
MAX_BYTES = 2 * 1024 * 1024
TIMEOUT = 20
SPACING = 1.0
# Generic, and deliberately carries no personal information. GitHub asks automated clients
# to identify themselves; this names the job, not the operator.
USER_AGENT = "census-knots-tags-fetch"
DEFAULT_CACHE = "/var/lib/census-knots-tags/tags.json"
# The SAME pattern policy_model.KNOTS_TAG_NAME uses. Kept as a literal here rather than
# imported because this script runs as its own unprivileged user with nothing but the stdlib
# on its path; the two are checked against each other in --self-test when policy_model is
# importable.
TAG_NAME = re.compile(r"^v\d{1,3}\.\d{1,3}(\.\d{1,3})?\.knots\d{8}(rc\d{1,2})?$")
_LINK_NEXT = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
# GitHub's own Link header does NOT echo the path you asked for: page 2 of
# /repos/bitcoinknots/bitcoin/tags comes back as /repositories/52518296/tags?..., the
# numeric-id form. Both forms are accepted and nothing else is, so a doctored Link cannot walk
# this fetcher onto another host or another endpoint. The numeric id is not pinned because it
# is not in this file's input; the strict name filter and the never-shrink rule are what bound
# the damage if GitHub ever pointed it elsewhere.
_NUMERIC_TAGS = r"repositories/\d{1,12}/tags"


def tags_url(repo):
    return "%s/repos/%s/tags" % (API_HOST, repo)


def first_url(repo):
    return tags_url(repo) + "?per_page=100"


def allowed_url(url, repo):
    """Is `url` the tags endpoint of `repo` (either path form GitHub uses)?"""
    pat = r"^%s/(?:repos/%s|%s)(?:\?|$)" % (re.escape(API_HOST), re.escape(repo) + "/tags",
                                            _NUMERIC_TAGS)
    return re.match(pat, url or "") is not None


def valid_tag_names(payload):
    """Sorted, de-duplicated release tag names from one /tags page. ValueError on a shape the
    API does not promise, so schema drift fails the run instead of emptying the cache."""
    if not isinstance(payload, list):
        raise ValueError("tags page is not a JSON array")
    if len(payload) > 100:
        raise ValueError("tags page has %d entries, more than per_page" % len(payload))
    out = set()
    for item in payload:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError("tag entry has no string name")
        if TAG_NAME.match(item["name"]):
            out.add(item["name"])
    return sorted(out)


def next_url(link_header, repo):
    """The rel=next URL from a Link header, or None. Refuses anything that is not the tags
    endpoint of `repo` (see allowed_url)."""
    if not isinstance(link_header, str) or not link_header:
        return None
    m = _LINK_NEXT.search(link_header)
    if not m:
        return None
    url = m.group(1)
    if not allowed_url(url, repo):
        raise ValueError("refusing rel=next outside the %s tags endpoint: %.200s" % (repo, url))
    return url


def _load(raw):
    if not isinstance(raw, (bytes, bytearray)):
        raise ValueError("response is not bytes")
    if len(raw) > MAX_BYTES:
        raise ValueError("response too large")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise ValueError("not JSON: %s" % type(e).__name__)


def _valid_ts(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def read_cached_first_seen(path):
    """{valid tag name already in the cache: first_seen}, or {} when there is no usable
    cache. A cache without a "first_seen" key (written before it existed) gives 0 for every
    name -- the migration rule; a name missing from a present map gives the cache's
    `fetched` time (else 0). Never raises: a corrupt cache must not stop a good fetch from
    replacing it."""
    try:
        with open(path, "rb") as f:
            d = json.loads(f.read(MAX_BYTES).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return {}
    if not isinstance(d, dict) or not isinstance(d.get("tags"), list):
        return {}
    names = [n for n in d["tags"] if isinstance(n, str) and TAG_NAME.match(n)]
    if "first_seen" not in d:
        return {n: 0 for n in names}
    fs = d["first_seen"] if isinstance(d["first_seen"], dict) else {}
    fallback = d.get("fetched") if _valid_ts(d.get("fetched")) else 0
    return {n: (fs[n] if _valid_ts(fs.get(n)) else fallback) for n in names}


def read_cached_names(path):
    """The valid tag names already in the cache, or [] when there is no usable cache. Never
    raises: a corrupt cache must not stop a good fetch from replacing it."""
    return list(read_cached_first_seen(path))


def _write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, separators=(",", ":"))
        f.write("\n")
    os.replace(tmp, path)


def run(cache_path, opener, now, sleep):
    try:
        return _run(cache_path, opener, now, sleep)
    except Exception as e:  # any failure: leave the cache alone, report once
        print("knots-tags-fetch: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 1


def _fetch_repo(repo, opener, sleep, spaced):
    """Every valid tag name in one repository, following rel=next. `spaced` is a one-element
    list used as a counter so requests stay spaced ACROSS repositories too, not just within
    one: the rate limit is per client, not per repository."""
    names = set()
    url = first_url(repo)
    pages = 0
    while url:
        if spaced[0]:
            sleep(SPACING)
        spaced[0] += 1
        raw, link = opener(url)
        pages += 1
        names.update(valid_tag_names(_load(raw)))
        url = next_url(link, repo)
        if url and pages >= MAX_PAGES:
            raise ValueError("more than %d pages of tags in %s; refusing to keep paging"
                             % (MAX_PAGES, repo))
    if not names:
        # Per repository, not just on the union: a repository that has been renamed, emptied
        # or had its tags pulled is a fault worth failing on even if the other one still
        # answers. The never-shrink rule below would catch it anyway, but only once the cache
        # had already seen those tags; this catches it on a fresh cache too.
        raise ValueError("no valid release tags in %d page(s) of %s" % (pages, repo))
    return sorted(names)


def _run(cache_path, opener, now, sleep):
    parent = os.path.dirname(cache_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    # All or nothing across both repositories: a raise here reaches run(), which exits 1 and
    # leaves the cache untouched. Nothing is written until every repository has answered.
    spaced = [0]
    sources = {}
    for repo in REPOS:
        sources[repo] = _fetch_repo(repo, opener, sleep, spaced)
    names = set()
    for got in sources.values():
        names.update(got)
    # The union must never shrink. A tag can be deleted upstream, but a release that was real
    # yesterday is still real today, and dropping it here would move nodes out of
    # "enforcing", out of releases.json and out of the spam-share eras -- the exact damage
    # this whole mechanism exists to prevent, just in the other direction. A genuine deletion
    # is handled by the operator editing knots-tags.default.json, not by a silent shrink.
    # Every vanished name is listed so the journal alone says which tag was pulled.
    cached = read_cached_first_seen(cache_path)
    missing = sorted(set(cached) - names)
    if missing:
        raise ValueError("the fetched list is missing %d tag(s) the cache already holds: %s "
                         "(searched %s); keeping the cache"
                         % (len(missing), ", ".join(missing), ", ".join(REPOS)))
    # first_seen: a cached tag keeps its value exactly (read_cached_first_seen already turned
    # a pre-first_seen cache into 0s); only a tag this cache has never held gets `now`.
    first_seen = {n: cached[n] if n in cached else int(now) for n in sorted(names)}
    _write(cache_path, {"fetched": int(now), "tags": sorted(names), "sources": sources,
                        "first_seen": first_seen})
    return 0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect so no request ever leaves the tags endpoint."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("refusing redirect (%s) to %s" % (code, newurl[:200]))


_OPENER = urllib.request.build_opener(_NoRedirect)


def _urlopen(url):
    if not any(allowed_url(url, r) for r in REPOS):
        raise ValueError("refusing URL outside the tags endpoints: %.200s" % url)
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        data = resp.read(MAX_BYTES + 1)
        link = resp.headers.get("Link") or ""
    if len(data) > MAX_BYTES:
        raise ValueError("response too large")
    return data, link


# ---------------------------------------------------------------- self-test

def _run_self_test():
    import tempfile
    failures = []

    def check(name, cond):
        print(("ok   " if cond else "FAIL ") + name)
        if not cond:
            failures.append(name)

    def page(names, nxt=None):
        return (json.dumps([{"name": n, "commit": {"sha": "0" * 40}, "zipball_url": "x"}
                            for n in names]).encode(),
                '<%s>; rel="next"' % nxt if nxt else "")

    def make_opener(table, log=None):
        def opener(url):
            if log is not None:
                log.append(url)
            r = table[url]
            if isinstance(r, Exception):
                raise r
            return r
        return opener

    R1, R2 = REPOS
    F1, F2 = first_url(R1), first_url(R2)
    # The numeric-id form is what GitHub really sends back in Link; the named form is what
    # this script asks for. Both must be followed.
    P2 = "https://api.github.com/repositories/52518296/tags?per_page=100&page=2"
    P3 = tags_url(R1) + "?per_page=100&page=3"
    REAL = ["v29.5.1.knots20260508", "v29.5.1.knots20260508rc1", "v29.5.knots20260508",
            "v29.4.3.knots20260508", "v27.1.knots20240621"]
    # What the second repository really carries: the 29.4.3 candidates, which exist nowhere
    # else, next to .lts names the strict filter has to drop.
    DEV = ["v29.4.3.knots20260508rc1", "v29.4.3.knots20260508rc5"]
    DEV_JUNK = ["v29.3.knots20260508.lts", "v29.3.knots20260717.lts"]
    BOTH = sorted(set(REAL) | set(DEV))
    JUNK = ["v29.3.knots20260507-release-notes", "v0.19.0.1.knots20200104", "v0.12.0rc5",
            "v0.14.0.knots20170227.rc2", "main", "v29.5.1.knots20260508rc123"]

    def two_repos(first=None, second=None):
        """The ordinary table: both repositories answer on one page each."""
        return {F1: first if first is not None else page(REAL + JUNK, None),
                F2: second if second is not None else page(DEV + DEV_JUNK, None)}

    def test_name_filter():
        check("real tags kept", valid_tag_names([{"name": n} for n in REAL]) == sorted(REAL))
        check("junk tags dropped", valid_tag_names([{"name": n} for n in JUNK]) == [])
        check("knots-dev's own real rc tags kept",
              valid_tag_names([{"name": n} for n in DEV]) == sorted(DEV))
        check("knots-dev's .lts tags dropped",
              valid_tag_names([{"name": n} for n in DEV_JUNK]) == [])
        check("two-component tag kept",
              valid_tag_names([{"name": "v29.5.knots20260508"}]) == ["v29.5.knots20260508"])
        check("duplicates collapse",
              valid_tag_names([{"name": "v29.5.knots20260508"}] * 3) == ["v29.5.knots20260508"])
        for bad in ([{"name": 7}], ["v29.5.knots20260508"], {"name": "x"}, [{}], [None]):
            check("rejects shape %.30r" % (bad,), _raises(lambda b=bad: valid_tag_names(b)))
        check("over per_page rejected",
              _raises(lambda: valid_tag_names([{"name": "v29.5.knots20260508"}] * 101)))
        # the pattern must be the one policy_model scores against, or the two drift apart
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import policy_model
            # Same ACCEPTED SET, not the same pattern text: policy_model's copy carries
            # capture groups so it can normalise, this one only has to accept or reject.
            corpus = REAL + JUNK + [
                "v29.5.1.knots20260508rc99", "v29.5.1.knots20260508rc100",
                "v299.999.999.knots99999999", "v1.2.3.4.knots20260508",
                "v29.5.knots2026050", "v29.5.knots202605080", "V29.5.knots20260508",
                "v29.5.knots20260508rc", "v29.5.knots20260508 ", " v29.5.knots20260508",
                "v29.5.knots20260508\n", "xv29.5.knots20260508", "v.5.knots20260508",
            ]
            check("same accepted set as policy_model's pattern",
                  all(bool(TAG_NAME.match(n)) ==
                      (policy_model.tag_tuple(n) is not None) for n in corpus))
            check("every kept name parses to a tuple there",
                  all(policy_model.tag_tuple(n) is not None for n in REAL))
            check("every dropped name is rejected there",
                  all(policy_model.tag_tuple(n) is None for n in JUNK))
        except ImportError:
            print("skip  policy_model not importable from here")

    def test_link_header():
        check("rel=next followed (numeric-id form, as GitHub really sends it)",
              next_url('<%s>; rel="next", <x>; rel="last"' % P2, R1) == P2)
        check("rel=next followed (named form)",
              next_url('<%s>; rel="next"' % P3, R1) == P3)
        check("numeric-id form accepted for the second repo too",
              next_url('<%s>; rel="next"' % P2, R2) == P2)
        check("no Link header", next_url("", R1) is None)
        check("no next rel", next_url('<%s>; rel="prev"' % P2, R1) is None)
        check("None header", next_url(None, R1) is None)
        check("off-site next refused",
              _raises(lambda: next_url('<https://evil.example/tags?x=1>; rel="next"', R1)))
        check("same host, other path refused",
              _raises(lambda: next_url('<https://api.github.com/user>; rel="next"', R1)))
        check("another repo by name refused", _raises(
            lambda: next_url('<https://api.github.com/repos/bitcoin/bitcoin/tags?x>; rel="next"',
                             R1)))
        # crossing between the two Knots repositories is refused as well: each page walk stays
        # in the repository it started in, so `sources` cannot silently mix them up
        check("the other Knots repo by name refused", _raises(
            lambda: next_url('<%s?x>; rel="next"' % tags_url(R2), R1)))
        check("http (not https) refused", _raises(
            lambda: next_url('<http://api.github.com/repositories/1/tags?x>; rel="next"', R1)))
        check("lookalike host refused", _raises(
            lambda: next_url('<https://api.github.com.evil.example/repositories/1/tags?x>; rel="next"',
                             R1)))

    def test_happy_path():
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "tags.json")
            log, sl = [], []
            t = two_repos(first=page(REAL[:2] + JUNK, P2))
            t[P2] = page(REAL[2:], None)
            rc = run(c, make_opener(t, log), 1234, sl.append)
            got = json.load(open(c))
            check("two repos, three pages ok", rc == 0)
            check("every page requested, first repo first", log == [F1, P2, F2])
            check("spaced between every request, across repos too",
                  sl == [SPACING, SPACING])
            check("cache shape", sorted(got) == ["fetched", "first_seen", "sources", "tags"]
                  and got["fetched"] == 1234)
            check("fresh cache: every tag first seen now",
                  got["first_seen"] == {n: 1234 for n in BOTH})
            check("tags is the sorted, filtered UNION", got["tags"] == BOTH)
            check("sources keyed by repo", sorted(got["sources"]) == sorted(REPOS))
            check("sources record each repo's own names",
                  got["sources"][R1] == sorted(REAL) and got["sources"][R2] == sorted(DEV))
            check("the .lts names are filtered out of the second repo",
                  not any(n.endswith(".lts") for n in got["tags"]))
            check("the 29.4.3 rcs, which only knots-dev has, are in the union",
                  set(DEV) <= set(got["tags"]))
            check("no tmp file left", os.listdir(d) == ["tags.json"])
            check("trailing newline", open(c, "rb").read().endswith(b"}\n"))
            # a second run with the same list is fine and just restamps
            rc = run(c, make_opener(t), 9999, lambda s: None)
            check("rerun ok", rc == 0 and json.load(open(c))["fetched"] == 9999)
            # a NEW tag appearing is the normal growth case, in either repo
            t2 = dict(t)
            t2[P2] = page(REAL[2:] + ["v29.6.knots20270101"], None)
            check("new tag in the first repo accepted",
                  run(c, make_opener(t2), 10000, lambda s: None) == 0
                  and "v29.6.knots20270101" in json.load(open(c))["tags"])
            t3 = dict(t2)
            t3[F2] = page(DEV + ["v29.6.knots20270101rc1"], None)
            got3 = (run(c, make_opener(t3), 10001, lambda s: None),
                    json.load(open(c)))
            check("new tag in the second repo accepted",
                  got3[0] == 0 and "v29.6.knots20270101rc1" in got3[1]["tags"]
                  and "v29.6.knots20270101rc1" in got3[1]["sources"][R2])
            # the same tag in both repos appears once in the union, in both sources
            t4 = two_repos(second=page(DEV + ["v29.5.knots20260508"], None))
            run(c + ".dup", make_opener(t4), 1, lambda s: None)
            dup = json.load(open(c + ".dup"))
            check("a tag in both repos is listed once",
                  dup["tags"].count("v29.5.knots20260508") == 1
                  and "v29.5.knots20260508" in dup["sources"][R1]
                  and "v29.5.knots20260508" in dup["sources"][R2])
            check("cache dir created when absent",
                  run(os.path.join(d, "sub", "dir", "tags.json"),
                      make_opener(t), 1, lambda s: None) == 0)

    def test_failures_leave_cache():
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "tags.json")
            check("seed ok", run(c, make_opener(two_repos()), 1, lambda s: None) == 0)
            before = open(c, "rb").read()

            def still_untouched(label, table):
                rc = run(c, make_opener(table), 2, lambda s: None)
                check("%s -> exit 1, cache identical" % label,
                      rc == 1 and open(c, "rb").read() == before
                      and os.listdir(d) == ["tags.json"])

            # Each fault, once per repository: either one failing must abort the whole run.
            for who, key in ((R1, F1), (R2, F2)):
                def t(resp, k=key):
                    return two_repos(**{"first" if k == F1 else "second": resp})
                still_untouched("network error in %s" % who, t(TimeoutError("t")))
                still_untouched("HTML instead of JSON in %s" % who, t((b"<html>", "")))
                still_untouched("rate-limit body from %s" % who,
                                t((b'{"message":"API rate limit exceeded"}', "")))
                still_untouched("oversize from %s" % who, t((b"x" * (MAX_BYTES + 1), "")))
                still_untouched("entry without a name in %s" % who, t((b'[{"commit":{}}]', "")))
                still_untouched("no valid tags at all in %s" % who, t(page(JUNK, None)))
                still_untouched("empty list from %s" % who, t(page([], None)))
                still_untouched("off-site rel=next from %s" % who,
                                t(page(REAL, "https://evil.example/tags?x=1")))
            # only .lts names in the second repo is "no valid tags", not an empty success
            still_untouched("second repo has nothing but .lts tags",
                            two_repos(second=page(DEV_JUNK, None)))
            # the second repo is never even reached if the first one dies, and vice versa
            still_untouched("first repo missing entirely", {F2: page(DEV, None)})
            still_untouched("second repo missing entirely", {F1: page(REAL, None)})
            def paged(p2):
                tbl = two_repos(first=page(REAL, P2))
                tbl[P2] = p2
                return tbl

            still_untouched("second page fails", paged(TimeoutError("t")))
            still_untouched("second page is junk", paged((b"<html>", "")))
            # THE shrink guard, on the UNION: a tag the cache holds is gone from both repos
            still_untouched("union shrank (one tag gone)",
                            two_repos(first=page([n for n in REAL
                                                  if n != "v27.1.knots20240621"], None)))
            still_untouched("union shrank (an rc only knots-dev had is gone)",
                            two_repos(second=page(DEV[:1] + DEV_JUNK, None)))
            still_untouched("union shrank (everything but one)",
                            two_repos(first=page(REAL[:1], None)))
            # a page loop: next always points at itself
            still_untouched("paging cap", paged(page(REAL, P2)))
            # growth plus a shrink in the same run is still a shrink
            still_untouched("new tag does not excuse a missing one",
                            two_repos(first=page([n for n in REAL
                                                  if n != "v27.1.knots20240621"]
                                                 + ["v29.6.knots20270101"], None)))
            # a tag moving from one repo to the other is NOT a shrink: the union is what counts
            check("a tag moving between repos is fine",
                  run(c, make_opener(two_repos(
                      first=page([n for n in REAL if n != "v29.4.3.knots20260508"], None),
                      second=page(DEV + ["v29.4.3.knots20260508"], None))),
                      3, lambda s: None) == 0)
            moved = json.load(open(c))
            check("...and the move is visible in sources",
                  "v29.4.3.knots20260508" in moved["sources"][R2]
                  and "v29.4.3.knots20260508" not in moved["sources"][R1]
                  and "v29.4.3.knots20260508" in moved["tags"])

    def test_shrink_message_names_the_tags():
        """A pulled tag has to be diagnosable from the journal line alone."""
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "tags.json")
            run(c, make_opener(two_repos()), 1, lambda s: None)
            gone = ["v27.1.knots20240621", "v29.4.3.knots20260508rc5"]
            try:
                _run(c, make_opener(two_repos(
                    first=page([n for n in REAL if n not in gone], None),
                    second=page([n for n in DEV if n not in gone], None))),
                    2, lambda s: None)
                check("shrink raises", False)
            except ValueError as e:
                msg = str(e)
                check("shrink raises", True)
                check("the message names every vanished tag",
                      all(g in msg for g in gone) and "2 tag(s)" in msg)
                check("the message names the repositories searched",
                      all(r in msg for r in REPOS))

    def test_corrupt_cache_is_replaced():
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "tags.json")
            for junk in (b"{not json", b"[]", b'{"tags":"v29.5.knots20260508"}', b"",
                         b'{"tags":["v29.5.knots20260508"],"sources":"nope"}'):
                with open(c, "wb") as f:
                    f.write(junk)
                rc = run(c, make_opener(two_repos()), 5, lambda s: None)
                check("corrupt cache is replaced by a good fetch (%.10r)" % junk,
                      rc == 0 and json.load(open(c))["tags"] == BOTH)
            for junk in (b"{not json", b"[]", b'{"tags":"v29.5.knots20260508"}', b""):
                with open(c, "wb") as f:
                    f.write(junk)
                check("unreadable cache names -> [] (%.10r)" % junk, read_cached_names(c) == [])
            # a cache written by the OLD, single-repo version has no `sources`; it must still
            # be read for the shrink check, because `tags` is the field everything reads
            with open(c, "wb") as f:
                f.write(json.dumps({"fetched": 1, "tags": sorted(REAL)}).encode())
            check("a pre-sources cache is still read", read_cached_names(c) == sorted(REAL))
            check("...and a fetch that keeps those tags upgrades it in place",
                  run(c, make_opener(two_repos()), 6, lambda s: None) == 0
                  and json.load(open(c))["sources"][R2] == sorted(DEV))
            check("missing cache names -> []",
                  read_cached_names(os.path.join(d, "nope.json")) == [])

    def test_no_redirects():
        h = _NoRedirect()
        check("redirect handler raises",
              _raises(lambda: h.redirect_request(urllib.request.Request(F1),
                                                 None, 302, "Found", {}, "http://evil.example/x")))
        check("urlopen refuses a URL outside the endpoints",
              _raises(lambda: _urlopen("https://api.github.com/user")))
        check("urlopen refuses another repo", _raises(
            lambda: _urlopen("https://api.github.com/repos/bitcoin/bitcoin/tags?per_page=100")))
        check("urlopen accepts both repos' first pages",
              all(any(allowed_url(first_url(r), q) for q in REPOS) for r in REPOS))

    def test_first_seen():
        """Per-tag first-seen times: migration, preservation, new tags, failures."""
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "tags.json")
            # MIGRATION: a cache written before first_seen existed (the live one). Every tag
            # it holds is historic -> 0; a tag new in the same run gets that run's time.
            OLD = sorted(set(REAL) | set(DEV))
            with open(c, "w") as f:
                json.dump({"fetched": 50, "tags": OLD, "sources": {}}, f)
            t = two_repos(second=page(DEV + ["v29.5.2.knots20260508"], None))
            check("migration run ok", run(c, make_opener(t), 1000, lambda s: None) == 0)
            fs = json.load(open(c))["first_seen"]
            check("migration: every tag already cached -> 0",
                  all(fs[n] == 0 for n in OLD))
            check("migration: a tag new in the same run -> now",
                  fs["v29.5.2.knots20260508"] == 1000)
            check("migration: map covers exactly the tags",
                  sorted(fs) == json.load(open(c))["tags"])
            # PRESERVATION: rerun later with the same list -> identical map, new fetched
            check("rerun ok", run(c, make_opener(t), 2000, lambda s: None) == 0)
            got = json.load(open(c))
            check("rerun: first_seen preserved exactly", got["first_seen"] == fs
                  and got["fetched"] == 2000)
            # a later new tag (here an rc) gets the later time; nothing else moves
            t2 = two_repos(second=page(DEV + ["v29.5.2.knots20260508",
                                              "v29.5.3.knots20260508rc1"], None))
            check("growth run ok", run(c, make_opener(t2), 3000, lambda s: None) == 0)
            fs2 = json.load(open(c))["first_seen"]
            check("new rc tag -> its own run's time", fs2["v29.5.3.knots20260508rc1"] == 3000)
            check("growth: every older value unchanged",
                  all(fs2[n] == v for n, v in fs.items()))
            # a tag moving between repos keeps its first_seen (the union is what counts)
            t3 = two_repos(first=page([n for n in REAL if n != "v29.5.1.knots20260508"], None),
                           second=page(DEV + ["v29.5.2.knots20260508",
                                              "v29.5.3.knots20260508rc1",
                                              "v29.5.1.knots20260508"], None))
            check("move run ok", run(c, make_opener(t3), 4000, lambda s: None) == 0)
            check("a tag moving between repos keeps first_seen",
                  json.load(open(c))["first_seen"] == fs2)
            # FAILURE leaves the map untouched like everything else (all-or-nothing)
            before = open(c, "rb").read()
            check("failed run -> exit 1",
                  run(c, make_opener(two_repos(second=TimeoutError("t"))), 5000,
                      lambda s: None) == 1)
            check("failed run -> cache (and first_seen) byte-identical",
                  open(c, "rb").read() == before)
            # SHRINK guard still bites with first_seen present
            check("shrink still refused", run(c, make_opener(two_repos()), 5001,
                                              lambda s: None) == 1
                  and open(c, "rb").read() == before)
            # a cached tag missing from a present map (hand edit) -> the cache's fetched
            obj = json.load(open(c))
            del obj["first_seen"]["v29.5.3.knots20260508rc1"]
            obj["first_seen"]["v29.5.2.knots20260508"] = "junk"
            with open(c, "w") as f:
                json.dump(obj, f)
            check("hand-edited map read with `fetched` fallback",
                  read_cached_first_seen(c)["v29.5.3.knots20260508rc1"] == 4000
                  and read_cached_first_seen(c)["v29.5.2.knots20260508"] == 4000)
            check("rerun after hand edit ok", run(c, make_opener(t3), 6000, lambda s: None) == 0)
            check("...and repairs it to the fallback, never to now",
                  json.load(open(c))["first_seen"]["v29.5.3.knots20260508rc1"] == 4000)
            # policy_model reads the same map with the same rules
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import policy_model
                fb = os.path.join(d, "fb.json")
                with open(fb, "w") as f:
                    json.dump({"tags": ["v27.1.knots20240621"]}, f)
                pm = policy_model.load_known_tag_first_seen(c, fb)
                check("policy_model reads the fetcher's first_seen",
                      pm == read_cached_first_seen(c))
                # seed-census marks a node only against a list downloaded after it was seen,
                # so a failed run must leave the download time where it was.
                was = json.load(open(c))["fetched"]
                failed_rc = run(c, make_opener({F1: TimeoutError("t")}), was + 99999,
                                lambda s: None)
                check("a failed run does not make the list look fresh",
                      failed_rc == 1 and policy_model.tag_list_fetched(c) == was)
            except ImportError:
                print("skip  policy_model not importable from here")

    def _raises(fn):
        try:
            fn()
        except (ValueError, KeyError):
            return True
        return False

    for t in (test_name_filter, test_link_header, test_happy_path, test_failures_leave_cache,
              test_shrink_message_names_the_tags, test_corrupt_cache_is_replaced,
              test_no_redirects, test_first_seen):
        try:
            t()
        except Exception as e:
            check("%s raised %s: %s" % (t.__name__, type(e).__name__, e), False)
    print("self-test: ok" if not failures else "self-test: %d FAILED" % len(failures))
    return 1 if failures else 0


def main(argv):
    if "--self-test" in argv:
        return _run_self_test()
    cache = os.environ.get("KNOTS_TAGS_CACHE") or DEFAULT_CACHE
    args = argv[1:]
    if args:
        if len(args) == 2 and args[0] == "--cache":
            cache = args[1]
        else:
            print("usage: knots-tags-fetch.py [--cache FILE] | --self-test", file=sys.stderr)
            return 2
    return run(cache, _urlopen, int(time.time()), time.sleep)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
