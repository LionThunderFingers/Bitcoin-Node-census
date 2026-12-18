#!/usr/bin/env python3
"""Fetch the release tag names of github.com/bitcoinknots/bitcoin into a small cache.

policy_model.py needs this list to tell an official Knots build from a fork wearing an
official-looking version number: one node advertising /Satoshi:29.5.2/Knots:20260508/, a
version Knots has never released, used to mint a release row, a release marker, a
spam-share era and an "enforcing" verdict. The shape of a user agent is necessary but not
sufficient; a real tag is what makes it sufficient.

Runs unprivileged (system user census-tags) and writes only its cache file. Nothing but tag
NAMES is kept, and only names matching ^v<1-3>.<1-3>[.<1-3>].knots<8 digits>[rc<1-2>]$ -- no
text from the API reaches the cache. Unauthenticated: 3 requests an hour against a 60/hour
limit, and the tag list of a public repository needs no credentials.

Cache layout:
  CACHE  {"fetched": <unix>, "tags": [sorted names]}

Exit 0 on success, 1 on ANY failure -- network, HTTP error, rate limit, a redirect, a bad
shape, zero valid tags, or a list that is MISSING a tag the cache already holds. The cache is
left untouched in every one of those cases, and policy_model falls back to (in fact unions
with) the committed tools/knots-tags.default.json, so a fetch outage can never silently
un-verify a release that used to verify.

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

API = "https://api.github.com/repos/bitcoinknots/bitcoin/tags"
FIRST_URL = API + "?per_page=100"
MAX_PAGES = 10            # 100 tags a page; the repo has ~225, so this is ~4x headroom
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
# Which URLs this fetcher is willing to open. GitHub's own Link header does NOT echo the
# path you asked for: page 2 of /repos/bitcoinknots/bitcoin/tags comes back as
# /repositories/52518296/tags?..., the numeric-id form. Both are accepted, nothing else is,
# so a doctored Link cannot walk this fetcher onto another host or another endpoint. The
# numeric id is not pinned because it is not in this file's input; the strict name filter and
# the never-shrink rule below are what bound the damage if GitHub ever pointed it elsewhere.
ALLOWED_URL = re.compile(
    r"^https://api\.github\.com/(?:repos/bitcoinknots/bitcoin|repositories/\d{1,12})/tags(?:\?|$)")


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


def next_url(link_header):
    """The rel=next URL from a Link header, or None. Refuses anything that is not the tags
    endpoint of this repository (see ALLOWED_URL)."""
    if not isinstance(link_header, str) or not link_header:
        return None
    m = _LINK_NEXT.search(link_header)
    if not m:
        return None
    url = m.group(1)
    if not ALLOWED_URL.match(url):
        raise ValueError("refusing rel=next outside the tags endpoint: %.200s" % url)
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


def read_cached_names(path):
    """The valid tag names already in the cache, or [] when there is no usable cache. Never
    raises: a corrupt cache must not stop a good fetch from replacing it."""
    try:
        with open(path, "rb") as f:
            d = json.loads(f.read(MAX_BYTES).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        return []
    if not isinstance(d, dict) or not isinstance(d.get("tags"), list):
        return []
    return [n for n in d["tags"] if isinstance(n, str) and TAG_NAME.match(n)]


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


def _run(cache_path, opener, now, sleep):
    parent = os.path.dirname(cache_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    names = set()
    url = FIRST_URL
    pages = 0
    while url:
        if pages:
            sleep(SPACING)
        raw, link = opener(url)
        pages += 1
        names.update(valid_tag_names(_load(raw)))
        url = next_url(link)
        if url and pages >= MAX_PAGES:
            raise ValueError("more than %d pages of tags; refusing to keep paging" % MAX_PAGES)
    if not names:
        raise ValueError("no valid release tags in %d page(s)" % pages)
    # The list must never shrink. A tag can be deleted upstream, but a release that was real
    # yesterday is still real today, and dropping it here would move nodes out of
    # "enforcing", out of releases.json and out of the spam-share eras -- the exact damage
    # this whole mechanism exists to prevent, just in the other direction. A genuine deletion
    # is handled by the operator editing knots-tags.default.json, not by a silent shrink.
    missing = sorted(set(read_cached_names(cache_path)) - names)
    if missing:
        raise ValueError("the fetched list is missing %d tag(s) the cache already holds "
                         "(%s%s); keeping the cache"
                         % (len(missing), ", ".join(missing[:5]),
                            ", ..." if len(missing) > 5 else ""))
    _write(cache_path, {"fetched": int(now), "tags": sorted(names)})
    return 0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect so no request ever leaves the tags endpoint."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("refusing redirect (%s) to %s" % (code, newurl[:200]))


_OPENER = urllib.request.build_opener(_NoRedirect)


def _urlopen(url):
    if not ALLOWED_URL.match(url):
        raise ValueError("refusing URL outside the tags endpoint: %.200s" % url)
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

    # The numeric-id form is what GitHub really sends back in Link; the named form is what
    # this script asks for. Both must be followed.
    P2 = "https://api.github.com/repositories/52518296/tags?per_page=100&page=2"
    P3 = API + "?per_page=100&page=3"
    REAL = ["v29.5.1.knots20260508", "v29.5.1.knots20260508rc1", "v29.5.knots20260508",
            "v29.4.3.knots20260508", "v27.1.knots20240621"]
    JUNK = ["v29.3.knots20260507-release-notes", "v0.19.0.1.knots20200104", "v0.12.0rc5",
            "v0.14.0.knots20170227.rc2", "main", "v29.5.1.knots20260508rc123"]

    def test_name_filter():
        check("real tags kept", valid_tag_names([{"name": n} for n in REAL]) == sorted(REAL))
        check("junk tags dropped", valid_tag_names([{"name": n} for n in JUNK]) == [])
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
              next_url('<%s>; rel="next", <x>; rel="last"' % P2) == P2)
        check("rel=next followed (named form)",
              next_url('<%s>; rel="next"' % P3) == P3)
        check("no Link header", next_url("") is None)
        check("no next rel", next_url('<%s>; rel="prev"' % P2) is None)
        check("None header", next_url(None) is None)
        check("off-site next refused",
              _raises(lambda: next_url('<https://evil.example/tags?x=1>; rel="next"')))
        check("same host, other path refused",
              _raises(lambda: next_url('<https://api.github.com/user>; rel="next"')))
        check("another repo by name refused", _raises(
            lambda: next_url('<https://api.github.com/repos/bitcoin/bitcoin/tags?x>; rel="next"')))
        check("http (not https) refused", _raises(
            lambda: next_url('<http://api.github.com/repositories/1/tags?x>; rel="next"')))
        check("lookalike host refused", _raises(
            lambda: next_url('<https://api.github.com.evil.example/repositories/1/tags?x>; rel="next"')))

    def test_happy_path():
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "tags.json")
            log, sl = [], []
            t = {FIRST_URL: page(REAL[:2] + JUNK, P2), P2: page(REAL[2:], None)}
            rc = run(c, make_opener(t, log), 1234, sl.append)
            got = json.load(open(c))
            check("two pages ok", rc == 0)
            check("both pages requested", log == [FIRST_URL, P2])
            check("spaced between pages", sl == [SPACING])
            check("cache shape", sorted(got) == ["fetched", "tags"] and got["fetched"] == 1234)
            check("sorted, filtered union", got["tags"] == sorted(REAL))
            check("no tmp file left", os.listdir(d) == ["tags.json"])
            check("trailing newline", open(c, "rb").read().endswith(b"}\n"))
            # a second run with the same list is fine and just restamps
            rc = run(c, make_opener(t), 9999, lambda s: None)
            check("rerun ok", rc == 0 and json.load(open(c))["fetched"] == 9999)
            # a NEW tag appearing is the normal growth case
            t2 = dict(t)
            t2[P2] = page(REAL[2:] + ["v29.6.knots20270101"], None)
            check("new tag accepted", run(c, make_opener(t2), 10000, lambda s: None) == 0
                  and "v29.6.knots20270101" in json.load(open(c))["tags"])
            check("cache dir created when absent",
                  run(os.path.join(d, "sub", "dir", "tags.json"),
                      make_opener(t), 1, lambda s: None) == 0)

    def test_failures_leave_cache():
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "tags.json")
            good = {FIRST_URL: page(REAL, None)}
            check("seed ok", run(c, make_opener(good), 1, lambda s: None) == 0)
            before = open(c, "rb").read()

            def still_untouched(label, table):
                rc = run(c, make_opener(table), 2, lambda s: None)
                check("%s -> exit 1, cache identical" % label,
                      rc == 1 and open(c, "rb").read() == before
                      and os.listdir(d) == ["tags.json"])

            still_untouched("network error", {FIRST_URL: TimeoutError("t")})
            still_untouched("HTML instead of JSON", {FIRST_URL: (b"<html>", "")})
            still_untouched("rate-limit body",
                            {FIRST_URL: (b'{"message":"API rate limit exceeded"}', "")})
            still_untouched("oversize", {FIRST_URL: (b"x" * (MAX_BYTES + 1), "")})
            still_untouched("entry without a name", {FIRST_URL: (b'[{"commit":{}}]', "")})
            still_untouched("no valid tags at all", {FIRST_URL: page(JUNK, None)})
            still_untouched("empty list", {FIRST_URL: page([], None)})
            still_untouched("second page fails",
                            {FIRST_URL: page(REAL, P2), P2: TimeoutError("t")})
            still_untouched("second page is junk",
                            {FIRST_URL: page(REAL, P2), P2: (b"<html>", "")})
            still_untouched("off-site rel=next",
                            {FIRST_URL: page(REAL, "https://evil.example/tags?x=1")})
            # THE shrink guard: a page that no longer lists a tag the cache holds
            still_untouched("list shrank (one tag gone)",
                            {FIRST_URL: page([n for n in REAL if n != "v27.1.knots20240621"],
                                             None)})
            still_untouched("list shrank (everything but one)",
                            {FIRST_URL: page(REAL[:1], None)})
            # a page loop: next always points at itself
            loop = {FIRST_URL: page(REAL, P2), P2: page(REAL, P2)}
            still_untouched("paging cap", loop)
            # growth plus a shrink in the same run is still a shrink
            still_untouched("new tag does not excuse a missing one",
                            {FIRST_URL: page([n for n in REAL if n != "v27.1.knots20240621"]
                                             + ["v29.6.knots20270101"], None)})

    def test_corrupt_cache_is_replaced():
        with tempfile.TemporaryDirectory() as d:
            c = os.path.join(d, "tags.json")
            for junk in (b"{not json", b"[]", b'{"tags":"v29.5.knots20260508"}', b""):
                with open(c, "wb") as f:
                    f.write(junk)
                check("unreadable cache names -> []", read_cached_names(c) == [])
                rc = run(c, make_opener({FIRST_URL: page(REAL, None)}), 5, lambda s: None)
                check("corrupt cache is replaced by a good fetch (%.10r)" % junk,
                      rc == 0 and json.load(open(c))["tags"] == sorted(REAL))
            check("missing cache names -> []",
                  read_cached_names(os.path.join(d, "nope.json")) == [])

    def test_no_redirects():
        h = _NoRedirect()
        check("redirect handler raises",
              _raises(lambda: h.redirect_request(urllib.request.Request(FIRST_URL),
                                                 None, 302, "Found", {}, "http://evil.example/x")))
        check("urlopen refuses a URL outside the endpoint",
              _raises(lambda: _urlopen("https://api.github.com/user")))

    def _raises(fn):
        try:
            fn()
        except (ValueError, KeyError):
            return True
        return False

    for t in (test_name_filter, test_link_header, test_happy_path, test_failures_leave_cache,
              test_corrupt_cache_is_replaced, test_no_redirects):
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
