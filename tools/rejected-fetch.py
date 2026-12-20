#!/usr/bin/env python3
"""Keep rejected-blocks.json current: blocks the network's nodes rejected, why, and lost races.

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

Lost races are blocks in valid-headers or valid-fork branches since BLAKE2b started: valid as far
as the sites know, but another block won that height. They count once they are RACE_DEPTH blocks
deep, every block of a branch counts, and branches over MAX_BRANCH are a chain split and ignored.
The node behind a site may never have checked them fully, so do not call them proven valid.

Only numbers, hashes and the fixed strings below are ever written; no text from a site is, in the
output or in the log. If neither site answers, the files are left alone and the exit code is 0.

  rejected-fetch.py [--dir DIR] [--seed FILE | --start-empty]   one run; DIR holds state.json and
                                         rejected-blocks.json. The first run needs the published
                                         file, in DIR or as --seed.
  rejected-fetch.py --check FILE [PUBLISHED]   validate, merge so nothing published is lost, print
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
MAX_BLOCKS, MAX_RACES = 8, 40                  # looked at per run
MAX_PENDING, MAX_RACE_STATE = 300, 5000
MAX_TRIES, QUICK_TRIES = 30, 6                 # hourly at first, then daily, then give up
MAX_BRANCH, RACE_DEPTH = 10, 6
STUCK = 6 * 3600                               # a site whose tip stands still this long is ignored
CHUNK = 30

SOURCE = ("invalid chain tips listed by two public block explorers, checked hourly; "
          "each block decoded by this script")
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
_DAY = re.compile(r"\d{4}-\d\d-\d\d")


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
    """{ts, height, reward, coinbase, txs: [[(txid, n) spent]]}, or ValueError."""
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
            "txs": txs}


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
                 max_requests=MAX_REQUESTS):
        self.opener, self.sleep, self.clock = opener, sleep, clock
        self.left, self.stop = max_requests, clock() + MAX_SECONDS
        self.used, self.fails, self.off = 0, [0] * len(SITES), set()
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
        for txid, height in zip(txids, heights):
            if height is None:
                missing.append(txid)
            elif height:
                coinbases[txid] = height
                try:
                    rule = broken_rule(net, block, height)
                except LookupError:
                    missing.append(txid)
                    continue
                if rule:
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
            "races": {}, "race_todo": {}, "coinbases": {}, "sites": {}}


def load_state(folder, seed, empty, now):
    try:
        st = read_json(os.path.join(folder, STATE_NAME))
        need(isinstance(st, dict) and st.get("format") == STATE_FORMAT, "state")
        validate(build(st), now)
        need(all(isinstance(st[k], dict) for k in ("pending", "race_todo", "coinbases", "sites"))
             and all(set(new_entry(0, "", False)) <= set(e) for e in st["pending"].values()),
             "state")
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
    days = {}
    for _, ts in st["races"].values():
        day = time.strftime("%Y-%m-%d", time.gmtime(ts))
        days[day] = days.get(day, 0) + 1
    reasons = dict(st["reasons"])
    for b in st["blocks"]:
        if b["reason"] not in reasons:
            reasons[b["reason"]] = REASONS[b["reason"]]
    return {"checked_ts": st["checked"][0], "checked_height": st["checked"][1],
            "since_height": SINCE, "source": SOURCE, "reasons": reasons, "marks": st["marks"],
            "blocks": sorted(st["blocks"], key=lambda b: b["height"]),
            "races": {"since_height": FORK_HEIGHT, "count": len(st["races"]),
                      "waiting": len(st["race_todo"]),
                      "series": [{"day": d, "n": days[d]} for d in sorted(days)]}}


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
    need(isinstance(d, dict) and set(d) - {"races"} == top, "keys")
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
        need(isinstance(b, dict)
             and set(b) - {"reward_sats"} == {"height", "hash", "ts", "reason"}, "block keys")
        need(is_int(b["height"], d["since_height"], MAX_HEIGHT) and is_hash(b["hash"])
             and b["hash"] not in seen and is_int(b["ts"], FORK_TS, late)
             and isinstance(b["reason"], str) and b["reason"] in d["reasons"]
             and is_int(b.get("reward_sats", 0), 0, MAX_REWARD), "block")
        seen.add(b["hash"])
    if "races" in d:
        r = d["races"]
        need(isinstance(r, dict) and set(r) == {"since_height", "count", "waiting", "series"}
             and all(is_int(r[k]) for k in ("since_height", "count", "waiting"))
             and isinstance(r["series"], list), "races")
        last = ""
        for p in r["series"]:
            need(isinstance(p, dict) and set(p) == {"day", "n"} and isinstance(p["day"], str)
                 and _DAY.fullmatch(p["day"]) and p["day"] > last and is_int(p["n"], 1), "races series")
            last = p["day"]
        need(sum(p["n"] for p in r["series"]) == r["count"], "races sum")


def merge(new, old):
    """`new` with everything already published kept. What is edited by hand in the published
    file wins, except that "unknown" gives way to a reason and a missing reward is filled in."""
    need(new["checked_ts"] >= old["checked_ts"], "checked_ts: older than the published one")
    blocks = {b["hash"]: b for b in new["blocks"]}
    for b in old["blocks"]:
        mine = blocks.get(b["hash"])
        if mine and mine["reason"] != "unknown" and b["reason"] == "unknown":
            continue
        if mine and "reward_sats" in mine and "reward_sats" not in b:
            b = dict(b, reward_sats=mine["reward_sats"])
        blocks[b["hash"]] = b
    out = dict(new, reasons={**new["reasons"], **old["reasons"]}, marks=old["marks"],
               blocks=sorted(blocks.values(), key=lambda b: b["height"]))
    if "races" not in new and "races" in old:
        out["races"] = old["races"]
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
            log("%s: no chain tips" % SITES[site])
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
    at = next((i for i, b in enumerate(st["blocks"]) if b["hash"] == hsh), None)
    if at is None:
        st["blocks"].append(row)
        log("block %d %s: published as %s" % (e["height"], hsh, reason))
    else:
        old = st["blocks"][at]
        if old["reason"] == "unknown" and e["ts"] is not None and old != row and len(row) >= len(old):
            st["blocks"][at] = row
            log("block %d %s: now %s" % (e["height"], hsh, reason))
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


def do_races(net, st, tips, now):
    skip = {b["hash"] for b in st["blocks"]} | set(st["pending"])
    todo, races = st["race_todo"], st["races"]

    def add(hsh, height, branch):
        if (hsh not in skip and hsh not in races and hsh not in todo and is_block_hash(hsh)
                and len(todo) + len(races) < MAX_RACE_STATE):
            todo[hsh] = {"height": height, "branch": branch, "tries": 0, "due": 0}

    for top, _, rows in tips.values():
        for hsh, (height, branch, status) in rows.items():
            if (status in ("valid-headers", "valid-fork") and 1 <= branch <= MAX_BRANCH
                    and height - branch + 1 >= FORK_HEIGHT and height <= top - RACE_DEPTH):
                add(hsh, height, branch)
    for hsh in skip:                           # rejected after all, or in dispute
        todo.pop(hsh, None)
        races.pop(hsh, None)
    due = [h for h in todo if now >= todo[h]["due"]]
    for hsh in sorted(due, key=lambda h: (todo[h]["tries"], -todo[h]["height"]))[:MAX_RACES]:
        if net.stuck():
            break
        e = todo[hsh]
        # A site that lists it first, and of those the one with the smaller answer.
        sites = sorted(tips, key=lambda s: (hsh not in tips[s][2], s != RAW_SITE))
        head = get_header(net, hsh, e["height"], now, sites)
        active = on_active_chain(net, e["height"], hsh, tips) if head else None
        if active is None:
            later(e, now)
            continue
        del todo[hsh]
        if active:
            log("block %d %s: listed as a lost race but on a site's active chain, ignored"
                % (e["height"], hsh))
            continue
        races[hsh] = [e["height"], head["ts"]]
        if e["branch"] > 1:
            add(head["prev"], e["height"] - 1, e["branch"] - 1)


def run(folder, net=None, now=None, seed=None, empty=False):
    net, now = net or Net(), int(now or time.time())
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
    do_races(net, st, tips, now)
    st["coinbases"] = dict(list(st["coinbases"].items())[-2000:])
    # The lower tip: up to there, every site that answered has been asked.
    st["checked"] = [max(now, st["checked"][0]), min(t[0] for t in tips.values())]
    doc = build(st)
    validate(doc, now)
    save()                                     # first, so the result can always be made again
    write_atomic(os.path.join(folder, OUT_NAME), dump(doc))
    log("%d rejected blocks, %d waiting, %d lost races, %d not dated yet, block %d, %d requests"
        % (len(doc["blocks"]), len(st["pending"]), doc["races"]["count"],
           doc["races"]["waiting"], doc["checked_height"], net.used))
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

    def go(folder, world, now=NOW, cap=MAX_REQUESTS, **kw):
        net = Net(world, sleep=lambda s: None, max_requests=cap)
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
        race = w.add(block(985200, [], ts=T - 86400), 985200, (0,), status="valid-headers")
        w.add(block(985300, []), 985300, (1,), status="valid-fork")
        w.add(block(985400, []), 985400, (0, 1), status="headers-only")
        w.add(block(986899, []), 986899, (0, 1), status="valid-fork")
        folder, doc = fresh(w)
        check_("three blocks, three reasons", rows(doc), [
            (975000, "double-spend", 312500000), (985000, "maturity180", 312500000),
            (985100, "unknown", 312500000)])
        check_("checked time and height", (doc["checked_ts"], doc["checked_height"]), (NOW, 986900))
        check_("races: both sites, not headers-only, not one near the tip",
               (doc["races"]["count"], [p["n"] for p in doc["races"]["series"]]), (2, [1, 1]))
        before = len(w.log)
        _, again = go(folder, w, NOW + 3600)
        check_("a second run changes only the time",
               dict(again, checked_ts=0) == dict(doc, checked_ts=0))
        check_("and asks for nothing but the tips", len(w.log) - before, 2)

        # --- a race that turns out invalid moves ---
        for s in (0, 1):
            w.tips[s][race] = {"height": 985200, "hash": race, "branchlen": 1, "status": "invalid"}
        _, doc = go(folder, w, NOW + 7200)
        check_("a lost race later called invalid moves to the rejected blocks",
               (doc["races"]["count"], (985200, "unknown", 312500000) in rows(doc)), (1, True))
        # --- and nothing is dropped ---
        kept = doc["blocks"]
        w.tips = [{}, {}]
        _, doc = go(folder, w, NOW + 9000)
        check_("sites stop listing everything: blocks and races stay",
               (doc["blocks"], doc["races"]["count"]), (kept, 1))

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
        w = World()
        w.add(block(985000, []), 985000, (0,), status="valid-fork")
        w.active = {985000: next(iter(w.tips[0]))}
        check_("an active block called a lost race is not counted", fresh(w)[1]["races"]["count"], 0)
        w = World()
        low = block(985000, [], salt=b"1")
        w.blocks[low[0]] = low[1]
        w.add(block(985001, [], prev=low[0]), 985001, status="valid-headers", branch=2)
        folder, doc = fresh(w)
        check_("a two-block losing branch counts both blocks",
               (doc["races"]["count"], go(folder, w, NOW + 60)[1]["races"]["count"]), (1, 2))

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
               gate(lambda d: d["blocks"][1].update(reason="double-spend", reward_sats=1))["blocks"],
               good["blocks"])

        def unknown(d):
            d["reasons"]["unknown"] = REASONS["unknown"]
            d["blocks"][1].update(reason="unknown")
            d["blocks"][1].pop("reward_sats")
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
                ("races that do not add up", lambda d: d["races"].update(count=99)),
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
    folder, seed, empty = DEFAULT_DIR, None, False
    try:
        if argv == ["--self-test"]:
            return _run_self_test()
        if argv and argv[0] == "--check" and len(argv) in (2, 3):
            sys.stdout.write(dump(check(*argv[1:])))
            return 0
        while argv:
            if argv[0] == "--start-empty":
                empty, argv = True, argv[1:]
            elif argv[0] in ("--dir", "--seed") and len(argv) > 1:
                folder, seed = (argv[1], seed) if argv[0] == "--dir" else (folder, argv[1])
                argv = argv[2:]
            else:
                log("usage: rejected-fetch.py [--dir DIR] [--seed FILE | --start-empty] | "
                    "--check FILE [PUBLISHED] | --self-test")
                return 2
        return run(folder, seed=seed, empty=empty)
    except Exception as e:                     # the files are as they were
        log("%s: %s" % (type(e).__name__, e))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
