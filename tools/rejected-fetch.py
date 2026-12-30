#!/usr/bin/env python3
"""Keep rejected-blocks.json current: blocks the network's nodes rejected, and why.

Runs hourly, unprivileged, standard library only. It reads the chain tips two public block
explorers publish (a getchaintips list each), and checks every new invalid block itself:

* The header is hashed here and must give the block hash, and the decoded transactions must give
  the header's merkle root. So a site cannot pass off made-up block data. The same goes for the
  transactions being spent: each is fetched raw and must hash to its txid.
* What we look for (Knots v29.5.1: kernel/chainparams.cpp, consensus/params.h, tx_verify.cpp):
    double-spend  two inputs in the block spend the same output
    maturity45    block 973440..979919, spends a coinbase from 973440 on, under 6480 blocks old
    maturity180   block 979919 on, spends a coinbase from 979919 on, under 25920 blocks old
  Coinbases mined once the parent block's median time reached 2027-09-01 are not covered by the
  last rule. Earlier ones stay covered after that date. Anything else is "unknown".
* A new block is published if BOTH sites call that hash invalid, or ONE does and we found the
  violation ourselves. Never if either site has it on its active chain. Otherwise it waits in the
  private state and is logged.
* A longer invalid branch: the tip may only be the child of a bad block, so "both sites say
  invalid" proves nothing about any one block in it. We walk back (at most MAX_BRANCH blocks) and
  publish only the blocks in which we found a violation.
* A published block is never dropped, and only "unknown" ever changes (to the real reason). A
  block without a decoded body has no reward_sats: the key is left out, never 0.
* A maturity block also gets early_txids: its transactions that spend a coinbase breaking that
  rule, in block order. It starts from the coinbases already known, then the parent of every
  other transaction's first input is looked up, CHUNK at a time within the run's cap, carried on
  over runs. early_txids_complete says whether that pass got through every first input (not
  every input). The list is the first MAX_EARLY in block order of all spends found (the state
  keeps them all while checking). Old blocks get both from --backfill-txids. The gate lets a list
  be added or grow, a full list replace another, and complete only go from false to true; nothing
  else about a published block changes.

Only numbers, hashes and the fixed strings below are ever written; no text from a site is, in the
output or in the log. If neither site answers, the files are left alone and the exit code is 0.

  rejected-fetch.py [--dir DIR] [--seed FILE | --start-empty]   one run; DIR holds state.json and
                                         rejected-blocks.json. The first run needs the published
                                         file, in DIR or as --seed.
  rejected-fetch.py --check FILE [PUBLISHED]   validate, merge so nothing published is lost, print
  rejected-fetch.py [--dir DIR] --backfill-txids   once: add early_txids to published maturity
                                         blocks that lack it (one raw block each, more only if no
                                         known coinbase gives one), then the first-input
                                         pass; the hourly run carries an unfinished one on.
                                         Safe to run again.
  rejected-fetch.py --self-test
"""
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SITES = ("https://mempool.guide", "https://mempool.kilombino.com")
# Sites never asked, by index. A paused site stays in SITES, so "both sites say so" still means two.
# mempool.guide: no answer since 2026-12-27, now redirects; its operator revoked his key as compromised.
PAUSED = frozenset({0})
RAW_SITE = 1              # only this one hands out the raw bytes of a rejected block
USER_AGENT = "Mozilla/5.0 (compatible; chain-tips-fetch)"
DEFAULT_DIR = "/var/lib/census-rejected"
OUT_NAME, STATE_NAME, STATE_FORMAT = "rejected-blocks.json", "state.json", "rejected-state-1"

FORK_HEIGHT, FORK_TS = 961640, 1788070477      # first BLAKE2b block
SINCE = 973440                                 # first height with the 45-day rule
M45_START, M45_STOP, M45_DEPTH = 973440, 979920, 6480       # stop is exclusive
M180_START, M180_DEPTH = 979919, 25920
RDTS_EXPIRY = 1819756800                       # 2027-09-01 00:00 UTC
MAX_HEIGHT = 5000000
MAX_REWARD = 100 * 10 ** 8                     # a coinbase claiming more says nothing about a reward
MIN_ZEROS = 13            # leading zero hex digits: every real block here has 14 or more

TIPS_CAP, META_CAP, BLOCK_CAP = 2 << 20, 1 << 20, 4200000
MAX_TIPS = 5000
TIMEOUT, READ_LIMIT = 20, 60                   # seconds: per socket read, per response
WORKERS, SPACING = 3, 0.1                      # at most 10 requests a second over both sites
MAX_REQUESTS, MAX_SECONDS = 1200, 600          # per run
MAX_BLOCKS = 8                                 # looked at per run
MAX_PENDING = 300
MAX_TRIES, QUICK_TRIES = 30, 6                 # hourly at first, then daily, then give up
MAX_BRANCH = 10
MAX_EARLY = 100                                # early_txids listed per block, at most
MAX_FOUND = 5000                               # early spends kept in the state while checking
MATURITY = ("maturity45", "maturity180")
STUCK = 6 * 3600                               # a site whose tip stands still this long is ignored
CHUNK = 30

SOURCE = ("invalid chain tips listed by two public block explorers, checked hourly; "
          "each block decoded by the census")
REASONS = {
    "maturity45": {"label": "45-day maturity", "text": "spent a mining reward less than 45 days old"},
    "maturity180": {"label": "180-day maturity",
                    "text": "spent a mining reward less than 180 days old"},
    "double-spend": {"label": "double spend", "text": "spent the same coin twice in one block"},
    "unknown": {"label": "reason not known yet", "text": "reason not known yet"},
}
MARKS = [
    {"height": 973440, "ts": 1790012993, "label": "45-day rule starts"},
    {"height": 979919, "ts": 1793490540, "label": "180-day rule starts"},
    {"height": 986399, "ts": 1797436653, "label": "29.4.2 starts allowing early spends"},
]
_HASH = re.compile(r"[0-9a-f]{64}")


def log(msg):
    print("rejected-fetch: " + msg, file=sys.stderr, flush=True)


def is_int(v, lo=0, hi=1 << 53):
    return type(v) is int and lo <= v <= hi


def is_hash(v):
    return isinstance(v, str) and _HASH.fullmatch(v) is not None


def is_block_hash(v):
    return is_hash(v) and v.startswith("0" * MIN_ZEROS)


def need(ok, what):
    if not ok:
        raise ValueError("bad " + what)


def load_json(raw):
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):       # UnicodeDecodeError is a ValueError
        raise ValueError("not JSON") from None


# ---- decoding: header, block, transaction ----------------------------------------------------

def sha(b):
    return hashlib.sha256(b).digest()


def tagged(tag, data):
    t = sha(tag.encode())
    return sha(t + t + data)


def blake(b):
    return hashlib.blake2b(b, digest_size=32).digest()


def parse_header(b):
    """Header fields, with the block hash computed here as CBlockHeader::GetHash() does.

    Only the 164-byte form used since the BLAKE2b fork: version, prev, merkle root, time, bits,
    nonce, nonce2, nonce3, extranonce(16), time offset, tx count(2), flags, clear bits,
    xor key(16), height, merge-mining field(32).
    """
    need(len(b) >= 164 and b[3] & 0x80, "header")
    b = bytes(b[:164])
    prev, root, time_wire, bits, nonce = b[4:36][::-1], b[36:68], b[68:72], b[72:76], b[76:80]
    nonce2, nonce3, extranonce, offset = b[80:84], b[84:88], b[88:104], b[104:108]
    txcount, flags, clear, key = b[108:110], b[110], b[111], b[112:128]
    height, mm = b[128:132], b[132:164]
    mask = bytearray(32)
    if any(key):
        mask = bytearray(tagged("Bitcoin block hash PoW XOR mask", key))
        mask[:clear // 8] = bytes(clear // 8)
        mask[clear // 8] &= 0xff >> (clear % 8)
    h1 = tagged("Bitcoin block header 1",
                b[0:4] + prev + height + root + time_wire + b"\0" + bits + txcount + b"\0\0" +
                bytes((flags, clear)) + tagged("Bitcoin block hash PoW XOR key", key))
    h2 = tagged("Merge-mining hook", h1 + bytes(32) + mm)
    inner = blake(bytes(4) + h2 + extranonce)
    mode = flags & 3
    if mode == 0:
        hidden = bytes(6) + tagged("Bitcoin prevblock header, hashed", prev)[6:]
        work = hidden + nonce + nonce2 + offset + nonce3 + inner
    elif mode == 1:
        work = nonce + nonce2 + nonce3 + offset + inner + h2
    else:
        work = bytes(48 if mode == 2 else 80) + h2 + nonce + nonce2 + offset + nonce3 + inner
    ts = int.from_bytes(time_wire, "little")
    if flags & 4:
        ts = (ts + int.from_bytes(offset, "little")) & 0xffffffff
    return {"hash": bytes(x ^ m for x, m in zip(blake(work), mask)).hex(), "prev": prev.hex(),
            "root": root, "ts": ts, "height": int.from_bytes(height, "little")}


def varint(b, o):
    c = b[o]
    if c < 253:
        return c, o + 1
    n = 2 << (c - 253)
    return int.from_bytes(b[o + 1:o + 1 + n], "little"), o + 1 + n


def parse_tx(b, o=0, keep=1 << 30):
    """(txid, [(txid, n) spent], total output value, first scriptSig, offset after the tx).

    Only the first `keep` inputs are listed, which is enough to know a coinbase and saves memory.
    Every loop turn reads a byte at the offset, so a lying count runs off the end and raises.
    """
    start, o = o, o + 4
    segwit = b[o] == 0 and b[o + 1] == 1
    if segwit:
        o += 2
    body = o
    n_in, o = varint(b, o)
    spent, script = [], b""
    for i in range(n_in):
        if i < keep:
            spent.append((b[o:o + 32][::-1].hex(), int.from_bytes(b[o + 32:o + 36], "little")))
        size, o = varint(b, o + 36)
        if i == 0:
            script = b[o:o + min(size, 100)]
        o += size + 4
    n_out, o = varint(b, o)
    value = 0
    for _ in range(n_out):
        value += int.from_bytes(b[o:o + 8], "little")
        size, o = varint(b, o + 8)
        o += size
    end = o
    if segwit:
        for _ in range(n_in):
            n, o = varint(b, o)
            for _ in range(n):
                size, o = varint(b, o)
                o += size
    need(n_in and n_out and o + 4 <= len(b), "transaction")
    txid = sha(sha(b[start:start + 4] + b[body:end] + b[o:o + 4]))[::-1].hex()
    return txid, spent, value, script, o + 4


def coinbase_height(spent, script):
    """The height a coinbase carries in its first push (BIP34), or None if it is no coinbase."""
    if len(spent) != 1 or spent[0] != ("0" * 64, 0xffffffff):
        return None
    need(len(script) >= 4 and script[0] == 3, "coinbase height")
    return int.from_bytes(script[1:4], "little")


def merkle_root(txids):
    level = [bytes.fromhex(t)[::-1] for t in txids]
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [sha(sha(level[i] + level[i + 1])) for i in range(0, len(level), 2)]
    return level[0]


def parse_block(raw, want):
    """{ts, height, reward, coinbase, txs: [[(txid, n) spent]], ids: [txid]}, or ValueError.

    txs and ids leave out the coinbase and are in block order, ids[i] being the txid of txs[i]."""
    try:
        head = parse_header(raw)
        need(head["hash"] == want, "block hash")
        n, o = varint(raw, 164)
        ids, txs, reward = [], [], 0
        for i in range(n):
            txid, spent, value, script, o = parse_tx(raw, o)
            ids.append(txid)
            if i == 0:
                need(coinbase_height(spent, script) == head["height"], "coinbase")
                reward = value
            else:
                txs.append(spent)
    except IndexError:
        raise ValueError("bad block: too short") from None
    need(ids and o == len(raw), "block length")
    # A repeated transaction can leave the merkle root unchanged, and would look like a double
    # spend, so a block with one is refused outright.
    need(len(set(ids)) == len(ids), "block: repeated transaction")
    need(merkle_root(ids) == head["root"], "merkle root")
    return {"ts": head["ts"], "height": head["height"], "reward": reward, "coinbase": ids[0],
            "txs": txs, "ids": ids[1:]}


# ---- network ---------------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect so no request ever leaves the two sites."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                            # urllib then raises HTTPError with the 3xx code


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_get(url, cap):
    """(status, body). Raises if the answer is too large, too slow or cut short."""
    need(url.startswith(tuple(s + "/api/" for s in SITES)), "URL")
    stop = time.monotonic() + READ_LIMIT
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with _OPENER.open(req, timeout=TIMEOUT) as resp:
            parts, size = [], 0
            while True:
                part = resp.read1(1 << 16)
                if not part:
                    break
                parts.append(part)
                size += len(part)
                need(size <= cap, "response: too large")
                need(time.monotonic() < stop, "response: too slow")
            need(not resp.length, "response: cut short")
            return resp.status, b"".join(parts)
    except urllib.error.HTTPError as e:
        e.close()
        return e.code, b""


class Net:
    """Paced requests with a cap per run. A site that keeps failing is left alone until the next."""

    def __init__(self, opener=http_get, sleep=time.sleep, clock=time.monotonic,
                 max_requests=MAX_REQUESTS, paused=()):
        self.opener, self.sleep, self.clock = opener, sleep, clock
        self.left, self.stop = max_requests, clock() + MAX_SECONDS
        self.used, self.fails, self.off = 0, [0] * len(SITES), set(paused)
        self.paused = frozenset(paused)
        self.lock, self.slot = threading.Lock(), 0.0

    def spent(self):
        return self.left <= 0 or self.clock() >= self.stop

    def stuck(self):
        """No more answers can come in this run."""
        return self.spent() or len(self.off) == len(SITES)

    def get(self, site, path, cap):
        """The body of a 200 answer, else None."""
        for attempt in range(2):
            with self.lock:
                if site in self.off or self.spent():
                    return None
                self.left -= 1
                self.used += 1
                now = self.clock()
                self.slot = max(self.slot + SPACING, now)
                wait = self.slot - now
            if wait > 0:
                self.sleep(wait)
            try:
                code, body = self.opener(SITES[site] + path, cap)
                if code == 200:
                    self.fails[site] = 0
                    return body
            except Exception as e:             # http.client has its own exception family
                code = type(e).__name__
            # One site answers 500, the other 404, when it does not have the thing asked for.
            if code in (400, 404, 500):
                return None
            with self.lock:
                self.fails[site] += 1
                if (code == 429 or self.fails[site] >= 6) and site not in self.off:
                    self.off.add(site)
                    log("%s: %s, not asking it again this run" % (SITES[site], code))
            if attempt == 0:
                self.sleep(2)
        return None


def parse_tips(raw):
    """(active height, active hash, {hash: (height, branchlen, status)}), or ValueError.

    One malformed row refuses the whole answer. A status this code does not know is skipped later.
    """
    rows = load_json(raw)
    need(isinstance(rows, list) and 0 < len(rows) <= MAX_TIPS, "tips: not a list")
    active, tips = [], {}
    for r in rows:
        need(isinstance(r, dict) and is_hash(r.get("hash")) and r["hash"] not in tips, "tips: hash")
        need(is_int(r.get("height"), 0, MAX_HEIGHT) and is_int(r.get("branchlen"), 0, MAX_HEIGHT)
             and isinstance(r.get("status"), str), "tips: row")
        tips[r["hash"]] = (r["height"], r["branchlen"], r["status"])
        if r["status"] == "active":
            active.append((r["height"], r["hash"]))
    need(len(active) == 1 and active[0][0] >= FORK_HEIGHT and is_block_hash(active[0][1]),
         "tips: active tip")
    return active[0][0], active[0][1], tips


def get_header(net, hsh, height, now, sites):
    """The checked header of a block from the first of `sites` that has it, or None."""
    for site in sites:
        # For a block off the active chain one site has /header, the other only has the same
        # header inside its block details.
        raw = (net.get(site, "/api/block/%s/header" % hsh, 1000) if site == RAW_SITE else
               net.get(site, "/api/v1/block/" + hsh, META_CAP))
        if raw is None:
            continue
        try:
            text = raw.decode("ascii") if site == RAW_SITE else load_json(raw)["extras"]["header"]
            head = parse_header(bytes.fromhex(text.strip()))
            need(head["hash"] == hsh and head["height"] == height, "header")
            need(FORK_TS <= head["ts"] <= now + 7200, "header time")
            return head
        except (ValueError, KeyError, TypeError, AttributeError):
            log("block %d %s: unusable header from %s" % (height, hsh, SITES[site]))
    return None


def explorer_reward(net, hsh):
    """The reward an explorer shows for a block, or None. Only used as a cross-check."""
    raw = net.get(RAW_SITE, "/api/v1/block/" + hsh, META_CAP)
    try:
        d = load_json(raw) if raw else {}
        return d["extras"]["reward"] if d["id"] == hsh and is_int(d["extras"]["reward"]) else None
    except (ValueError, KeyError, TypeError):
        return None


def hash_at(net, site, height):
    raw = net.get(site, "/api/block-height/%d" % height, 200)
    got = raw.decode("ascii", "replace").strip() if raw else ""
    return got if is_hash(got) else None


def on_active_chain(net, height, hsh, sites):
    """True or False, or None when a site that is up did not say which block it has there."""
    have = [hash_at(net, site, height) for site in sites]
    return True if hsh in have else None if None in have else False


# ---- why was it rejected? --------------------------------------------------------------------

def double_spend(txs):
    seen = set()
    for spent in txs:
        for point in spent:
            if point in seen:
                return True
            seen.add(point)
    return False


def scan_order(txs):
    """Distinct parent txids: the first input of every transaction, then the second, and so on.

    Someone collecting mining rewards spends many at once, so one look per transaction usually
    finds it. The order depends on the block alone, so a scan can go on in a later run.
    """
    lists = sorted((list(dict.fromkeys(t for t, _ in spent)) for spent in txs),
                   key=len, reverse=True)
    out = {}
    for i in range(len(lists[0]) if lists else 0):
        for ids in lists:
            if i >= len(ids):
                break
            out[ids[i]] = None
    return list(out)


def parent_height(net, txid, first):
    """Height of the coinbase with this txid, 0 for an ordinary transaction, None if not found."""
    for site in (first, 1 - first):
        raw = net.get(site, "/api/tx/%s/raw" % txid, BLOCK_CAP)
        if raw is None:
            continue
        try:
            got, spent, _, script, end = parse_tx(raw, keep=2)
            need(got == txid and end == len(raw), "transaction")
            return coinbase_height(spent, script) or 0
        except (ValueError, IndexError):
            pass
    return None


def mined_after_expiry(net, height):
    """Was the parent's median time at or past the expiry? None unless both sites say the same."""
    said = set()
    for site in (0, 1):
        hsh = hash_at(net, site, height - 1)
        raw = hsh and net.get(site, "/api/v1/block/" + hsh, META_CAP)
        try:
            d = load_json(raw) if raw else {}
            said.add(d["mediantime"] >= RDTS_EXPIRY if d["id"] == hsh else None)
        except (ValueError, KeyError, TypeError):
            said.add(None)
    return said.pop() if len(said) == 1 else None


def broken_rule(net, block, coin):
    """The maturity rule broken by spending a coinbase from height `coin`, or None.
    Raises LookupError when that depends on an answer we could not get."""
    h, depth = block["height"], block["height"] - coin
    if M45_START <= h < M45_STOP and coin >= M45_START and depth < M45_DEPTH:
        return "maturity45"
    if h >= M180_START and coin >= M180_START and depth < M180_DEPTH:
        # In a block stamped up to the expiry nothing can have been mined after it: a block's
        # time is always later than its parent's median time.
        after = block["ts"] > RDTS_EXPIRY and mined_after_expiry(net, coin)
        if after is None:
            raise LookupError
        return None if after else "maturity180"
    return None


def find_violation(net, block, entry, coinbases):
    """A rule id, "none" when every parent was checked, or None when some could not be.

    entry["next"] and entry["missing"] carry an unfinished scan to the next run. `coinbases` is
    {txid: height} of rewards seen in earlier blocks: the same early spend is often mined again.
    """
    if double_spend(block["txs"]):
        return "double-spend"
    order = scan_order(block["txs"])

    def look(txids):
        """(rule or None, txids not resolved)"""
        if not txids:
            return None, []
        with ThreadPoolExecutor(WORKERS) as pool:
            heights = list(pool.map(lambda x: parent_height(net, x[1], x[0] % 2), enumerate(txids)))
        missing = []
        # Every coinbase fetched is kept, also those after the one that settles it: early_spends
        # then finds more of the block's early spends at no cost. Not from a part cut off by the
        # cap: which of its requests were answered depends on thread timing.
        cut = None in heights and net.stuck()
        for txid, height in zip(txids, heights):
            if height and not cut:
                coinbases[txid] = height
        for txid, height in zip(txids, heights):
            if height is None:
                missing.append(txid)
            elif height:
                try:
                    rule = broken_rule(net, block, height)
                except LookupError:
                    missing.append(txid)
                    continue
                if rule:
                    coinbases[txid] = height
                    return rule, missing
        return None, missing

    for txid in order:
        coin = block["height"] if txid == block["coinbase"] else coinbases.get(txid)
        try:
            rule = coin and broken_rule(net, block, coin)
        except LookupError:
            continue                           # the scan below comes across it again
        if rule:
            return rule
    at = min(entry.get("next", 0), len(order))
    again, missing = [t for t in entry.get("missing", []) if t in order[:at]], []
    while again or at < len(order):
        part = again[:CHUNK] or order[at:at + CHUNK]
        rule, gone = look(part)
        if rule:
            return rule
        if gone and net.stuck():
            break                              # redo this part next time
        missing += gone
        if again:
            again = again[CHUNK:]
        else:
            at += len(part)
    entry["next"], entry["missing"] = at, missing + again
    return "none" if at == len(order) and not entry["missing"] else None


def early_spends(net, block, rule, coinbases, cap=MAX_EARLY):
    """Txids of the block's transactions that spend a coinbase known to break `rule` in it, in
    block order, at most `cap`. Only coinbases already in `coinbases` (or the block's own) are
    looked at, so some can be missed; after find_violation found `rule`, at least one is listed."""
    verdict = {}

    def breaks(txid):
        coin = block["height"] if txid == block["coinbase"] else coinbases.get(txid)
        if not coin:
            return False
        if coin not in verdict:
            try:
                verdict[coin] = broken_rule(net, block, coin) == rule
            except LookupError:
                verdict[coin] = False
        return verdict[coin]
    out = []
    for txid, spent in zip(block["ids"], block["txs"]):
        if any(breaks(t) for t, _ in spent):
            out.append(txid)
            if len(out) == cap:
                break
    return out


def early_pass(net, block, rule, coinbases, ent):
    """Look up the first input's parent of every transaction: (every early spend found so far, in
    block order, finished). `ent` ({next, missing, found}) carries an unfinished pass to the next
    run. Parents inside the block, or already known as coinbases, are not asked for. A part cut
    off by the cap is thrown away and asked again, so what is found does not depend on which
    requests got through first."""
    inside = set(block["ids"]) | {block["coinbase"]}
    firsts = list(dict.fromkeys(spent[0][0] for spent in block["txs"]
                                if spent[0][0] not in inside))
    found = set(ent.get("found", [])) | set(early_spends(net, block, rule, coinbases, MAX_FOUND))
    at = min(ent.get("next", 0), len(firsts))
    again, missing = list(ent.get("missing", [])), []
    while again or at < len(firsts):
        part = again[:CHUNK] or firsts[at:at + CHUNK]
        ask = [t for t in part if t not in coinbases]
        heights = []
        if ask:
            with ThreadPoolExecutor(WORKERS) as pool:
                heights = list(pool.map(lambda x: parent_height(net, x[1], x[0] % 2),
                                        enumerate(ask)))
        gone = [t for t, h in zip(ask, heights) if h is None]
        if gone and net.stuck():
            break                              # redo this part next time
        for txid, height in zip(ask, heights):
            if height:
                coinbases[txid] = height
        found |= set(early_spends(net, block, rule, coinbases, MAX_FOUND))
        missing += gone
        if again:
            again = again[CHUNK:]
        else:
            at += len(part)
    found = [t for t in block["ids"] if t in found][:MAX_FOUND]
    ent["next"], ent["missing"], ent["found"] = at, missing + again, found
    return found, at == len(firsts) and not ent["missing"]


def first_early(ids, *lists):
    """The txids in any of the lists, the first MAX_EARLY of them in block order (ids). The same
    spends give the same list, whatever order they were found in."""
    have = set().union(*lists)
    return [t for t in ids if t in have][:MAX_EARLY]


def advance(net, st, row, block):
    """One go at the first-input pass of a published maturity block, with its parsed body.
    A go that gets nowhere counts as a try; after MAX_TRIES the block is left incomplete."""
    hsh = row["hash"]
    ent = st["early"].setdefault(hsh, {"next": 0, "missing": [], "tries": 0})
    was = (ent.get("next", 0), len(ent.get("missing", [])))
    if block is not None:
        early, done = early_pass(net, block, row["reason"], st["coinbases"], ent)
        row["early_txids"] = first_early(block["ids"], row.get("early_txids", []), early)
        if not row["early_txids"]:
            row.pop("early_txids")
            row.pop("early_txids_complete", None)
        elif done:
            row["early_txids_complete"] = True
            del st["early"][hsh]
            log("block %d %s: %d early spends, every first input checked"
                % (row["height"], hsh, len(row["early_txids"])))
            return
        else:
            row["early_txids_complete"] = False
    if block is None or (ent.get("next", 0), len(ent.get("missing", []))) == was and not net.spent():
        ent["tries"] = ent.get("tries", 0) + 1
        if ent["tries"] >= MAX_TRIES:
            log("block %d %s: early spends left incomplete" % (row["height"], hsh))
            del st["early"][hsh]


def get_block(net, row):
    """The checked body of a published block, or None."""
    raw = net.get(RAW_SITE, "/api/block/%s/raw" % row["hash"], BLOCK_CAP)
    try:
        need(raw is not None, "raw block: none")
        block = parse_block(raw, row["hash"])
        need(block["height"] == row["height"], "height")
        return block
    except ValueError as err:
        log("block %d %s: %s" % (row["height"], row["hash"], err))
        return None


def do_early(net, st, save, skip=()):
    """Carry on the first-input pass of published maturity blocks not finished yet (st["early"]),
    oldest first: one raw block each, then parents within the run's cap."""
    rows = {b["hash"]: b for b in st["blocks"]}
    for hsh in sorted(st["early"], key=lambda h: rows[h]["height"] if h in rows else 0):
        row = rows.get(hsh)
        if row is None or row["reason"] not in MATURITY or row.get("early_txids_complete"):
            del st["early"][hsh]
            continue
        if hsh in skip:
            continue
        if net.stuck():
            break
        advance(net, st, row, get_block(net, row))
        save()


# ---- state -----------------------------------------------------------------------------------

def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_json(path):
    with open(path, "rb") as fh:
        return load_json(fh.read(64 << 20))


def new_entry(height, tip, proof):
    """proof: the sites' word is not enough, because the tip may only be a child of a bad block."""
    return {"height": height, "tip": tip, "branch": 1, "proof": proof, "claims": [], "tries": 0,
            "due": 0, "active": False, "ts": None, "reason": None, "reward": None}


def new_state(doc):
    """State built from a published file. Its unknown blocks are queued for another look."""
    return {"format": STATE_FORMAT, "checked": [doc["checked_ts"], doc["checked_height"]],
            "reasons": doc["reasons"], "marks": doc["marks"], "blocks": doc["blocks"],
            "pending": {b["hash"]: new_entry(b["height"], b["hash"], False)
                        for b in doc["blocks"] if b["reason"] == "unknown"},
            "coinbases": {}, "sites": {},
            "early": {b["hash"]: {"next": 0, "missing": [], "tries": 0} for b in doc["blocks"]
                      if b["reason"] in MATURITY and b.get("early_txids_complete") is False}}


def load_state(folder, seed, empty, now):
    try:
        st = read_json(os.path.join(folder, STATE_NAME))
        need(isinstance(st, dict) and st.get("format") == STATE_FORMAT, "state")
        validate(build(st), now)
        need(all(isinstance(st[k], dict) for k in ("pending", "coinbases", "sites"))
             and all(set(new_entry(0, "", False)) <= set(e) for e in st["pending"].values()),
             "state")
        need(isinstance(st.setdefault("early", {}), dict), "state")
        if seed or empty:
            log("there is a state already, --seed and --start-empty are ignored")
        return st
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        log("the state file is damaged (%s), starting again from the last result" % type(e).__name__)
    if empty:
        return new_state({"checked_ts": FORK_TS, "checked_height": SINCE, "blocks": [],
                          "reasons": {k: r for k, r in REASONS.items() if k != "unknown"},
                          "marks": MARKS})
    seed = seed or os.path.join(folder, OUT_NAME)
    if not os.path.exists(seed):
        raise ValueError("no state and nothing to start from: copy the published %s to %s, or use "
                         "--seed FILE" % (OUT_NAME, seed))
    doc = read_json(seed)
    validate(doc, now)
    return new_state(doc)


def build(st):
    """The public document."""
    reasons = dict(st["reasons"])
    for b in st["blocks"]:
        if b["reason"] not in reasons:
            reasons[b["reason"]] = REASONS[b["reason"]]
    return {"checked_ts": st["checked"][0], "checked_height": st["checked"][1],
            "since_height": SINCE, "source": SOURCE, "reasons": reasons, "marks": st["marks"],
            "blocks": sorted(st["blocks"], key=lambda b: b["height"])}


def dump(doc):
    return json.dumps(doc, indent=1) + "\n"


# ---- the gate --------------------------------------------------------------------------------

def validate(d, now=None):
    """ValueError unless d has exactly the published shape. Messages never quote a value."""
    late = int(now or time.time()) + 7200

    def words(obj, keys):
        for k in keys:
            need(isinstance(obj[k], str) and 0 < len(obj[k]) <= 200 and obj[k].isprintable(), k)

    top = {"checked_ts", "checked_height", "since_height", "source", "reasons", "marks", "blocks"}
    need(isinstance(d, dict) and set(d) == top, "keys")
    need(is_int(d["checked_ts"], FORK_TS, late), "checked_ts")
    need(is_int(d["checked_height"], FORK_HEIGHT, MAX_HEIGHT), "checked_height")
    need(is_int(d["since_height"], 0, MAX_HEIGHT), "since_height")
    words(d, ("source",))
    need(isinstance(d["reasons"], dict) and d["reasons"], "reasons")
    for k, r in d["reasons"].items():
        need(re.fullmatch(r"[a-z0-9-]{1,40}", k) and isinstance(r, dict)
             and set(r) == {"label", "text"}, "reasons")
        words(r, ("label", "text"))
    need(isinstance(d["marks"], list), "marks")
    for m in d["marks"]:
        need(isinstance(m, dict) and set(m) == {"height", "ts", "label"}
             and is_int(m["height"], 0, MAX_HEIGHT) and is_int(m["ts"], FORK_TS), "marks")
        words(m, ("label",))
    need(isinstance(d["blocks"], list), "blocks")
    seen = set()
    for b in d["blocks"]:
        need(isinstance(b, dict) and set(b) - {"reward_sats", "early_txids", "early_txids_complete"}
             == {"height", "hash", "ts", "reason"}, "block keys")
        need(is_int(b["height"], d["since_height"], MAX_HEIGHT) and is_hash(b["hash"])
             and b["hash"] not in seen and is_int(b["ts"], FORK_TS, late)
             and isinstance(b["reason"], str) and b["reason"] in d["reasons"]
             and is_int(b.get("reward_sats", 0), 0, MAX_REWARD), "block")
        early = b.get("early_txids", [b["hash"]])
        need(isinstance(early, list) and 0 < len(early) <= MAX_EARLY
             and all(is_hash(t) for t in early) and len(set(early)) == len(early)
             and ("early_txids" not in b or b["reason"].startswith("maturity"))
             and ("early_txids_complete" not in b or "early_txids" in b
                  and type(b["early_txids_complete"]) is bool), "early_txids")
        seen.add(b["hash"])


def merge(new, old):
    """`new` with everything already published kept. What is edited by hand in the published
    file wins, except that "unknown" gives way to a reason, a missing reward is filled in, and
    early_txids (same reason) may be added or grow, with early_txids_complete only going from
    false to true. A full list (MAX_EARLY) may replace one it does not contain."""
    need(new["checked_ts"] >= old["checked_ts"], "checked_ts: older than the published one")
    blocks = {b["hash"]: b for b in new["blocks"]}
    for b in old["blocks"]:
        mine = blocks.get(b["hash"])
        if mine and mine["reason"] != "unknown" and b["reason"] == "unknown":
            continue
        if mine and "reward_sats" in mine and "reward_sats" not in b:
            b = dict(b, reward_sats=mine["reward_sats"])
        # A full list may replace another: it is the first MAX_EARLY in block order, and an
        # earlier one may have been built from fewer spends.
        if mine and "early_txids" in mine and mine["reason"] == b["reason"] and (
                (set(b.get("early_txids", [])) <= set(mine["early_txids"])
                 or len(mine["early_txids"]) == MAX_EARLY)
                and mine.get("early_txids_complete", False) >= b.get("early_txids_complete", False)):
            b = {k: v for k, v in b.items() if not k.startswith("early_txids")}
            b.update((k, v) for k, v in mine.items() if k.startswith("early_txids"))
        blocks[b["hash"]] = b
    out = dict(new, reasons={**new["reasons"], **old["reasons"]}, marks=old["marks"],
               blocks=sorted(blocks.values(), key=lambda b: b["height"]))
    return out


def strings(d):
    return ({d["source"]} | {r[k] for r in d["reasons"].values() for k in r} | set(d["reasons"])
            | {m["label"] for m in d["marks"]})


def check(path, published=None):
    """The document to publish. Raises if FILE is not fit to be."""
    new, old = read_json(path), None
    validate(new)
    if published and os.path.exists(published):
        try:
            old = read_json(published)
            validate(old)
        except (OSError, ValueError, KeyError, TypeError):
            log("the published file is not usable, so nothing is merged from it")
            old = None
    known = strings({"source": SOURCE, "reasons": REASONS, "marks": MARKS})
    need(strings(new) <= known | (strings(old) if old else set()), "text: not one of ours")
    if old:
        new = merge(new, old)
        validate(new)
    return new


# ---- one run ---------------------------------------------------------------------------------

def later(entry, now):
    """Count a fruitless try and set the next one."""
    entry["tries"] += 1
    entry["due"] = (1 << 50 if entry["tries"] >= MAX_TRIES else
                    now if entry["tries"] < QUICK_TRIES else now + 86400 - 600)


def read_tips(net, st, now):
    """{site: parsed tips} for the sites that answered sensibly and are not stuck."""
    out = {}
    for site in range(len(SITES)):
        raw = net.get(site, "/api/v1/chain-tips", TIPS_CAP)
        if raw is None:
            log("%s: %s" % (SITES[site], "paused" if site in net.paused else "no chain tips"))
            continue
        try:
            tips = parse_tips(raw)
        except ValueError as e:
            log("%s: %s" % (SITES[site], e))
            continue
        was = st["sites"].get(str(site))
        if not was or was[0] != tips[0]:
            st["sites"][str(site)] = [tips[0], now]
        elif now - was[1] > STUCK:
            log("%s: tip has not moved for over 6 hours, ignored" % SITES[site])
            continue
        out[site] = tips
    return out


def queue_invalid(st, tips):
    """Add new invalid tips to the waiting list and refresh who calls what invalid."""
    done, pending = {b["hash"] for b in st["blocks"]}, st["pending"]
    for _, _, rows in tips.values():
        for hsh, (height, branch, status) in rows.items():
            # A branch that began before SINCE is not ours.
            if (status != "invalid" or hsh in done or not is_block_hash(hsh)
                    or height - max(branch, 1) + 1 < SINCE):
                continue
            if hsh not in pending:
                if len(pending) >= MAX_PENDING:
                    log("waiting list full, ignoring the rest")
                    break
                pending[hsh] = new_entry(height, hsh, False)
                log("new invalid block %d %s, branch length %d" % (height, hsh, branch))
            e = pending[hsh]
            if branch != 1 and not e["proof"]:
                e["proof"], e["branch"] = True, branch
    for hsh, e in list(pending.items()):
        for site, (_, _, rows) in tips.items():
            says = e["tip"] in rows and rows[e["tip"]][2] == "invalid"
            e["claims"] = sorted(set(e["claims"]) - {site} | ({site} if says else set()))
        if not e["claims"] and hsh not in done:
            log("block %d %s: no site calls it invalid any more, dropped" % (e["height"], hsh))
            del pending[hsh]


def walk_branch(net, st, hsh, e, now):
    """Queue the ancestors of an invalid tip that are in its branch. True when done."""
    if e["branch"] > MAX_BRANCH:
        log("block %d %s: branch too long to look at" % (e["height"], hsh))
        e["tries"] = MAX_TRIES
        return False
    done = {b["hash"] for b in st["blocks"]}
    at = hsh
    for height in range(e["height"], e["height"] - e["branch"] + 1, -1):
        head = get_header(net, at, height, now, (1, 0))
        if not head:
            return False
        at = head["prev"]
        if at not in st["pending"] and at not in done:
            st["pending"][at] = dict(new_entry(height - 1, e["tip"], True), claims=list(e["claims"]))
    e["branch"] = 1
    return True


def trusted(e):
    """Fit to publish, as far as we and the sites know?"""
    if e["ts"] is None or not e["claims"]:
        return False
    return e["reason"] in REASONS or len(e["claims"]) == len(SITES) and not e["proof"]


def look_into(net, st, hsh, e, now):
    """Try to get the block and find out why it was rejected. Fills in the entry."""
    if e["branch"] > 1 and not walk_branch(net, st, hsh, e, now):
        return later(e, now)
    block = None
    raw = net.get(RAW_SITE, "/api/block/%s/raw" % hsh, BLOCK_CAP)
    try:
        if raw is not None:
            block = parse_block(raw, hsh)
            need(block["height"] == e["height"], "height")
            need(FORK_TS <= block["ts"] <= now + 7200, "block time")
    except ValueError as err:
        block = None
        log("block %d %s: %s" % (e["height"], hsh, err))
    if block is None:
        log("block %d %s: no usable raw block" % (e["height"], hsh))
        head = e["ts"] is None and get_header(net, hsh, e["height"], now, (1, 0))
        if head:
            e["ts"] = head["ts"]               # enough to publish it as "unknown"
        return later(e, now)
    if e["ts"] is None or e["reward"] is None:
        e["ts"], shown = block["ts"], explorer_reward(net, hsh)
        if shown is not None and shown != block["reward"]:
            log("block %d %s: the explorer shows another reward, using the decoded one"
                % (e["height"], hsh))
        if block["reward"] <= MAX_REWARD:
            e["reward"] = block["reward"]
        else:
            log("block %d %s: claims an impossible reward, left out" % (e["height"], hsh))
    was = e.get("next", 0)
    e["reason"] = find_violation(net, block, e, st["coinbases"])
    if e["reason"] in MATURITY:
        e["early"] = early_spends(net, block, e["reason"], st["coinbases"])
    if e["reason"] == "none":
        log("block %d %s: every input checked, no rule we know was broken" % (e["height"], hsh))
    elif not e["reason"] and not (net.spent() and e["next"] > was):
        later(e, now)                          # a scan cut off by the cap is not a failed try


def publish(st, hsh, e):
    """Add the block, or replace an unknown one now that we know more."""
    reason = e["reason"] if e["reason"] in REASONS else "unknown"
    row = {"height": e["height"], "hash": hsh, "ts": e["ts"], "reason": reason}
    if e["reward"] is not None:
        row["reward_sats"] = e["reward"]
    if reason in MATURITY and e.get("early"):
        row["early_txids"], row["early_txids_complete"] = e["early"], False
    at = next((i for i, b in enumerate(st["blocks"]) if b["hash"] == hsh), None)
    if at is None:
        st["blocks"].append(row)
        log("block %d %s: published as %s" % (e["height"], hsh, reason))
    else:
        old = st["blocks"][at]
        if old["reason"] == "unknown" and e["ts"] is not None and old != row and len(row) >= len(old):
            st["blocks"][at] = row
            log("block %d %s: now %s" % (e["height"], hsh, reason))
        else:
            row = old
    if row.get("early_txids_complete") is False:
        st["early"].setdefault(hsh, {"next": 0, "missing": [], "tries": 0})
    if e["reason"]:
        del st["pending"][hsh]                 # settled; one without an answer stays for a retry


def do_invalid(net, st, tips, now, save):
    pending = st["pending"]
    order = sorted(pending, key=lambda h: (-len(pending[h]["claims"]), pending[h]["tries"],
                                           pending[h]["height"]))
    looked = 0
    for hsh in order:
        e = pending[hsh]
        public = any(b["hash"] == hsh for b in st["blocks"])
        work = e["reason"] is None and now >= e["due"] and looked < MAX_BLOCKS
        ready = not public and trusted(e) and (now >= e["due"] or not e["active"])
        if not (work or ready) or net.stuck():
            continue
        looked += work
        if not public:
            # First, so that a site calling a good block invalid costs two requests and no more.
            active = on_active_chain(net, e["height"], hsh, tips)
            e["active"] = bool(active)
            if active is not False:
                log("block %d %s: %s" % (e["height"], hsh, "on a site's active chain, not published"
                                         if active else "could not check the active chain"))
                later(e, now)
                continue
        if work:
            look_into(net, st, hsh, e, now)
        if public or trusted(e):
            publish(st, hsh, e)
        else:
            log("block %d %s: waiting, called invalid by %d of %d sites, %s"
                % (e["height"], hsh, len(e["claims"]), len(SITES),
                   "no violation found" if e["reason"] else "reason not found yet"))
        save()


def run(folder, net=None, now=None, seed=None, empty=False):
    net, now = net or Net(paused=PAUSED), int(now or time.time())
    os.makedirs(folder, exist_ok=True)
    st = load_state(folder, seed, empty, now)

    def save():
        write_atomic(os.path.join(folder, STATE_NAME), json.dumps(st, separators=(",", ":")) + "\n")

    tips = read_tips(net, st, now)
    if not tips:
        log("neither site is usable, nothing changed")
        return 0
    queue_invalid(st, tips)
    do_invalid(net, st, tips, now, save)
    do_early(net, st, save)
    st["coinbases"] = dict(list(st["coinbases"].items())[-2000:])
    # The lower tip: up to there, every site that answered has been asked.
    st["checked"] = [max(now, st["checked"][0]), min(t[0] for t in tips.values())]
    doc = build(st)
    validate(doc, now)
    save()                                     # first, so the result can always be made again
    write_atomic(os.path.join(folder, OUT_NAME), dump(doc))
    log("%d rejected blocks, %d waiting, block %d, %d requests"
        % (len(doc["blocks"]), len(st["pending"]), doc["checked_height"], net.used))
    return 0


def backfill_txids(folder, net=None, now=None):
    """Give published maturity blocks early_txids, or finish the list of those not complete.
    Nothing else changes: a block whose rule cannot be confirmed again, or whose raw block cannot
    be had, is left as it is and tried again on the next call. One raw block per block; parents
    only until the first early spend if none is known, then the first-input pass, all within the
    run's cap. What is left is carried on by the next call or the hourly run."""
    net, now = net or Net(paused=PAUSED), int(now or time.time())
    st = load_state(folder, None, False, now)

    def save():
        write_atomic(os.path.join(folder, STATE_NAME), json.dumps(st, separators=(",", ":")) + "\n")

    todo = sorted((b for b in st["blocks"] if b["reason"] in MATURITY
                   and b.get("early_txids_complete") is not True), key=lambda b: b["height"])
    looked = set()
    for b in todo:                             # oldest first, so its coinbases help the next
        if net.stuck():
            break
        looked.add(b["hash"])
        block = get_block(net, b)
        if block is None:
            continue
        if "early_txids" not in b:
            early = early_spends(net, block, b["reason"], st["coinbases"])
            if not early and find_violation(net, block, {}, st["coinbases"]) == b["reason"]:
                early = early_spends(net, block, b["reason"], st["coinbases"])
            if not early:
                log("block %d %s: no early spend found, left as it is" % (b["height"], b["hash"]))
                continue
            b["early_txids"], b["early_txids_complete"] = early, False
        if b["hash"] not in st["early"]:
            st["early"][b["hash"]] = {"next": 0, "missing": [], "tries": 0}
        advance(net, st, b, block)
        save()
    do_early(net, st, save, looked)            # none left, unless queued by the hourly run
    st["coinbases"] = dict(list(st["coinbases"].items())[-2000:])
    doc = build(st)
    validate(doc, now)
    save()
    write_atomic(os.path.join(folder, OUT_NAME), dump(doc))
    log("backfill: %d of %d maturity blocks complete, %d still being checked, %d requests"
        % (sum(b.get("early_txids_complete") is True for b in doc["blocks"]),
           sum(b["reason"] in MATURITY for b in doc["blocks"]), len(st["early"]), net.used))
    return 0


# ---- self-test -------------------------------------------------------------------------------

# Two real headers, with xor keys of 0 and 49 cleared bits, to check the hash code.
REAL_HEADERS = (
    ("0000000000000000a022d620a45e0d5fdfbe2215999c8a916444fb43dbd44f8c", 986811,
     "000000a0c629229e242aafe8c887eff0722be1e5593f495a077670880000000000000000cd40326409cb02a8f7f2"
     "1186e890519f9bdfdbe26cc39e1abc03e241b86678fb5b0c276b36b60019bf96b6327d11b8565b0c276b00000000"
     "b08cf00a01000000000000000000000009000031554d404143da69289788d3bca6b6b2d9bb0e0f00000000000000"
     "0000000000000000000000000000000000000000000000000000"),
    ("0000000000000000712601a33ac452fb04b0379d3486c2487b935780df56ca7a", 984672,
     "000000a0a8005e33bd1779e7d2411b3f7bce7243f48e34f45af1156600000000000000002c7e356317b567b18e2e"
     "1d872ecd1bba4637c66807ac17b11f23979f410f01d220e4116b26a90019a3e3996392ca207e0000000000000000"
     "b00cf00d0200000000000000000000008e01003123f852989dd021d487c85dba55a22a6160060f00000000000000"
     "0000000000000000000000000000000000000000000000000000"),
)


def _run_self_test():
    import contextlib
    import io
    import shutil
    import tempfile
    global MIN_ZEROS
    failed = 0

    def check_(label, got, want=True):
        nonlocal failed
        ok = got == want
        failed += not ok
        print("%s  %s%s" % ("ok  " if ok else "FAIL", label, "" if ok else
                            "  got %r want %r" % (got, want)))

    for hsh, height, text in REAL_HEADERS:
        head = parse_header(bytes.fromhex(text))
        check_("a real header hashes to its block hash", (head["hash"], head["height"]), (hsh, height))

    MIN_ZEROS = 0                              # test blocks have no proof of work
    NOW = 1797750000
    T = NOW - 3 * 86400
    ACTIVE = {}                                # height: hash of the good chain

    def vint(n):
        return bytes([n]) if n < 253 else b"\xfd" + n.to_bytes(2, "little")

    def tx(spends, outs=1, script=b"", value=1000):
        b = (2).to_bytes(4, "little") + vint(len(spends))
        for txid, n in spends:
            b += bytes.fromhex(txid)[::-1] + n.to_bytes(4, "little") + vint(len(script)) + script
            b += b"\xff" * 4
        b += vint(outs) + (value.to_bytes(8, "little") + b"\x01\x51") * outs + bytes(4)
        return parse_tx(b)[0], b

    def coinbase(height, value=312500000, salt=b""):
        return tx([("0" * 64, 0xffffffff)], script=b"\x03" + height.to_bytes(3, "little") + salt,
                  value=value)

    def block(height, txs, prev="11" * 32, ts=T, value=312500000, salt=b"x"):
        txs = [coinbase(height, value, salt)] + txs
        head = (bytes.fromhex("000000a0") + bytes.fromhex(prev)[::-1]
                + merkle_root([t for t, _ in txs]) + ts.to_bytes(4, "little") + bytes(56)
                + height.to_bytes(4, "little") + bytes(32))
        raw = head + vint(len(txs)) + b"".join(b for _, b in txs)
        return parse_header(head)["hash"], raw

    class World:
        """Two fake explorers."""
        def __init__(self, top=986900):
            self.blocks, self.txs, self.down, self.noraw = {}, {}, set(), set()
            self.special, self.log, self.top = {}, [], top
            self.tips = [{}, {}]
            self.active = {}

        def add(self, blk, height, sites=(0, 1), branch=1, status="invalid"):
            hsh, raw = blk
            self.blocks[hsh] = raw
            for s in sites:
                self.tips[s][hsh] = {"height": height, "hash": hsh, "branchlen": branch,
                                     "status": status}
            return hsh

        def coin(self, height):
            txid, raw = coinbase(height, salt=b"c")
            self.txs[txid] = raw
            return txid

        def plain(self, i):
            txid, raw = tx([("%064x" % (i + 1), 0)])
            self.txs[txid] = raw
            return txid

        def at(self, height):
            return self.active.get(height, "%064x" % (height << 8))

        def __call__(self, url, cap):
            self.log.append(url)
            site = next(i for i, s in enumerate(SITES) if url.startswith(s))
            path = url[len(SITES[site]):]
            if (site, path) in self.special:
                out = self.special[site, path]
                if isinstance(out, Exception):
                    raise out
                return out
            if site in self.down:
                raise TimeoutError
            if path == "/api/v1/chain-tips":
                rows = list(self.tips[site].values())
                rows.append({"height": self.top, "hash": self.at(self.top), "branchlen": 0,
                             "status": "active"})
                return 200, json.dumps(rows).encode()
            f = path.split("/")
            if f[2] == "block-height":
                return 200, self.at(int(f[3])).encode()
            if f[2] == "tx" and f[3] in self.txs:
                return 200, self.txs[f[3]]
            hsh = f[4] if f[2] == "v1" else f[3]
            if hsh in self.blocks and f[2] == "v1":
                raw = self.blocks[hsh]
                _, _, value, _, _ = parse_tx(raw, 165)
                return 200, json.dumps({"id": hsh, "extras": {"header": raw[:164].hex(),
                                                              "reward": value}}).encode()
            if hsh in self.blocks and site == RAW_SITE:
                if f[4] == "header":
                    return 200, self.blocks[hsh][:164].hex().encode()
                if f[4] == "raw" and hsh not in self.noraw:
                    return 200, self.blocks[hsh]
            return (500, b"") if site else (404, b"")

    tmp = tempfile.mkdtemp()
    dirs = (os.path.join(tmp, str(i)) for i in range(1000))
    logged = io.StringIO()

    def go(folder, world, now=NOW, cap=MAX_REQUESTS, paused=(), **kw):
        net = Net(world, sleep=lambda s: None, max_requests=cap, paused=paused)
        with contextlib.redirect_stderr(logged):
            rc = run(folder, net, now, **kw)
        path = os.path.join(folder, OUT_NAME)
        return rc, read_json(path) if os.path.exists(path) else None

    def fresh(world, **kw):
        folder = next(dirs)
        return folder, go(folder, world, empty=True, **kw)[1]

    def rows(doc):
        return [(b["height"], b["reason"], b.get("reward_sats")) for b in doc["blocks"]]

    def rule_for(height, coin, ts=T, mediantime=None):
        w = World()
        spend = tx([(w.plain(1), 0), (w.coin(coin), 0)])
        b = block(height, [spend], ts=ts)
        if mediantime is not None:
            for s in (0, 1):
                w.special[s, "/api/v1/block/" + w.at(coin - 1)] = (
                    200, json.dumps({"id": w.at(coin - 1), "mediantime": mediantime}).encode())
        return find_violation(Net(w, sleep=lambda s: None), parse_block(b[1], b[0]), {}, {})

    try:
        # --- the rules, at their edges ---
        for height, coin, want in (
                (973540, 973440, "maturity45"), (973540, 973439, "none"),
                (979918, 973440, "maturity45"), (979919, 973440, "maturity45"),
                (979920, 973441, "none"), (979920, 979918, "none"),
                (979919, 979919, "maturity180"), (979920, 979919, "maturity180"),
                (979919 + 25919, 979919, "maturity180"), (979919 + 25920, 979919, "none"),
                (986811, 980000, "maturity180")):
            # 979919 spending 979919 can only be a fake coinbase; the 45-day rule is hit first
            want = "maturity45" if (height, coin) == (979919, 979919) else want
            check_("block %d spending the reward of %d: %s" % (height, coin, want),
                   rule_for(height, coin), want)
        late = RDTS_EXPIRY + 86400
        check_("after the expiry, a reward mined before it is still locked",
               rule_for(1040000, 1030000, late, RDTS_EXPIRY - 1), "maturity180")
        check_("after the expiry, a reward mined after it is not",
               rule_for(1040000, 1030000, late, RDTS_EXPIRY), "none")
        check_("after the expiry and no median time: not decided",
               rule_for(1040000, 1030000, late), None)
        a, b = tx([("ab" * 32, 1), ("cd" * 32, 0)]), tx([("ab" * 32, 1)])
        c = tx([("ab" * 32, 0)])
        check_("double spend across two transactions", double_spend([[("ab", 1)], [("ab", 1)]]))
        check_("two outputs of one transaction are not a double spend",
               double_spend([[("ab", 1)], [("ab", 0)]]), False)

        # --- decoding refuses what does not add up ---
        hsh, raw = block(986000, [a, c])

        def refused(raw, want=hsh):
            try:
                parse_block(raw, want)
            except ValueError:
                return True
            return False
        check_("a good block parses", refused(raw), False)
        for label, bad in (("truncated", raw[:-9]), ("trailing bytes", raw + b"\0"), ("empty", b""),
                           ("a changed output", raw[:-5] + b"\x52" + raw[-4:]),
                           ("header only", raw[:164]), ("html", b"<html>" * 100),
                           ("huge count", raw[:164] + b"\xff" + b"\xff" * 8 + raw[165:])):
            check_("block refused: " + label, refused(bad))
        check_("block refused: another hash", refused(raw, "22" * 32))
        twice = block(986000, [a, c, c])       # same merkle root as [a, c]
        check_("block refused: last transaction repeated, same merkle root",
               (parse_header(twice[1])["root"] == parse_header(raw)["root"], refused(twice[1], twice[0])),
               (True, True))

        # --- a normal run ---
        w = World()
        early = tx([(w.coin(980000), 0)])
        w.add(block(985000, [tx([(w.plain(1), 0)]), early]), 985000)
        w.add(block(975000, [a, b]), 975000)
        w.add(block(985100, [tx([(w.plain(2), 0)])], salt=b"u"), 985100)
        w.add(block(961982, [], salt=b"o"), 961982, (0,), 351)
        w.add(block(973445, [], salt=b"p"), 973445, (0, 1), 8)
        w.add(block(985200, []), 985200, (0, 1), status="valid-headers")
        w.add(block(985300, []), 985300, (1,), status="valid-fork")
        w.add(block(985400, []), 985400, (0, 1), status="headers-only")
        folder, doc = fresh(w)
        check_("only invalid tips count: three blocks, three reasons", rows(doc), [
            (975000, "double-spend", 312500000), (985000, "maturity180", 312500000),
            (985100, "unknown", 312500000)])
        check_("checked time and height", (doc["checked_ts"], doc["checked_height"]), (NOW, 986900))
        before = len(w.log)
        _, again = go(folder, w, NOW + 3600)
        check_("a second run changes only the time",
               dict(again, checked_ts=0) == dict(doc, checked_ts=0))
        check_("and asks for nothing but the tips", len(w.log) - before, 2)

        # --- and nothing is dropped ---
        kept = doc["blocks"]
        w.tips = [{}, {}]
        _, doc = go(folder, w, NOW + 9000)
        check_("sites stop listing everything: the blocks stay", doc["blocks"], kept)

        # --- one site calls it invalid, the other a valid fork ---
        for good, want in ((False, [(985000, "maturity180", 312500000)]), (True, [])):
            w = World()
            spend = tx([(w.plain(1) if good else w.coin(980000), 0)])
            both = block(985000, [spend])
            w.add(both, 985000, (0,), status="valid-headers")
            w.add(both, 985000, (1,))
            check_("invalid on one site, valid-headers on the other, violation %s: %s"
                   % (("not found", "waits") if good else ("found", "published")),
                   rows(fresh(w)[1]), want)

        # --- who to believe ---
        def one(sites, good, **kw):
            w = World()
            spend = tx([(w.plain(1) if good else w.coin(980000), 0)])
            hsh = w.add(block(985000, [spend]), 985000, sites, **kw)
            return w, hsh
        for site in (0, 1):
            w, hsh = one((site,), False)
            check_("only site %d says invalid, violation found: published" % site,
                   rows(fresh(w)[1]), [(985000, "maturity180", 312500000)])
            w, hsh = one((site,), True)
            folder, doc = fresh(w)
            check_("only site %d says invalid, no violation: waits" % site,
                   (rows(doc), list(read_json(os.path.join(folder, STATE_NAME))["pending"])), ([], [hsh]))
            w.tips[1 - site] = dict(w.tips[site])
            check_("  the other one agrees later: published as unknown",
                   rows(go(folder, w, NOW + 3600)[1]), [(985000, "unknown", 312500000)])
            w, hsh = one((site,), False)
            for liar in (0, 1):
                w.active = {985000: hsh}
            folder, doc = fresh(w)
            check_("site %d calls an active block invalid: not published, not downloaded" % site,
                   (rows(doc), any("/raw" in u for u in w.log)), ([], False))
            w.tips[site] = {}
            go(folder, w, NOW + 3600)
            check_("  and forgotten when it stops",
                   read_json(os.path.join(folder, STATE_NAME))["pending"], {})
        w, hsh = one((0, 1), False)
        w.special[0, "/api/block-height/985000"] = (200, hsh.encode())
        check_("on one site's active chain only: still not published", rows(fresh(w)[1]), [])
        w.special[0, "/api/block-height/985000"] = (500, b"")
        check_("active chain cannot be checked: waits", rows(fresh(w)[1]), [])

        # --- longer branches ---
        w = World()
        bad = block(985000, [tx([(w.coin(980000), 0)])])
        child = block(985001, [tx([(w.plain(3), 0)])], prev=bad[0])
        w.blocks[bad[0]] = bad[1]
        w.add(child, 985001, (0, 1), 2)
        folder, doc = fresh(w)
        _, doc = go(folder, w, NOW + 3600)
        check_("the bad block under an invalid tip is found, its child is not counted",
               rows(doc), [(985000, "maturity180", 312500000)])
        w.add(block(985050, [], salt=b"l"), 985050, (0, 1), 11)
        check_("a branch over the limit is left alone", len(rows(go(folder, w, NOW + 7200)[1])), 1)

        # --- a paused site ---
        w, hsh = one((0, 1), False)
        folder, doc = fresh(w, paused=(0,))
        check_("one site paused, violation found: published", rows(doc),
               [(985000, "maturity180", 312500000)])
        check_("a paused site is never asked", [u for u in w.log if u.startswith(SITES[0])], [])
        w, hsh = one((0, 1), False)
        w.noraw.add(hsh)
        folder, doc = fresh(w, paused=(0,))
        check_("one site paused, reason unknown: not published", rows(doc), [])
        check_("no longer paused: published", rows(go(folder, w, NOW + 3600)[1]),
               [(985000, "unknown", None)])

        # --- raw block or parents missing ---
        w, hsh = one((0, 1), False)
        w.noraw.add(hsh)
        folder, doc = fresh(w)
        check_("no raw block, both say invalid: unknown, and no reward key at all",
               (rows(doc), "reward_sats" in doc["blocks"][0]), ([(985000, "unknown", None)], False))
        check_("the unknown reason is described", doc["reasons"].get("unknown"), REASONS["unknown"])
        w.noraw.clear()
        check_("raw block turns up later: upgraded", rows(go(folder, w, NOW + 3600)[1]),
               [(985000, "maturity180", 312500000)])
        w, hsh = one((0, 1), False)
        hidden = dict(w.txs)
        w.txs.clear()
        folder, doc = fresh(w)
        check_("parent not found: unknown, never a guess", rows(doc), [(985000, "unknown", 312500000)])
        n = 0
        for i in range(60):
            before, w.top = len(w.log), w.top + 1
            go(folder, w, NOW + (i + 1) * 86400)
            n += len(w.log) - before > 2
        check_("retries stop", n, MAX_TRIES - 1)
        w.txs = {t: tx([("99" * 32, 7)])[1] for t in hidden}
        check_("a parent that is not the one asked for is not believed", rows(fresh(w)[1]),
               [(985000, "unknown", 312500000)])
        w, hsh = one((0, 1), False)
        w.blocks[hsh] = w.blocks[hsh][:-5] + b"\x52" + w.blocks[hsh][-4:]
        check_("a doctored raw block is not believed", rows(fresh(w)[1]), [(985000, "unknown", None)])
        w = World()
        w.add(block(985000, [], value=1 << 62), 985000)
        check_("an impossible reward is left out", rows(fresh(w)[1]), [(985000, "unknown", None)])

        # --- cut off and carried on ---
        w = World()
        w.add(block(985000, [tx([(w.plain(i), 0) for i in range(200)] + [(w.coin(980000), 0)])]), 985000)
        folder, doc = fresh(w, cap=70)
        first = rows(doc)
        runs = 1
        while rows(doc)[0][1] == "unknown" and runs < 20:
            _, doc = go(folder, w, NOW + runs * 60, cap=70)
            runs += 1
        check_("a long scan goes on over several runs", (first[0][1], rows(doc)[0][1], runs < 8),
               ("unknown", "maturity180", True))
        w, hsh = one((0, 1), False)

        class Killed(BaseException):
            pass
        world_call = w.__call__

        def dies(url, cap):
            if "/api/tx/" in url:
                raise Killed
            return world_call(url, cap)
        folder = next(dirs)
        try:
            go(folder, dies, empty=True)
            died = False
        except Killed:
            died = True
        check_("killed half way: no result file, no damage",
               (died, rows(go(folder, w, empty=True)[1])), (True, [(985000, "maturity180", 312500000)]))

        # --- sites down or talking nonsense ---
        w, hsh = one((0, 1), False)
        folder, doc = fresh(w)
        path = os.path.join(folder, OUT_NAME)
        whole = open(path, "rb").read()
        w.down = {0, 1}
        check_("both down: exit 0, file untouched",
               (go(folder, w, NOW + 3600)[0], open(path, "rb").read() == whole), (0, True))
        w.down = {1}
        check_("one down: time still moves on", go(folder, w, NOW + 7200)[1]["checked_ts"], NOW + 7200)
        w.down = set()
        tip = {"height": 986900, "hash": "0" * 64, "branchlen": 0, "status": "active"}
        for label, bad in (
                ("html", b"<html>"), ("not a list", b"{}"), ("empty list", b"[]"), ("null", b"null"),
                ("deep nesting", b"[" * 200000), ("no active tip", b'[{"height":1}]'),
                ("bad hash", json.dumps([tip, dict(tip, hash="x", status="invalid")]).encode()),
                ("float height", json.dumps([dict(tip, height=986900.5)]).encode()),
                ("bool height", json.dumps([dict(tip, height=True)]).encode()),
                ("huge height", json.dumps([dict(tip, height=10 ** 30)]).encode()),
                ("two active", json.dumps([tip, dict(tip, hash="1" * 64)]).encode()),
                ("same hash twice", json.dumps([tip, tip]).encode()),
                ("too many rows", json.dumps([dict(tip, hash="%064x" % i, status="invalid")
                                              for i in range(MAX_TIPS + 1)]).encode())):
            for s in (0, 1):
                w.special[s, "/api/v1/chain-tips"] = (200, bad)
            now_file = open(path, "rb").read()
            check_("tips %s: file untouched" % label,
                   (go(folder, w, NOW + 9000)[0], open(path, "rb").read() == now_file), (0, True))
        w.special.clear()
        check_("a site whose tip stands still is ignored",
               (go(folder, w, NOW + 7200 + STUCK)[1]["checked_ts"] < NOW + 7200 + STUCK,
                go(folder, w, NOW + 8 * 3600 + STUCK)[1]["checked_ts"] < NOW + 8 * 3600), (True, True))
        w.top += 1
        check_("until it moves", go(folder, w, NOW + 9 * 3600 + STUCK)[1]["checked_height"], 986901)
        w = World()
        for i in range(MAX_PENDING + 50):
            w.tips[0]["%064x" % (i + 7)] = {"height": 985000, "hash": "%064x" % (i + 7),
                                            "branchlen": 1, "status": "invalid"}
        check_("a flood of made-up invalid blocks: nothing published, few requests",
               (rows(fresh(w)[1]), len(w.log) < 60), ([], True))

        # --- seeding ---
        w, hsh = one((0, 1), False)
        seed = fresh(World())[1]
        mine = {"height": 973500, "hash": "77" * 32, "ts": 1790053395, "reason": "by-hand",
                "reward_sats": 5}
        seed["blocks"], seed["reasons"]["by-hand"] = [mine], {"label": "x", "text": "y"}
        seed["marks"] = [{"height": 1, "ts": FORK_TS + 1, "label": "mine"}]
        src = os.path.join(tmp, "seed.json")
        write_atomic(src, dump(seed))
        folder = next(dirs)
        _, doc = go(folder, w, seed=src)
        check_("seeded: the old block, reason and mark are kept exactly",
               (doc["blocks"][0], doc["reasons"]["by-hand"], doc["marks"], len(doc["blocks"])),
               (mine, seed["reasons"]["by-hand"], seed["marks"], 2))
        for label, junk in (("truncated", b'{"format":'), ("empty", b""), ("not ours", b"{}"),
                            ("a list", b"[]")):
            with open(os.path.join(folder, STATE_NAME), "wb") as fh:
                fh.write(junk)
            check_("state %s: starts again from the last result" % label,
                   go(folder, w, NOW + 60)[1]["blocks"], doc["blocks"])
        try:
            go(next(dirs), w)
            stopped = False
        except ValueError:
            stopped = True
        check_("nothing to start from: refuses", stopped)

        # --- the gate ---
        out, pub = os.path.join(folder, OUT_NAME), os.path.join(tmp, "pub.json")

        def gate(change_new=None, change_old=None):
            new, old = read_json(out), read_json(out)
            if change_new:
                change_new(new)
            if change_old:
                change_old(old)
            write_atomic(src, dump(new))
            write_atomic(pub, dump(old))
            try:
                with contextlib.redirect_stderr(logged):
                    return check(src, pub)
            except (ValueError, KeyError, TypeError):
                return "refused"
        good = read_json(out)
        check_("the gate passes a good file unchanged", gate(), good)
        check_("a block missing from the new file is kept",
               gate(lambda d: d["blocks"].pop(0))["blocks"], good["blocks"])
        check_("a reason or reward changed in the new file does not go out",
               gate(lambda d: (d["blocks"][1].update(reason="double-spend", reward_sats=1),
                               d["blocks"][1].pop("early_txids"),
                               d["blocks"][1].pop("early_txids_complete")))["blocks"],
               good["blocks"])

        def unknown(d):
            d["reasons"]["unknown"] = REASONS["unknown"]
            d["blocks"][1].update(reason="unknown")
            d["blocks"][1].pop("reward_sats")
            d["blocks"][1].pop("early_txids")
            d["blocks"][1].pop("early_txids_complete")
        check_("a published unknown gets its reason", gate(None, unknown)["blocks"], good["blocks"])
        check_("but a known one never becomes unknown", gate(unknown)["blocks"], good["blocks"])
        for label, change in (
                ("an extra key", lambda d: d.update(x=1)),
                ("an extra block key", lambda d: d["blocks"][0].update(pool="x")),
                ("text that is not ours", lambda d: d.update(source="hello")),
                ("a new label", lambda d: d["reasons"]["maturity45"].update(label="<b>")),
                ("an unknown reason id", lambda d: d["blocks"][0].update(reason="zz")),
                ("a bad hash", lambda d: d["blocks"][0].update(hash="zz")),
                ("a reward of null", lambda d: d["blocks"][0].update(reward_sats=None)),
                ("the same block twice", lambda d: d["blocks"].append(d["blocks"][0])),
                ("an older check", lambda d: d.update(checked_ts=d["checked_ts"] - 1)),
                ("missing blocks", lambda d: d.pop("blocks"))):
            check_("the gate refuses " + label, gate(change), "refused")
        write_atomic(src, dump(good))
        write_atomic(pub, "{broken")
        with contextlib.redirect_stderr(logged):
            try:
                got = check(src, pub)
            except ValueError:
                got = "refused"                # its hand-made strings are now unknown
        check_("a broken published file lends no text", got, "refused")

        # --- nothing from a site gets out ---
        w, hsh = one((0, 1), True)
        for s in (0, 1):
            w.tips[s][hsh]["pool"] = "EVIL"
            w.special[s, "/api/block/%s/raw" % hsh] = (200, b"EVIL")
            w.special[s, "/api/block/%s/header" % hsh] = (200, b"EVIL")
            w.special[s, "/api/v1/block/" + hsh] = (200, b'{"extras":{"header":"EVIL"}}')
            w.tips[s]["EVIL"] = {"height": 985001, "hash": "ee" * 32, "branchlen": 1, "status": "EVIL"}
        folder, doc = fresh(w)
        check_("no text from a site in the files or the log",
               ("EVIL" in dump(doc) + logged.getvalue(), rows(doc)), (False, []))

        # --- early_txids: the early spends of a maturity block ---
        def early_of(doc, height):
            return next((b.get("early_txids"), b.get("early_txids_complete"))
                        for b in doc["blocks"] if b["height"] == height)
        w = World()
        c1, c2, c3 = w.coin(980000), w.coin(980001), w.coin(980002)
        e1 = tx([(c1, 0)])
        e2 = tx([(w.plain(5), 0), (c2, 0), (c3, 0)])     # the young coinbase is not its first input
        e3 = tx([(w.coin(975000), 0)])                   # before the 180-day rule: not early
        e5 = tx([(w.coin(980005), 0), (w.plain(9), 0)])
        p1, p2 = tx([(w.plain(6), 0)]), tx([(w.plain(7), 0)])
        w.add(block(985000, [p1, e1, p2, e2, e3, e5]), 985000)
        w.add(block(975000, [a, b], salt=b"d"), 975000)
        w.add(block(985100, [tx([(w.plain(8), 0)])], salt=b"u"), 985100)
        folder, doc = fresh(w)
        check_("early spends in block order, several in one block, others left out, complete",
               early_of(doc, 985000), ([e1[0], e2[0], e5[0]], True))
        check_("no early_txids for a double spend or an unknown reason",
               [sorted(b) for b in doc["blocks"] if b["reason"] != "maturity180"],
               [["hash", "height", "reason", "reward_sats", "ts"]] * 2)
        # Known spends mined again, with a new one spending another young coinbase.
        e4 = tx([(w.coin(980003), 0)])
        w.add(block(985200, [e4, e2, e1], salt=b"again"), 985200)
        before = len(w.log)
        _, doc = go(folder, w, NOW + 3600)
        check_("repeat plus a new spend: the new one is found too, two first parents asked",
               (early_of(doc, 985200), sum("/api/tx/" in u for u in w.log[before:])),
               (([e4[0], e2[0], e1[0]], True), 2))
        e6 = tx([(w.plain(10), 0), (w.coin(980020), 0)])
        w.add(block(985050, [e6, e1], salt=b"second"), 985050)
        _, doc = go(folder, w, NOW + 3700)
        check_("complete means first inputs: a young coinbase behind an ordinary one is missed",
               early_of(doc, 985050), ([e1[0]], True))
        # A big block: the pass is spread over runs, the list only grows, the gate takes each step.
        lots = [tx([(w.coin(981000 + i), 0)]) for i in range(MAX_EARLY + 20)]
        many = tx([(w.coin(980010 + i), 0) for i in range(3)])
        hsh = w.add(block(985300, lots + [many], salt=b"lots"), 985300)
        steps, prev = [], None
        for i in range(12):
            _, doc = go(folder, w, NOW + 7200 + i * 3600, cap=50)
            steps.append(early_of(doc, 985300))
            if prev:
                write_atomic(src, dump(doc))
                write_atomic(pub, dump(prev))
                with contextlib.redirect_stderr(logged):
                    if check(src, pub)["blocks"] != doc["blocks"]:
                        steps.append("the gate kept the older list")
            prev = doc
            if steps[-1][1]:
                break
        check_("a big block: incomplete at first, complete after a few runs",
               (steps[0][1], steps[-1][1], 2 < len(steps) < 8), (False, True, True))
        check_("  the list grows (or, when full, moves to earlier txids), the gate passes every step",
               all(set(x[0]) <= set(y[0]) or len(y[0]) == MAX_EARLY
                   for x, y in zip(steps, steps[1:])), True)
        check_("  capped at %d: the first ones in block order" % MAX_EARLY,
               steps[-1][0], [t for t, _ in lots[:MAX_EARLY]])
        full = doc

        # The same list whatever order the spends are found in: threads answered in random order.
        import random
        rng = random.Random(7)

        def big_world(jitter):
            v = World()
            mine = [tx([(v.coin(981000 + i), 0)]) for i in range(MAX_EARLY + 20)]
            mine.append(tx([(v.coin(980010 + i), 0) for i in range(3)]))
            v.add(block(985300, mine, salt=b"lots"), 985300)

            def call(url, cap):
                if jitter:
                    time.sleep(rng.random() / 500)
                return v(url, cap)
            return call, [t for t, _ in mine[:MAX_EARLY]]
        got = []
        for jitter in (False, True, True, True):
            call, first = big_world(jitter)
            vf = next(dirs)
            for i in range(15):
                _, vd = go(vf, call, NOW + i * 3600, cap=50, **({"empty": True} if not i else {}))
                if early_of(vd, 985300)[1]:
                    break
            got.append(early_of(vd, 985300))
        check_("  threads answering in random order give the same first %d" % MAX_EARLY,
               got, [(first, True)] * 4)

        # --- backfill: old blocks get early_txids, nothing else changes ---
        bare = json.loads(dump(full))
        for blk in bare["blocks"]:
            blk.pop("early_txids", None)
            blk.pop("early_txids_complete", None)
        bare["blocks"].append({"height": 984000, "hash": "66" * 32, "ts": T - 9000,
                               "reason": "maturity180", "reward_sats": 7})     # no raw block
        bf = next(dirs)
        os.makedirs(bf)
        write_atomic(os.path.join(bf, OUT_NAME), dump(bare))

        def backfill(world, cap=MAX_REQUESTS):
            net = Net(world, sleep=lambda s: None, max_requests=cap)
            with contextlib.redirect_stderr(logged):
                rc = backfill_txids(bf, net, NOW + 99000)
            return rc, read_json(os.path.join(bf, OUT_NAME))
        want = json.loads(dump(full))
        want["blocks"].insert(1, bare["blocks"][-1])
        rc, part = backfill(w, cap=60)
        check_("backfill with a small cap: some lists incomplete, nothing else changed",
               (rc, part["checked_ts"], any(b.get("early_txids_complete") is False
                                            for b in part["blocks"]),
                [{k: v for k, v in b.items() if not k.startswith("early")} for b in part["blocks"]]),
               (0, bare["checked_ts"], True,
                [{k: v for k, v in b.items() if not k.startswith("early")} for b in want["blocks"]]))
        prev, grew, n = part, True, 0
        while any(b.get("early_txids_complete") is False for b in prev["blocks"]) and n < 20:
            _, nxt = backfill(w, cap=60)
            grew &= all(set(x.get("early_txids", [])) <= set(y.get("early_txids", []))
                        or len(y.get("early_txids", [])) == MAX_EARLY
                        for x, y in zip(prev["blocks"], nxt["blocks"]))
            prev, n = nxt, n + 1
        check_("backfill run again until done: lists grow, same result as the hourly run",
               (grew, prev), (True, want))
        whole = open(os.path.join(bf, OUT_NAME), "rb").read()
        before = len(w.log)
        backfill(w)
        check_("backfill once complete: byte for byte the same, only the block without a raw one asked",
               (open(os.path.join(bf, OUT_NAME), "rb").read() == whole,
                [u.rsplit("/", 2)[-2][:4] for u in w.log[before:]]), (True, ["6666"]))
        # A partial backfill is carried on by the hourly run.
        write_atomic(os.path.join(bf, STATE_NAME), "")
        write_atomic(os.path.join(bf, OUT_NAME), dump(bare))
        backfill(w, cap=60)
        for i in range(12):
            _, got = go(bf, w, NOW + 99000 + i * 3600, cap=60)
            if not any(b.get("early_txids_complete") is False for b in got["blocks"]):
                break
        check_("a partial backfill is finished by the hourly runs", got["blocks"], want["blocks"])
        hide = json.loads(dump(bare))
        hide["blocks"] = [dict(hide["blocks"][1], hash=w.add(block(985000, [p1]), 985000))]
        write_atomic(os.path.join(bf, STATE_NAME), "")
        write_atomic(os.path.join(bf, OUT_NAME), dump(hide))
        _, got = backfill(w)
        check_("backfill: a block where no early spend turns up is left as it was",
               got["blocks"], hide["blocks"])

        # --- the gate and early_txids ---
        pub, new = os.path.join(tmp, "pub2.json"), os.path.join(tmp, "new2.json")

        def gate2(newdoc, olddoc):
            write_atomic(new, dump(newdoc))
            write_atomic(pub, dump(olddoc))
            try:
                with contextlib.redirect_stderr(logged):
                    return check(new, pub)
            except ValueError:
                return "refused"
        check_("the gate lets early_txids be added to published blocks", gate2(want, bare), want)

        NULL = object()

        def at(doc, height, **kw):
            doc = json.loads(dump(doc))
            row = next(b for b in doc["blocks"] if b["height"] == height)
            for k, v in kw.items():
                if v is None:
                    row.pop(k, None)
                else:
                    row[k] = None if v is NULL else v
            return doc
        big = early_of(want, 985300)[0]
        short = at(want, 985300, early_txids=big[:10], early_txids_complete=False)
        check_("a fuller, complete list replaces a published partial one", gate2(want, short), want)
        check_("complete never goes back to false",
               gate2(at(want, 985300, early_txids_complete=False), want), want)
        check_("a list that lost a txid does not replace the published one",
               gate2(short, at(want, 985300, early_txids=big[5:15], early_txids_complete=False)),
               at(want, 985300, early_txids=big[5:15], early_txids_complete=False))
        wrong = at(want, 985300, early_txids=big[:90] + [t for t, _ in lots[MAX_EARLY:MAX_EARLY + 10]],
                   early_txids_complete=True)
        check_("a published wrong %d (complete) gives way to the first %d in block order"
               % (MAX_EARLY, MAX_EARLY), gate2(want, wrong), want)
        write_atomic(os.path.join(bf, STATE_NAME), "")
        fixed = at(want, 985300)
        fixed["blocks"] = [b_ for b_ in fixed["blocks"] if b_["height"] != 984000]
        part = at(wrong, 985300, early_txids_complete=False)
        part["blocks"] = [b_ for b_ in part["blocks"] if b_["height"] != 984000]
        write_atomic(os.path.join(bf, OUT_NAME), dump(part))
        _, got = backfill(w)
        check_("backfill turns a wrong %d into the first %d in block order" % (MAX_EARLY, MAX_EARLY),
               got["blocks"], fixed["blocks"])
        for label, kw in (("an empty list", {"early_txids": []}), ("a string", {"early_txids": "ab" * 32}),
                          ("null", {"early_txids": NULL}), ("a null entry", {"early_txids": [None]}),
                          ("upper case", {"early_txids": ["AB" * 32]}),
                          ("short", {"early_txids": ["ab" * 31]}), ("a number", {"early_txids": [5]}),
                          ("the same txid twice", {"early_txids": ["ab" * 32] * 2}),
                          ("over %d" % MAX_EARLY,
                           {"early_txids": ["%064x" % i for i in range(MAX_EARLY + 1)]}),
                          ("complete without a list", {"early_txids": None}),
                          ("complete as a string", {"early_txids_complete": "yes"}),
                          ("complete as 1", {"early_txids_complete": 1}),
                          ("complete null", {"early_txids_complete": NULL})):
            check_("the gate refuses early_txids: " + label, gate2(at(want, 985000, **kw), want),
                   "refused")
        check_("the gate refuses early_txids on a block that is not a maturity one",
               gate2(at(want, 975000, early_txids=["ab" * 32]), want), "refused")
        check_("the gate takes %d" % MAX_EARLY, len(early_of(gate2(
            at(want, 985000, early_txids=["%064x" % i for i in range(MAX_EARLY)]),
            at(want, 985000, early_txids=None, early_txids_complete=None)), 985000)[0]), MAX_EARLY)

        # --- the real request code, against a local server ---
        import http.server

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                kind = self.path.rsplit("/", 1)[1]
                self.send_response(302 if kind == "moved" else 404 if kind == "gone" else 200)
                if kind == "moved":
                    self.send_header("Location", "http://127.0.0.1:1/api/x")
                body = b"x" * (5000 if kind == "big" else 10)
                self.send_header("Content-Length", str(50 if kind == "short" else len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        sites = SITES
        globals()["SITES"] = ("http://127.0.0.1:%d" % srv.server_port, sites[1])

        def fetch(kind):
            try:
                return http_get(SITES[0] + "/api/" + kind, 1000)
            except Exception as e:
                return type(e).__name__
        try:
            check_("a plain answer", fetch("ok"), (200, b"x" * 10))
            check_("not found", fetch("gone"), (404, b""))
            check_("a redirect is not followed", fetch("moved"), (302, b""))
            check_("an answer over the cap is refused", fetch("big"), "ValueError")
            check_("an answer cut short is refused", fetch("short"), "ValueError")
        finally:
            globals()["SITES"] = sites
            srv.shutdown()
            srv.server_close()
    finally:
        MIN_ZEROS = 13
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n%s" % ("ALL PASS" if not failed else "%d FAILED" % failed))
    return 1 if failed else 0


def main(argv):
    folder, seed, empty, backfill = DEFAULT_DIR, None, False, False
    try:
        if argv == ["--self-test"]:
            return _run_self_test()
        if argv and argv[0] == "--check" and len(argv) in (2, 3):
            sys.stdout.write(dump(check(*argv[1:])))
            return 0
        while argv:
            if argv[0] == "--start-empty":
                empty, argv = True, argv[1:]
            elif argv[0] == "--backfill-txids":
                backfill, argv = True, argv[1:]
            elif argv[0] in ("--dir", "--seed") and len(argv) > 1:
                folder, seed = (argv[1], seed) if argv[0] == "--dir" else (folder, argv[1])
                argv = argv[2:]
            else:
                log("usage: rejected-fetch.py [--dir DIR] [--seed FILE | --start-empty] | "
                    "[--dir DIR] --backfill-txids | --check FILE [PUBLISHED] | --self-test")
                return 2
        if backfill:
            if seed or empty:
                log("--backfill-txids works on DIR only, no --seed or --start-empty")
                return 2
            return backfill_txids(folder)
        return run(folder, seed=seed, empty=empty)
    except Exception as e:                     # the files are as they were
        log("%s: %s" % (type(e).__name__, e))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
