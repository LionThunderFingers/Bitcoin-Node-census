const fmt = n => Number(n).toLocaleString("en-GB");
const DASH = "—";
// Every value that reaches the DOM goes through these, so a missing or malformed field
// degrades to an em-dash instead of printing NaN / undefined / Infinity.
const numOr = (v, fb) => {
  // Number(null), Number("") and Number([]) are all 0, so a bare Number.isFinite test
  // turns "this field is absent" into a published zero. Those are different claims and
  // the difference is the whole point of the height table, so reject them up front.
  if (v === null || v === undefined || v === "" ||
      typeof v === "boolean" || Array.isArray(v)) return fb;
  const n = Number(v);
  return Number.isFinite(n) ? n : fb;
};
const fmtOr = v => { const n = numOr(v, null); return n === null ? DASH : fmt(n); };
const clamp = (n, lo, hi) => n < lo ? lo : n > hi ? hi : n;
// Round a set of percentages to whole numbers that still add up to what the set itself adds
// up to (100, for shares of one population). Each value is floored, then the 1s that are
// left over go to the largest fractional parts first -- the standard largest-remainder
// method. Rounding each value independently does not preserve the total: three shares of
// 33.3/33.3/33.4 each round down and print as 99.
//
// The target is the rounded sum rather than a hardcoded 100, so a caller whose values do
// not cover the whole population gets a consistent set rather than a fabricated 100.
// floor(v) <= v for every v, so the leftover can never be negative.
function largestRemainder(values) {
  const floors = values.map(v => Math.floor(v));
  const target = Math.round(values.reduce((s, v) => s + v, 0));
  let left = target - floors.reduce((s, v) => s + v, 0);
  const out = floors.slice();
  // Ties broken by original position, so the legend is stable between redraws.
  const byFrac = values.map((v, i) => ({ i, frac: v - Math.floor(v) }))
    .sort((a, b) => b.frac - a.frac || a.i - b.i);
  for (const o of byFrac) { if (left <= 0) break; out[o.i]++; left--; }
  return out;
}
const days = b => (Math.abs(b) < 0.05 ? 0 : b * 10 / 60 / 24).toFixed(1);
const utcDate = t => new Date(t * 1000).toLocaleDateString("en-GB",
  { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const esc = v => String(v).replace(/[&<>"']/g,
  c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const $ = id => document.getElementById(id);
// Builds an element from a tag, attributes and children. Children that are strings are
// inserted as text, so a value from the data files can never become markup.
const el = (tag, attrs, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "style") e.style.cssText = v;
    else e.setAttribute(k, v);
  }
  for (const k of kids) if (k !== null && k !== undefined) e.append(k);
  return e;
};

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const p2 = n => String(n).padStart(2, "0");
// Everything on this page is stated in UTC, including the stamp in the masthead.
// The year is included whenever the date is NOT in the viewer's current year. The census
// series is years long and these labels date a release's first sighting and its peak, so a
// bare "19 Sep" was ambiguous the moment the data crossed a new year -- and read as this
// year, which is the wrong way round for a first-seen date.
const dayLabelFull = d => d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + d.getUTCFullYear();
const dayLabel = d => d.getUTCFullYear() === new Date().getUTCFullYear()
  ? d.getUTCDate() + " " + MONTHS[d.getUTCMonth()]
  : dayLabelFull(d);
const timeLabel = d => p2(d.getUTCHours()) + ":" + p2(d.getUTCMinutes());
const utcLabel = ts => { const d = new Date(ts * 1000);
  return dayLabel(d) + " " + timeLabel(d) + " UTC"; };

// Three independent fetches feed the merged software table and the activation section:
// data.json (the current sample), releases.json (first-seen and peak per release) and
// policies.json (policy names, used only as a fallback for a sample that predates
// data.policy / data.next_policy). Any of them may land first, so each stashes its result
// and re-runs the renderers that depend on it.
let DATA = null;
let RELEASE_ROWS = null;         // releases.json rows: first/last seen and peak per release
let POLICY_LIST = null;          // policies.json, verbatim

// ---- which official-LOOKING user agents are really official Knots builds ----
// Anyone can type /Satoshi:29.5.2/Knots:20260508/. Knots has never released 29.5.2, and one
// node advertising it was enough to put a "29.5.2" release in the table, a slice in the pie
// and a marker on the chart. The shape of a user agent is necessary but not sufficient: the
// version and the knots date must also match a real tag in github.com/bitcoinknots/bitcoin.
// knots-releases.json is that list, published by the seed from the same data the generators
// classify against, so the page and the published files can never disagree.
//
// KNOTS_TAGS stays null when the file does not load, and isVerifiedKnots() then accepts any
// official-shaped build -- exactly how this page behaved before the file existed. A failed
// fetch must not silently reclassify the whole network.
let KNOTS_TAGS = null;           // Set of normalised release keys, or null
// When the census first saw each of those tags (unix seconds; 0 = historic), from the
// additive first_seen map in knots-releases.json. A tag existing is not enough: Knots keeps
// one knots date across a point series, so a fork broadcasting /Satoshi:29.5.2/Knots:20260508/
// before 29.5.2 exists would match a real v29.5.2.knots20260508 the day it is tagged. With a
// sample time, a user agent only verifies at or after its tag's first_seen. null (an older
// knots-releases.json without the map) = existence only, the previous behaviour.
let KNOTS_FIRST_SEEN = null;     // Map of release key -> unix seconds, or null
// The same shape policy_model._OFFICIAL_KNOTS_UA matches: leading segment only, an optional
// -uacomment, and anything after the Knots segment ignored.
const KNOTS_UA = /^\/Satoshi:(\d+)\.(\d+)(?:\.(\d+))?(?:\([A-Za-z0-9 .,;_?@-]*\))?\/Knots:(\d{8})(?:rc(\d+))?\//;
// ...and the same strict tag shape: v29.5.1.knots20260508[rcN], or two components as in
// v29.5.knots20260508, which a node reports as 29.5.0.
const KNOTS_TAG = /^v(\d{1,3})\.(\d{1,3})(?:\.(\d{1,3}))?\.knots(\d{8})(?:rc(\d{1,2}))?$/;
// One string key per (major, minor, patch, knots date, rc), patch defaulting to 0 so the
// two-component tag and the three-component user agent meet.
const knotsKey = (maj, min, pat, date, rc) =>
  Number(maj) + "." + Number(min) + "." + Number(pat || 0) + "." + date + "." +
  (rc === undefined || rc === null ? "" : Number(rc));
const knotsMatchKey = (s, re) => {
  const m = typeof s === "string" ? re.exec(s) : null;
  return m ? knotsKey(m[1], m[2], m[3], m[4], m[5]) : null;
};
const knotsUaKey = ua => knotsMatchKey(ua, KNOTS_UA);
const knotsTagKey = name => knotsMatchKey(name, KNOTS_TAG);
// Is this string in the official release shape at all (whatever version it claims)?
const isOfficialShape = ua => knotsUaKey(ua) !== null;
// ts (optional): unix time of the sample the user agent was seen in. Omitted, or no
// first_seen map loaded, means "does this release exist at all".
function isVerifiedKnots(ua, ts) {
  const k = knotsUaKey(ua);
  if (k === null) return false;      // renamed forks and anything malformed
  if (!KNOTS_TAGS) return true;      // no list loaded: behave as this page used to
  if (!KNOTS_TAGS.has(k)) return false;
  if (typeof ts !== "number" || !Number.isFinite(ts) || !KNOTS_FIRST_SEEN) return true;
  const fs = KNOTS_FIRST_SEEN.get(k);
  return fs === undefined || ts >= fs;
}
// The ts of the sample this page is showing (data.json), or null before it has loaded.
const sampleTs = () => (DATA ? numOr(DATA.ts, null) : null);

// One banner element, one styling, two headlines: a failure to load anything, and data
// that loaded but is too old to read as current. head and msg both carry a thrown
// Error's message or a data value, and a JSON parse failure quotes the response body
// back inside it, so both are added as text, never as markup.
function showBanner(head, msg) {
  const e = document.getElementById("err");
  e.style.display = "block";
  e.replaceChildren(el("strong", null, head), " " + String(msg));
}
function showError(msg) {
  showBanner("Could not load the latest figures.", msg);
  // The share pie reserves its space before data.json lands; with no sample it has nothing
  // to show, so drop the empty card rather than leave a blank box.
  const vp = document.getElementById("versionPieSection");
  if (vp) vp.hidden = true;
}

// How old data.json has to be before the page says so, measured against the viewer's own
// clock. The publisher runs hourly, and a sample is already up to an hour old when it is
// written, so 2.5h is comfortably clear of normal lag and still catches a stalled
// publisher within three cycles. A viewer clock running behind gives a negative age and
// never trips this.
const STALE_AFTER_SECONDS = 2.5 * 3600;
// The data stays on the page: it is real, it is just old, and a blank page would hide the
// one thing the reader needs to judge it. The stamp in the masthead says the same time;
// this says it in the place people actually look when a figure surprises them.
function checkStaleness(ts) {
  const age = Math.floor(Date.now() / 1000) - ts;
  if (!(age > STALE_AFTER_SECONDS)) return;
  const hours = Math.round(age / 3600);
  showBanner("These figures may be out of date.",
    "They are from " + utcLabel(ts) + ", " + hours + " hour" + (hours === 1 ? "" : "s") +
    " ago. The census normally updates hourly, so publishing may be delayed.");
}

// ---- the headline tiles ----
// There were five, and they double-counted. The headline printed b2b_polled_recently and a
// "BLAKE2b addresses answered recently" tile printed the same number again; "nodes crawled
// overall" printed `total`, which is every address the crawler has ever been handed, about
// 137,000 of which have never answered once, presented as a measurement of the network.
//
// Now: the count answering, the running total ever seen (labelled as one), how much of the
// count enforces the rule, the tip, and what share of everything answering the crawler is
// on this chain.
//
// Every tile degrades on its own. A sample missing a field prints an em-dash or hides the
// tile; none of them can print NaN, because every value goes through numOr/fmtOr/pctStr.
function renderTiles(d) {
  const recent = numOr(d.b2b_polled_recently, null);
  const a = numOr(d.storage_archival, null), p = numOr(d.storage_pruned, null),
        o = numOr(d.storage_other, null);
  const a1 = numOr(d.b2b_answered_1d, null);

  // 1. The count. Falls back to the rated-good figure only when the sample has no
  //    b2b_polled_recently at all, and says so, rather than silently relabelling it.
  const haveRecent = recent !== null;
  $("figUp").textContent = haveRecent ? fmt(recent) : fmtOr(d.b2b_reachable);
  $("figUpK").textContent = haveRecent
    ? "BLAKE2b nodes answering now"
    : "BLAKE2b nodes rated good";
  // "+N more within 24 h" merges what used to be a separate freshness tile. It is a
  // difference of two cumulative bands, so it is only shown when both are published.
  const more = (haveRecent && a1 !== null) ? Math.max(0, a1 - recent) : null;
  const split = (a === null || p === null)
    ? ""
    : fmt(a) + " archival · " + fmt(p) + " pruned" + (o > 0 ? " · " + fmt(o) + " other" : "");
  $("figUpNote").textContent = [
    haveRecent ? "answered a handshake within 83 minutes" : "by the seeder’s own quality gate",
    more === null ? "" : "+" + fmt(more) + " more within 24 hours",
    split
  ].filter(Boolean).join(" · ");
  const med = numOr(d.b2b_poll_age_median, null), p90 = numOr(d.b2b_poll_age_p90, null);
  const bands = [["within a day", d.b2b_answered_1d], ["within a week", d.b2b_answered_7d],
                 ["within 30 days", d.b2b_answered_30d]]
    .map(([lbl, v]) => { const n = numOr(v, null); return n === null ? null : fmt(n) + " " + lbl; })
    .filter(Boolean);
  $("figUpWhat").textContent =
    "“Now” means a completed handshake within " + fmt(POLL_FRESH_SECONDS) + " seconds (83 " +
    "minutes). Median age since the last answer " +
    (med === null ? DASH : fmt(Math.round(Math.abs(med) < 0.5 ? 0 : med)) + "s") +
    ", 90th percentile " +
    (p90 === null ? DASH : fmt(Math.round(Math.abs(p90) < 0.5 ? 0 : p90)) + "s") + "." +
    (bands.length ? " Over longer windows: " + bands.join(", ") + "." : "") +
    " Archival nodes serve the whole chain; pruned nodes serve roughly the last 288 blocks. " +
    "Both are counted here, and in the panels below unless they say otherwise.";

  // 2. Readiness. Deliberately the SAME figure the activation section shows, against the
  //    same rule, so the page never puts two different readiness percentages in front of
  //    the reader. renderActivation fills the label; this fills the number.
  const basis = softwareBasis(d);
  const { cur, next } = policyTargets(d);
  const tip = numOr(d.max_height, null);
  const pending = next && next.activation !== null && tip !== null && tip < next.activation;
  const target = pending ? next : cur;
  const rd = readiness(basis, target.list);
  $("figReady").textContent = rd && rd.pct !== null ? pctStr(rd.pct) : DASH;
  $("figReadyK").textContent = target.name
    ? "on a release enforcing " + target.name
    : "on a release enforcing the rule";
  $("figReadyNote").textContent = !basis
    ? "no population to measure against in this sample"
    : rd === null
      ? "this sample publishes no list of the releases enforcing it"
      : fmt(rd.ready) + " of " + fmt(basis.total) +
        (pending ? " · the rule activating next" : " · the rule in force now");

  // 3. The tip.
  $("figTip").textContent = fmtOr(d.max_height);

  // 4. BLAKE2b share of everything that answered the crawler in the last 24 HOURS. This
  //    replaces "nodes crawled overall": the denominator is addresses of ANY chain that
  //    actually answered, not addresses the crawler has ever been told about.
  //
  //    24 hours, and not the 83-minute window the rest of the page uses, because it is the
  //    only LIKE-FOR-LIKE window this seeder has. It re-checks fork nodes every 15 minutes
  //    and everything else once a day (nonfork_retry_hours), so inside 24 hours both kinds
  //    have been tried once. Inside 83 minutes only the fork nodes have, and the ratio
  //    measures the crawl schedule rather than the network: two dumps an hour apart gave
  //    47% and 73% with the fork count unchanged at 1,458.
  //
  //    Numerator and denominator are therefore BOTH over 24 hours. A sample published
  //    before answered_1d_all existed hides the tile rather than falling back to the
  //    83-minute denominator or to `total`; either would be a different, worse question.
  const all1d = numOr(d.answered_1d_all, null);
  const b2b1d = numOr(d.b2b_answered_1d, null);
  const card = $("figShareCard");
  const share = (b2b1d !== null && all1d !== null && all1d > 0 && b2b1d <= all1d)
    ? pctOf(b2b1d, all1d) : null;
  if (share === null) {
    card.hidden = true;
  } else {
    card.hidden = false;
    $("figShare").textContent = pctStr(share);
    $("figShareNote").textContent = fmt(b2b1d) + " of " + fmt(all1d) +
      " addresses that answered in the last 24 hours";
    const all30 = numOr(d.answered_30d_all, null);
    $("figShareWhat").textContent =
      "Both chains share port 8333, so the crawler meets SHA256d nodes too. This is the " +
      "BLAKE2b share of the addresses that actually answered it. " +
      "The window is 24 hours rather than the 83 minutes the rest of this page uses, " +
      "because that is the window in which every reachable node of either kind has been " +
      "tried once: this seed re-checks BLAKE2b nodes every 15 minutes and other nodes " +
      "once a day, so a shorter window counts the first kind and misses most of the " +
      "second, and the figure then tracks the crawler's schedule instead of the network." +
      (all30 === null ? "" : " Over 30 days: " + fmt(all30) + " addresses of either chain " +
        "answered at least once.") +
      " It is deliberately not a share of every address the crawler has ever been handed " +
      (numOr(d.total, null) === null ? "" : "(" + fmt(numOr(d.total, 0)) + ") ") +
      "— most of those have never answered at all, so that denominator would understate " +
      "this chain by a wide margin. The crawler also bootstraps from BLAKE2b seeds, so " +
      "even this figure overstates the BLAKE2b share of the whole Bitcoin network.";
  }

  // The one scope note, stated once, beside the count it is about.
  //
  // "Every panel" is a claim about the sample, not about the page, so it is only made when
  // the sample actually carries the per-panel splits over the recently-polled set. A sample
  // published before those fields existed still falls back to the seeder's narrower
  // rated-good set in the height table and the network split, and each of those panels says
  // so in its own note: the headline must not contradict them.
  const sameEverywhere = haveRecent && obj(d.networks_recent) && obj(d.heights_recent);
  $("scopeNote").textContent = (sameEverywhere
    ? "Unless a panel says otherwise, the figures here count the same " + fmt(recent) +
      " addresses: BLAKE2b nodes that completed a handshake with this crawler in the last " +
      "83 minutes, archival and pruned together. "
    : haveRecent
    ? "The count above is the " + fmt(recent) + " BLAKE2b nodes that completed a handshake " +
      "with this crawler in the last 83 minutes, archival and pruned together. This sample " +
      "predates some of the per-panel splits over that set, so the panels that say so still " +
      "count the seeder's narrower rated-good set. "
    : "") +
    "It counts addresses, not machines — a node reachable on clearnet, Tor and I2P at once is " +
    "counted once per address — and a crawler only sees nodes that accept incoming " +
    "connections, so every figure here is a lower bound measured by one crawler.";

  // Ever seen. A running total that only grows, so its label says so: it must not be read
  // as a second, larger answer to "how many nodes are there now". The start date in
  // index.html is the first sample of the current crawler; change it if that is ever
  // restarted empty.
  const ever = numOr(d.b2b, null), everAll = numOr(d.total, null);
  $("figEverCard").hidden = ever === null;
  if (ever !== null) {
    $("figEver").textContent = fmt(ever);
    $("figEverWhat").textContent =
      "Every BLAKE2b address this crawler has completed a handshake with at least once, " +
      "including those that have since gone offline" + (everAll === null ? "" : ", out of " +
        fmt(everAll) + " addresses of either chain it has ever tried") + ". It counts " +
      "addresses, not machines: a node that changes IP address is counted again each time, " +
      "so this is higher than the number of separate nodes that have been reachable.";
  }
}

function render(d) {
  DATA = d;
  const stampTs = numOr(d.ts, null);
  document.getElementById("stamp").textContent = stampTs === null ? DASH
    : new Date(stampTs * 1000).toISOString().replace("T", " ").slice(0, 16) + " UTC";
  if (stampTs !== null) checkStaleness(stampTs);
  renderTiles(d);

  renderSoftware();
  renderVersionPie();
  renderActivation();
  renderHeights(d);
  renderNetworks(d);
  renderReliability(d);
  // The policy chart may already have drawn from policy-history.json before this fetch
  // landed. It needs a redraw because its legend falls back to the policy names in THIS
  // file when policies.json did not load (see pcLabel), and without the redraw that
  // fallback would only ever apply on the slower of the two orderings.
  if (POLICY_SERIES) drawPolicyChart();
  // The history charts carry a network-mix panel inside the networks section, which
  // renderNetworks has just rebuilt, so redraw them if their fetch landed first.
  if (HISTORY) drawHistoryCharts();
  if (REJECTED) paintRejected();            // this file names the rule in force
}

// ---- which population a figure is counted over ----
// Two bases, in preference order:
//   "storage"  -- versions_storage: every BLAKE2b node polled inside the freshness window,
//                 archival and pruned, which is the population the headline count uses, so
//                 the software table's totals row equals the headline figure;
//   "versions" -- the older per-release map, over the seeder's rated-good set only, which
//                 excludes pruned nodes.
// null when neither is usable, so callers print an em-dash instead of inventing a
// denominator. The per-release keys of both fields are canonicalized by the publisher, so
// exact-string membership in enforcing_versions works against either.
//
// A row is split in two when some of its nodes wore that version string before the version was
// released (the *_prerelease maps): those go on a row of their own with early: true, which is
// never the release and never enforcing. The two rows add up to the published count. While the
// string matches no release at all there is nothing to tell apart, so the row stays whole.
const obj = v => (v && typeof v === "object" && !Array.isArray(v)) ? v : null;
const earlySplit = (ua, map) => isVerifiedKnots(ua, sampleTs()) && obj(map) ? map[ua] : null;
function softwareBasis(d) {
  const vs = obj(d.versions_storage);
  if (vs) {
    const rows = [];
    let a = 0, p = 0, o = 0;
    for (const [ua, raw] of Object.entries(vs)) {
      const e = obj(raw);
      if (!e) continue;
      const ar = Math.max(0, numOr(e.archival, 0)),
            pr = Math.max(0, numOr(e.pruned, 0)),
            ot = Math.max(0, numOr(e.other, 0));
      const m = obj(earlySplit(ua, d.versions_storage_prerelease)) || {};
      const part = (k, max) => clamp(numOr(m[k], 0), 0, max);
      const ma = part("archival", ar), mp = part("pruned", pr), mt = ma + mp + part("other", ot);
      const whole = ar + pr + ot;
      if (mt > 0) rows.push({ ua: String(ua), archival: ma, pruned: mp, total: mt, early: true });
      if (mt === 0 || mt < whole)
        rows.push({ ua: String(ua), archival: ar - ma, pruned: pr - mp, total: whole - mt });
      a += ar; p += pr; o += ot;
    }
    const total = a + p + o;
    if (rows.length && total > 0) {
      return { kind: "storage", rows, archival: a, pruned: p, other: o, total,
               label: "BLAKE2b nodes answering now" };
    }
  }
  const ver = obj(d.versions);
  if (ver) {
    const rows = [];
    let total = 0;
    for (const [ua, n] of Object.entries(ver)) {
      const c = Math.max(0, numOr(n, 0));
      const m = clamp(numOr(earlySplit(ua, d.versions_prerelease), 0), 0, c);
      if (m > 0) rows.push({ ua: String(ua), archival: null, pruned: null, total: m, early: true });
      if (m === 0 || m < c)
        rows.push({ ua: String(ua), archival: null, pruned: null, total: c - m });
      total += c;
    }
    if (rows.length && total > 0) {
      return { kind: "versions", rows, archival: null, pruned: null, other: null, total,
               label: "BLAKE2b nodes the seeder rates good" };
    }
  }
  return null;
}

// ---- which rule the activation section and the Enforces column are about ----
// Names come from the published sample (data.policy / data.next_policy). A sample that
// predates those fields falls back to matching heights against policies.json -- but for
// NAMES ONLY. Enforcement is never re-derived from user-agent strings here: that
// classification has one home, in the publisher, and a policy with no published enforcing
// list scores as an em-dash rather than a guess.
function policyTargets(d) {
  const tip = numOr(d.max_height, null);
  const pol = (Array.isArray(POLICY_LIST) ? POLICY_LIST : [])
    .filter(p => obj(p) && numOr(p.activation, null) !== null);
  const nameOf = p => String((p && (p.short || p.name)) || "").trim();
  const act = numOr(d.activation_height, null);

  const fromFile = pol.find(p => numOr(p.activation, null) === act) || null;
  const cur = {
    name: nameOf(obj(d.policy)) || nameOf(fromFile),
    activation: act,
    end: numOr(d.activation_end_height, null),
    endTime: numOr(d.activation_end_time, null),
    list: Array.isArray(d.enforcing_versions) ? d.enforcing_versions : null
  };

  const dn = obj(d.next_policy);
  let next = null;
  if (dn && numOr(dn.activation, null) !== null) {
    next = { name: nameOf(dn), activation: numOr(dn.activation, null),
             end: numOr(dn.end, null), endTime: numOr(dn.end_time, null),
             list: Array.isArray(dn.enforcing_versions) ? dn.enforcing_versions : null };
  } else if (!("next_policy" in d) && tip !== null) {
    // The field being absent means "this publisher does not know about next policies";
    // the field being present and null means "there is no next policy", which is
    // authoritative and must not be second-guessed from policies.json.
    const fut = pol.filter(p => numOr(p.activation, 0) > tip)
                   .sort((x, y) => numOr(x.activation, 0) - numOr(y.activation, 0));
    if (fut.length) {
      next = { name: nameOf(fut[0]), activation: numOr(fut[0].activation, null),
               end: numOr(fut[0].end, null), endTime: numOr(fut[0].end_time, null),
               list: null };
    }
  }
  return { cur, next };
}

// Nodes on a release the sample lists as enforcing `list`, over `basis`. null when either
// half is missing, which the callers render as an em-dash.
function readiness(basis, list) {
  if (!basis || !Array.isArray(list)) return null;
  const set = new Set(list.map(String));
  let ready = 0;
  for (const r of basis.rows) if (!r.early && set.has(r.ua)) ready += r.total;
  return { ready, notReady: Math.max(0, basis.total - ready),
           pct: basis.total > 0 ? clamp(ready / basis.total * 100, 0, 100) : null };
}

// Release-name tags. OracleKnots is checked FIRST: its user agent contains "Knots", so the
// not-Knots test would miss it, and it is a third-party build whose source cannot be
// verified from a user-agent string -- listed as unverified, never as failing to enforce.
// An official-SHAPED user agent for a version Knots never published is named as such: not a
// release, not a release candidate, and never counted as enforcing. Checked after the two
// fork tests so a renamed fork keeps its own, more specific label.
const EARLY_TAG = "used this version string before it was released, not counted as the release";
function releaseTag(ua) {
  if (/oracle/i.test(ua)) return "unverified third-party build";
  if (!/Knots/i.test(ua)) return "not Knots, but claims the BLAKE2b bit";
  if (isOfficialShape(ua) && !isVerifiedKnots(ua, sampleTs()))
    return "unrecognised version, not a published Knots release";
  if (/rc\d/i.test(ua)) return "release candidate";
  return "";
}

// ---- Where the reachable nodes are: clearnet vs Tor vs I2P ----
// Only this seed publishes reachable Tor and I2P fork-node counts; most crawlers never
// reach those networks. The field is absent in samples written before it existed, in which
// case the whole section hides rather than rendering a misleading empty or zeroed panel.
function renderNetworks(d) {
  const sec = $("networksSection");
  if (!sec) return;
  // networks_recent is the split over the population every other panel counts. `networks`
  // is the older one over the seeder's rated-good set, kept as the fallback for samples
  // published before the seed emitted the newer field; the caption says which is in use, so
  // the count under the bars can always be reconciled with the headline.
  const nr = obj(d.networks_recent), ng = obj(d.networks);
  const net = nr || ng;
  const basis = nr ? "recent" : ng ? "good" : null;
  const KNOWN = ["tor", "i2p", "ipv4", "ipv6"];
  const rows = net ? [
    ["Tor (v3 onion)", "tor"],
    ["I2P", "i2p"],
    ["IPv4 (clearnet)", "ipv4"],
    ["IPv6 (clearnet)", "ipv6"]
  ].map(([label, k]) => [label, numOr(net[k], 0)]) : [];
  // Anything the publisher reports under a key this page does not know about -- a network
  // type added to the seeder after this page was written -- used to be dropped silently
  // while the caption still claimed the total was every rated-good node. The bars then did
  // not add up to the number printed under them. Collect the rest into one bar instead, so
  // the caption's total is always the sum of what is shown.
  if (net) {
    let other = 0;
    for (const [k, v] of Object.entries(net)) if (!KNOWN.includes(k)) other += Math.max(0, numOr(v, 0));
    if (other > 0) rows.push(["Other address types", other]);
  }
  const total = rows.reduce((s, r) => s + r[1], 0);
  // No field, or a field that sums to zero (nothing reachable yet): nothing to show.
  if (!net || total <= 0) { sec.hidden = true; return; }
  sec.hidden = false;
  rows.sort((a, b) => b[1] - a[1]);
  const max = Math.max(...rows.map(r => r[1]), 1);
  $("networkBars").replaceChildren(...rows.map(([label, n]) => el("div", { class: "bar-row" },
    el("span", { class: "bar-label" }, label),
    el("span", { class: "bar-val" }, fmt(n) + "  ·  " + (n / total * 100).toFixed(1) + "%"),
    el("span", { class: "bar-track" },
      el("span", { class: "bar-fill", style: "width:" + (n / max * 100).toFixed(1) + "%" })))));
  $("networkNote").textContent = basis === "recent"
    ? "Counts the " + fmt(total) + " BLAKE2b nodes answering now — the same population as " +
      "every other panel. Tor and I2P are measured, not estimated."
    : "This sample predates the per-network split over the nodes answering now, so these " +
      "bars count the " + fmt(total) + " nodes the seeder rates good, which excludes pruned " +
      "nodes. They will match the headline count as soon as the seed publishes the newer " +
      "field.";
}

// ---- Node reliability: the crawler's own 7-day uptime record, in bands ----
// Drawn with the same bars as the network split, over the same population, so the two read
// as one pair. Absent in samples written before the field existed: the section hides rather
// than rendering an empty or zeroed panel.
//
// 7 days and not 30: the seeder's 30-day column is depressed for the whole population at
// once, by a service restart and by the rule that time before an address was first known
// counts as downtime, so on live data not one node reached 99% and the distribution said
// nothing about the nodes. A top band nothing can reach measures the seeder instead.
function renderReliability(d) {
  const sec = $("reliabilitySection");
  if (!sec) return;
  const u = obj(d.uptime7d_recent);
  const ROWS = [
    ["Reachable 99% of the last 7 days or more", "p99"],
    ["90 to 99%", "p90"],
    ["50 to 90%", "p50"],
    ["Under 50%", "low"]
  ];
  const rows = u ? ROWS.map(([label, k]) => [label, Math.max(0, numOr(u[k], 0))]) : [];
  // Anything under a key this page does not know about -- a band added to seed-census later
  // -- is collected rather than dropped, so the caption's total is the sum of what is shown.
  if (u) {
    let other = 0;
    for (const [k, v] of Object.entries(u)) {
      if (!ROWS.some(r => r[1] === k)) other += Math.max(0, numOr(v, 0));
    }
    if (other > 0) rows.push(["Other bands", other]);
  }
  const total = rows.reduce((s, r) => s + r[1], 0);
  if (!u || total <= 0) { sec.hidden = true; return; }
  sec.hidden = false;
  // NOT sorted by size: these are ordered bands and reordering them would make the shape of
  // the distribution unreadable.
  const max = Math.max(...rows.map(r => r[1]), 1);
  $("reliabilityBars").replaceChildren(...rows.map(([label, n]) => el("div", { class: "bar-row" },
    el("span", { class: "bar-label" }, label),
    el("span", { class: "bar-val" }, fmt(n) + "  ·  " + (n / total * 100).toFixed(1) + "%"),
    el("span", { class: "bar-track" },
      el("span", { class: "bar-fill", style: "width:" + (n / max * 100).toFixed(1) + "%" })))));
  $("reliabilityNote").textContent = "Counts the " + fmt(total) + " BLAKE2b nodes answering " +
    "now, by the crawler’s own 7-day uptime average for each address. " +
    "One caveat: the seed counts the time before it first knew an address as downtime (see " +
    "the LionSeed commit “count time before a node was known as downtime”), so a node the " +
    "crawler first met two days ago cannot read above about 30% however reliable it has " +
    "been. In the bottom bands a new node and an unreliable one look the same.";
}

// ---- Are nodes agreeing on the chain? (aggregate + split by enforcement status) ----
function renderHeights(d) {
  // Both views are published. heights_recent / heights_by_enforcement_recent are over the
  // population every other panel counts; heights / heights_by_enforcement are the older
  // rated-good pair, kept as the fallback for samples that predate the newer fields.
  //
  // The aggregate and the split are chosen TOGETHER, from the same basis, so the "All"
  // column can never be a different population from the two beside it. If the newer
  // aggregate exists but the newer split does not, the newer aggregate is still used and
  // the split columns render as em-dashes, which is what they mean.
  const hRecent = obj(d.heights_recent), hGood = obj(d.heights);
  const recentBasis = hRecent !== null;
  const h = hRecent || hGood || {};
  const hbe = recentBasis
    ? obj(d.heights_by_enforcement_recent)
    : obj(d.heights_by_enforcement);
  // The two groups are read independently: one can be published while the other is not.
  const grp = k => (hbe && obj(hbe[k])) ? hbe[k] : null;
  const en = grp("enforcing"), ne = grp("not_enforcing");

  // heights_by_enforcement is scored by the publisher against the policy IN FORCE at this
  // sample (data.policy), while the software table and the activation section below count
  // readiness for the NEXT one. Two different rules, so these two columns name theirs
  // rather than saying a bare "Enforcing" that the reader has to guess at. Falls back to
  // the text in index.html for a sample published before data.policy existed.
  const pol = obj(d.policy);
  const polShort = (pol && typeof pol.short === "string" && pol.short.trim())
    ? pol.short.trim() : null;
  const thEnf = $("thHeightEnf"), thNot = $("thHeightNot");
  if (polShort) {
    if (thEnf) thEnf.textContent = "Enforcing " + polShort;
    if (thNot) thNot.textContent = "Not enforcing " + polShort;
  }
  // An absent group renders as an em-dash, never as a zero: "not published" and
  // "published as none" are different claims.
  const cell = (g, k) => g ? fmtOr(g[k]) : DASH;

  // ---- which rows to show ----
  // The table was four fixed rows and, on a healthy network, the bottom two were a wall of
  // zeros in every column: four rows of which two carried no information. The split between
  // "within a day" and "more than a day" is the whole signal WHEN there is lag, and says
  // nothing when there is none, so it is made only when both halves are non-zero somewhere.
  // Otherwise they collapse into one "more than 6 blocks behind" row carrying their sum.
  //
  // tip and near are always shown even at zero: "nothing is at the tip" is itself the
  // alarming case the panel exists to surface, and a missing row would hide it.
  const groups = [h, en, ne].filter(Boolean);
  const anyIn = k => groups.some(g => numOr(g[k], 0) > 0);
  const splitTail = anyIn("day") && anyIn("behind");
  const sumCell = (g, keys) => {
    if (!g) return DASH;
    let t = 0;
    for (const k of keys) { const v = numOr(g[k], null); if (v === null) return DASH; t += v; }
    return fmt(t);
  };
  const rows = splitTail
    ? [["At the highest block seen", ["tip"]],
       ["Within 6 blocks", ["near"]],
       ["Within 144 blocks (about a day)", ["day"]],
       ["More than 144 blocks behind", ["behind"]]]
    : [["At the highest block seen", ["tip"]],
       ["Within 6 blocks", ["near"]],
       ["More than 6 blocks behind", ["day", "behind"]]];

  $("heightRows").replaceChildren(...rows.map(([l, keys]) => el("tr", null,
    el("td", null, l),
    el("td", { class: "n" }, sumCell(h, keys)),
    el("td", { class: "n" }, sumCell(en, keys)),
    el("td", { class: "n" }, sumCell(ne, keys)))));

  // Conclusion derived from this render's data — nothing about it is hardcoded.
  const nb = ne ? numOr(ne.behind, null) : null;
  const eb = en ? numOr(en.behind, null) : null;
  let msg;
  if (!hbe) {
    msg = "This sample does not publish the height breakdown split by enforcement status, " +
      "so the two groups cannot be compared from it. The figures above are the aggregate " +
      "over every BLAKE2b node, as before.";
  } else if (nb === null) {
    msg = "The non-enforcing group has no height breakdown in this sample, so no comparison " +
      "between the two groups can be drawn from it. Read the aggregate column only.";
  } else if (nb === 0) {
    msg = "No divergence observed between the two groups: no non-enforcing node is more than " +
      "144 blocks behind the highest block seen" +
      (eb === 0 ? ", and neither is any enforcing node" : "") +
      ". Read that narrowly. It is the absence of a signal in one crawler's snapshot, built " +
      "from heights each node reported at its last handshake, and it is not proof that " +
      "consensus is safe. A split can exist among nodes this crawler never reached, or " +
      "appear later. A real one would show as a persistent cluster in the bottom row across " +
      "several updates.";
  } else {
    msg = fmt(nb) + " non-enforcing node" + (nb === 1 ? " is" : "s are") + " more than 144 " +
      "blocks behind the highest block seen, against " +
      (eb === null ? "an unpublished number of" : fmt(eb)) + " enforcing node" +
      (eb === 1 ? "" : "s") + ". A single snapshot cannot tell a chain split apart from a " +
      "stale or slow crawl, so this warrants watching as a persistent cluster across several " +
      "updates before it is read as divergence.";
  }
  $("divergeNote").textContent = msg;

  // Which population, and which rule. Both are derived from this render's own data: the
  // text used to claim the table was on the rated-good set (it follows the published basis
  // now), to point at "the activation section below" (it is above), and to say that section
  // counted readiness for "the next rule" even when the sample publishes next_policy: null,
  // in which case there is no next rule and the two figures are the same measurement.
  const total = [["tip"], ["near"], ["day"], ["behind"]]
    .reduce((s, [k]) => s + numOr(h[k], 0), 0);
  const { cur, next } = policyTargets(d);
  const tip = numOr(d.max_height, null);
  const pending = next && next.activation !== null && tip !== null && tip < next.activation;
  const ruleHere = polShort ? "the " + polShort + " rule" : "the rule in force now";
  $("heightsBase").textContent =
    (recentBasis
      ? "Counts the " + fmt(total) + " BLAKE2b nodes answering now — the same population as " +
        "every other panel."
      : "This sample predates the height split over the nodes answering now, so this table " +
        "counts the " + fmt(total) + " nodes the seeder rates good, which excludes pruned " +
        "nodes.") +
    " The enforcing columns are scored against " + ruleHere + ", which is in force now" +
    (pending
      ? ", while the activation section at the top of the page counts readiness for " +
        (next.name || "the rule activating next") + ", so those two percentages are not the " +
        "same measurement."
      : ". No further rule has been scheduled in the published sample, so this is the same " +
        "rule the activation section at the top of the page counts readiness for.") +
    (hbe ? "" : " This sample publishes no enforcement split over this population, so those " +
      "two columns are em-dashes.");
}

// The crawler's freshness window: a node is "answering now" if its last successful handshake
// is younger than this. It dates from the previous seeder and is kept so the series stays
// comparable. seed-census uses the same 4980 to build b2b_polled_recently and every
// *_recent field, so this constant and that one must not drift apart.
const POLL_FRESH_SECONDS = 4980;
function pctOf(a, b) {
  const x = numOr(a, null), y = numOr(b, null);
  if (x === null || y === null || y <= 0) return null;
  return clamp(x / y * 100, 0, 100);
}
// A null percentage is a missing measurement and prints as an em-dash, never "0%".
// Values under 1% keep one decimal so a small-but-real share never reads as zero.
const pctStr = p => p === null ? DASH
  : (p > 0 && p < 1 ? p.toFixed(1) : String(Math.round(p))) + "%";

// ---- Activation section: generic over whatever policies.json / the publisher say ----
// Nothing here names a rule. The title, the labels and the readiness list all come from the
// published sample, so a new policy epoch moves this section by a policies.json edit on the
// seed rather than by an edit to this page.
function renderActivation() {
  const d = DATA;
  if (!d) return;
  const tip = numOr(d.max_height, null);
  const basis = softwareBasis(d);
  const { cur, next } = policyTargets(d);

  const title = $("actTitle"), windowLine = $("actWindowLine");
  const setTile = (id, big, lbl, sub) => {
    $(id).textContent = big;
    $(id + "Lbl").textContent = lbl;
    const s = $(id + "Sub");
    s.textContent = sub || "";
    s.hidden = !sub;
  };

  // The next rule is the one worth counting down to, and only while it really is in the
  // future. Otherwise the section describes the rule in force.
  const pending = next && next.activation !== null && tip !== null && tip < next.activation;
  const target = pending ? next : cur;
  const named = target.name || "";

  // Readiness is membership in the list the sample publishes for THIS rule. A rule with no
  // published list (for instance a next policy derived from policies.json by an older
  // publisher) scores as an em-dash: guessing it from user-agent strings in the browser
  // would be a second, divergent copy of a consensus-sensitive classifier.
  const rd = readiness(basis, target.list);

  // --- Neutral fallback: without a height and an activation there is no honest state. ---
  if (tip === null || target.activation === null) {
    title.replaceChildren(named ? named + ", activation height " : "Activation height ",
      el("span", { class: "num" }, DASH));
    windowLine.hidden = true;
    setTile("cdBlocks", DASH, "blocks remaining", "");
    setTile("cdDays", DASH, "days, at ~10 min/block", "");
    renderNotEnforcing(basis, rd, named);
    return;
  }

  if (pending) {
    // ---------------- STATE A: the next rule has not activated yet ----------------
    title.replaceChildren((named ? named : "The next consensus rule") + " activates at block ",
      el("span", { class: "num" }, fmt(target.activation)));
    // The rule in force meanwhile, if the sample says what it is.
    if (cur.activation !== null && tip >= cur.activation) {
      windowLine.textContent = (cur.name ? cur.name : "The current rule") +
        " is in force now, from block " + fmt(cur.activation) +
        (cur.endTime !== null
          ? " until RDTS expires on " + utcDate(cur.endTime) + "."
          : cur.end !== null && cur.end > cur.activation
            ? " through block " + fmt(cur.end - 1) + "."
            : ".");
      windowLine.hidden = false;
    } else {
      windowLine.hidden = true;
    }
    const remaining = target.activation - tip;
    setTile("cdBlocks", fmt(remaining), "blocks remaining", "");
    setTile("cdDays", days(remaining), "days, at ~10 min/block", "");
    renderNotEnforcing(basis, rd, named);
    return;
  }

  // ---------------- STATE B: the rule is in force ----------------
  // No "normal maturity resumes" anywhere: a rolling rule does not end, it is simply in
  // force through the last block of its epoch, and the next epoch takes over there.
  const act = target.activation, end = target.end;
  const lastBlock = end !== null && end > act ? end - 1 : null;
  const span = lastBlock === null ? null : end - act;
  const elapsed = tip - act;

  title.textContent = named ? named + " is in force" : "A consensus rule is in force";

  // A rule that ends by time (RDTS expiry, judged on median time past) has no honest end
  // height, so the window and the countdown are told in dates instead of blocks.
  if (target.endTime !== null) {
    const left = Math.max(0, Math.round((target.endTime * 1000 - Date.now()) / 86400000));
    windowLine.textContent = "Took effect at block " + fmt(act) +
      " and is in force until RDTS expires on " + utcDate(target.endTime) +
      ", about " + fmt(left) + " days from now.";
    windowLine.hidden = false;
    setTile("cdBlocks", fmt(elapsed), "blocks since it took effect",
      "about " + days(elapsed) + " days, at ~10 min/block");
    setTile("cdDays", fmt(left), "days until RDTS expires on " + utcDate(target.endTime),
      "the end is set by time (median time past), not by a block height");
    renderNotEnforcing(basis, rd, named);
    return;
  }

  windowLine.textContent = lastBlock === null
    ? "Took effect at block " + fmt(act) + "."
    : "Took effect at block " + fmt(act) + " and is in force through block " + fmt(lastBlock) +
      " — " + fmt(span) + " blocks, about " + Math.round(span * 10 / 60 / 24) + " days.";
  windowLine.hidden = false;

  setTile("cdBlocks", fmt(elapsed), "blocks since it took effect",
    "about " + days(elapsed) + " days, at ~10 min/block");

  if (lastBlock === null) {
    setTile("cdDays", DASH, "blocks until the end of its window",
      "the window end height is not published in this sample");
  } else if (tip > lastBlock) {
    setTile("cdDays", "0", "blocks until the end of its window",
      "block " + fmt(lastBlock) + ", the last block it covers, is behind us");
  } else {
    const toEnd = lastBlock - tip;
    setTile("cdDays", fmt(toEnd),
      "blocks until block " + fmt(lastBlock) + ", the last it covers",
      "about " + days(toEnd) + " days, at ~10 min/block");
  }

  renderNotEnforcing(basis, rd, named);
}

// The not-enforcing count, as ONE line.
//
// It used to be a bordered sub-panel of its own, with its own heading, its own big numeral
// and three lines of explanation, saying 1,457 minus 1,276. The readiness tile beside it
// already gave the share, the software table gives the per-release breakdown, and the
// subtraction is not a third finding.
function renderNotEnforcing(basis, rd, named) {
  const line = $("neNote");
  if (!line) return;
  if (!basis || rd === null || !(basis.total > 0)) {
    line.textContent = !basis
      ? "This sample publishes no per-release counts, so there is nothing to measure " +
        "readiness against."
      : "This sample publishes no list of the releases enforcing this rule, so readiness " +
        "cannot be scored from it.";
    return;
  }
  line.textContent = fmt(rd.notReady) + " of the " + fmt(basis.total) + " " + basis.label +
    (rd.notReady === 1 ? " is" : " are") + " not on a release enforcing " +
    (named || "the rule") + ". Which release each node runs is in the software table below. " +
    "Counts come from the user agent each node reported, matched against the list of " +
    "enforcing releases in the published sample. A node on an older release is only on a " +
    "different chain once a block actually breaks the rule.";
}

// ---- Software in use: ONE table, one row per canonical release ----
// Merges what used to be four panels: the version bars, the archival/pruned split, the
// release-adoption table and the per-version not-enforcing list. Current counts come from
// data.json (versions_storage when published, else versions), first-seen and peak from
// releases.json; either fetch may be missing, and each column degrades to an em-dash on its
// own rather than taking the section down.
function renderSoftware() {
  const d = DATA;
  if (!d) return;
  const basis = softwareBasis(d);
  const { cur, next } = policyTargets(d);
  // The Enforces column follows the countdown: the next rule when the sample published a
  // list for it, otherwise the rule in force. The header names whichever it is, so the
  // column is never ambiguous about which rule it answers for.
  const enf = (next && Array.isArray(next.list)) ? next
            : (Array.isArray(cur.list) ? cur : null);
  const enfSet = enf ? new Set(enf.list.map(String)) : null;
  $("verEnfHead").textContent = enf
    ? "Enforces " + (enf.name || "the rule")
    : "Enforces";

  // first-seen / last-seen / peak, keyed by the same canonical release string
  const rel = new Map();
  if (Array.isArray(RELEASE_ROWS)) {
    for (const r of RELEASE_ROWS) {
      if (!obj(r) || typeof r.ua !== "string") continue;
      rel.set(r.ua, r);
    }
  }

  const rows = new Map();
  if (basis) {
    for (const r of basis.rows) {
      const key = (r.early ? "\u0001" : "") + r.ua;   // no user agent holds a control character
      const prev = rows.get(key);
      // One line per canonical release even if the publisher ever emits two keys that
      // canonicalize together: sum rather than overwrite.
      rows.set(key, prev
        ? { ua: r.ua, early: r.early, archival: prev.archival === null ? r.archival : prev.archival + r.archival,
            pruned: prev.pruned === null ? r.pruned : prev.pruned + r.pruned,
            total: prev.total + r.total }
        : { ua: r.ua, early: r.early, archival: r.archival, pruned: r.pruned, total: r.total });
    }
  }
  // Releases the crawler has seen before but not in this sample: kept, at zero, and
  // collapsed below so the main table stays the size of the live network.
  const gone = [];
  for (const ua of rel.keys()) if (!rows.has(ua)) gone.push(ua);

  const dayOf = ts => { const t = numOr(ts, null);
    return t === null || t <= 0 ? DASH : dayLabel(new Date(t * 1000)); };
  const peakCell = r => {
    // nodes_* is the node-count view; peak_*/now_* keep their original share meaning for
    // other readers of releases.json and are not used here.
    const c = r ? numOr(r.nodes_peak, null) : null;
    if (c === null) return DASH;
    const when = dayOf(r.nodes_peak_ts);
    return fmt(c) + (when === DASH ? "" : " · " + when);
  };

  // A node that reported no user agent at all keys the release maps under "", which
  // rendered as an empty cell: a row with counts beside it and nothing saying what it was.
  // Name it instead. The raw "" key is still what every lookup uses, so enforcing
  // membership, releases.json matching and the sums are untouched.
  const uaLabel = ua => ua === "" ? "(no user agent)" : ua;
  const nameCell = (ua, early) => {
    const tag = early ? EARLY_TAG : releaseTag(ua);
    return el("td", { class: "ua" }, uaLabel(ua),
      tag ? el("span", { class: "tag" }, " — " + tag) : null);
  };
  const enfCell = r => enfSet ? (!r.early && enfSet.has(r.ua) ? "yes" : "no") : DASH;

  const body = [...rows.values()].sort((a, b) => b.total - a.total ||
    (a.ua < b.ua ? -1 : a.ua > b.ua ? 1 : 0));
  $("versionRows").replaceChildren(...(body.length
    ? body.map(r => {
        const x = r.early ? null : rel.get(r.ua) || null;   // first seen / peak are the release's
        return el("tr", null,
          nameCell(r.ua, r.early),
          el("td", { class: "n" }, r.archival === null ? DASH : fmt(r.archival)),
          el("td", { class: "n" }, r.pruned === null ? DASH : fmt(r.pruned)),
          el("td", { class: "n" }, fmt(r.total)),
          el("td", { class: "n" }, pctStr(pctOf(r.total, basis.total))),
          el("td", { class: "n" }, enfCell(r)),
          el("td", { class: "n" }, dayOf(x && x.first_ts)),
          el("td", { class: "n" }, peakCell(x)));
      })
    : [el("tr", null, el("td", { colspan: "8", style: "color:var(--text-3)" },
        "This sample publishes no per-release counts, so there is nothing to break down."))]));

  // Totals row. With versions_storage published it equals the headline count by
  // construction (the publisher sums the same population into storage_*).
  $("versionTotals").replaceChildren(...(basis
    ? [el("td", null, "All releases"),
       el("td", { class: "n" }, basis.archival === null ? DASH : fmt(basis.archival)),
       el("td", { class: "n" }, basis.pruned === null ? DASH : fmt(basis.pruned)),
       el("td", { class: "n" }, fmt(basis.total)),
       el("td", { class: "n" }, "100%"),
       el("td", { class: "n" }, DASH),
       el("td", { class: "n" }, DASH),
       el("td", { class: "n" }, DASH)]
    : []));

  // Caption: what the numbers are counted over, and the two honest caveats.
  const mixed = [...rel.values()].some(r => r.nodes_peak_basis && r.nodes_now_basis &&
    r.nodes_peak_basis !== r.nodes_now_basis);
  const head = !basis
    ? "This sample publishes no per-release counts."
    : basis.kind === "storage"
      ? fmt(basis.total) + " BLAKE2b nodes completed a handshake in the last " +
        fmt(POLL_FRESH_SECONDS / 60 | 0) + " minutes: " + fmt(basis.archival) + " archival, " +
        fmt(basis.pruned) + " pruned" +
        (basis.other > 0 ? ", " + fmt(basis.other) + " advertising neither" : "") +
        ". The totals row is the headline count at the top of the page."
      : "This sample does not publish the per-release archival/pruned split, so those two " +
        "columns are em-dashes and Total is the count of nodes the seeder rates good (" +
        fmt(basis.total) + "), which excludes pruned nodes. The split appears here as soon " +
        "as the seed publishes it.";
  $("versionNote").textContent = head +
    " Peak is the highest number of nodes this crawler has ever seen on a release, and the " +
    "UTC day it saw it; the peak share behind it is left out below 50 nodes, where a share " +
    "off a handful of nodes says nothing." +
    (mixed ? " Peaks dated before the seed began publishing the archival/pruned split were " +
      "measured over the narrower rated-good set, so a release's peak can step up at that " +
      "point: that is a change of measurement, not adoption." : "") +
    " A lower bound measured by one crawler.";

  // ---- releases no longer seen ----
  const wrap = $("goneWrap");
  const GONE_CAP = 100;
  if (!gone.length) { wrap.hidden = true; return; }
  wrap.hidden = false;
  gone.sort((a, b) => numOr(rel.get(b).nodes_peak, 0) - numOr(rel.get(a).nodes_peak, 0));
  const shown = gone.slice(0, GONE_CAP);
  $("goneSummary").textContent = fmt(gone.length) +
    (gone.length === 1 ? " release no longer seen" : " releases no longer seen");
  $("goneRows").replaceChildren(...shown.map(ua => {
    const x = rel.get(ua);
    return el("tr", null,
      nameCell(ua),
      el("td", { class: "n" }, peakCell(x)),
      el("td", { class: "n" }, dayOf(x.first_ts)),
      el("td", { class: "n" }, dayOf(x.last_ts)));
  }));
  $("goneNote").textContent = (shown.length < gone.length
    ? "Showing the " + fmt(shown.length) + " of " + fmt(gone.length) + " with the highest peak. "
    : "") + "Seen by this crawler at some point, but not in the current sample. Full " +
    "machine-readable list: releases.json.";
}

// ---- Software share: a pie over the same basis as the software table ----
// Every user agent lands in exactly one slice, so the slices sum to the table's totals row.
// Classification order matters: Plumb first (an OracleKnots or PATUM build carrying a Plumb
// token is a Plumb node), then release candidates, then anything that is not an official
// Knots build, and only then Knots by its Satoshi:X.Y.Z base. User agents are
// attacker-controlled; everything below reaches the DOM as text nodes or setAttribute
// values, never as markup.
const VP_MIN_SHARE = 2;          // a Knots release under this % of the basis folds into one slice
const VP_MAX_RELEASES = 4;       // and at most this many Knots releases get their own slice
const VP_LABEL_SHARE = 3;        // no on-slice label under this %
// Knots release colours are picked by patch number, not by rank, so a release keeps its
// colour as shares move. Consecutive releases (29.4.3 -> 29.5.0 -> 29.5.1) step through the
// four slots in cycle order, and every cyclic neighbour in this order was validated, as was
// each slot against the release-candidate colour that follows the oldest release.
// Plumb, Older Knots and Other are three neutrals of different lightness, not hues: no
// fork gets an alarm colour, and the neutrals separate the variable Knots boundary from
// the fixed tail (every non-red hue for Plumb failed a CVD or normal-vision gate).
const VP_POOL = ["var(--vp-1)", "var(--vp-2)", "var(--vp-3)", "var(--vp-4)"];
const VP_FIXED = { older: "var(--vp-older)", rc: "var(--vp-rc)",
                   plumb: "var(--vp-plumb)", other: "var(--vp-other)" };
const VP_SAT = /\/Satoshi:(\d+)\.(\d+)(?:\.(\d+))?(?=[(\/])/;
let VP_OPEN = null;              // key of the slice whose breakdown is open

function vpClassify(ua, early) {
  if (/plumb/i.test(ua)) {
    const m = /plumb:?(\d+)/i.exec(ua);
    return { key: "plumb", sub: m ? "Plumb " + Number(m[1]) : "Plumb (no version number)" };
  }
  // A user agent that is not a verified Knots release goes in "Other" with the renamed
  // forks: never a Knots slice, and never under "Release candidates" either, which would
  // present a made-up rc as an official pre-release. This subsumes the old
  // oracle/not-Knots test (both fail the shape check) and also catches a modified Knots
  // segment, e.g. a git build /Knots:20260508-abc1234/, which used to be drawn as a release.
  if (early) return { key: "other", sub: ua + " — " + EARLY_TAG };
  if (!isVerifiedKnots(ua, sampleTs())) return { key: "other", sub: ua };
  if (/rc\d/i.test(ua)) return { key: "rc", sub: ua };
  const m = VP_SAT.exec(ua);
  if (!m) return { key: "other", sub: ua };   // says Knots but carries no Satoshi base version
  const ver = [Number(m[1]), Number(m[2]), Number(m[3] || 0)];
  return { key: "knots:" + ver.join("."), ver, sub: ua };
}
const vpCmpVer = (a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2];

function vpSlices(basis) {
  const groups = new Map();
  const add = (key, init, sub, n) => {
    let g = groups.get(key);
    if (!g) { g = Object.assign({ key, total: 0, members: new Map() }, init); groups.set(key, g); }
    g.total += n;
    g.members.set(sub, (g.members.get(sub) || 0) + n);
  };
  for (const r of basis.rows) {
    if (!(r.total > 0)) continue;
    const c = vpClassify(r.ua, r.early);
    add(c.key, c.ver ? { kind: "knots", ver: c.ver, name: "Knots " + c.ver.join(".") }
                     : { kind: c.key }, c.sub, r.total);
  }
  const knots = [...groups.values()].filter(g => g.kind === "knots");
  const big = knots.filter(g => g.total / basis.total * 100 >= VP_MIN_SHARE)
    .sort((a, b) => b.total - a.total || vpCmpVer(b.ver, a.ver)).slice(0, VP_MAX_RELEASES);
  const small = knots.filter(g => !big.includes(g));
  big.sort((a, b) => vpCmpVer(b.ver, a.ver));            // newest first

  // Colours, oldest first so an incumbent keeps its slot and a newcomer that collides moves.
  const used = new Set();
  for (const g of big.slice().reverse()) {
    let s = g.ver[2] % VP_POOL.length;
    while (used.has(s)) s = (s + 1) % VP_POOL.length;
    used.add(s); g.color = VP_POOL[s];
  }
  const out = big.slice();
  if (small.length) {
    // "Older" only when it is true: a new release still under the threshold must not be
    // filed under a name that says it is old.
    const oldest = big.length ? big[big.length - 1].ver : null;
    const allOlder = oldest && small.every(g => vpCmpVer(g.ver, oldest) < 0);
    const members = new Map();
    for (const g of small) members.set(g.name, g.total);
    out.push({ key: "older", kind: "older", color: VP_FIXED.older, members,
               name: allOlder ? "Older Knots" : "Other Knots releases",
               total: small.reduce((s, g) => s + g.total, 0) });
  }
  const NAMES = { rc: "Release candidates", plumb: "Plumb", other: "Other" };
  for (const k of ["rc", "plumb", "other"]) {
    const g = groups.get(k);
    if (g) out.push(Object.assign(g, { name: NAMES[k], color: VP_FIXED[k] }));
  }
  const pct = largestRemainder(out.map(g => g.total / basis.total * 100));
  out.forEach((g, i) => { g.share = g.total / basis.total * 100; g.pct = pct[i]; });
  return out;
}

const SVGNS = "http://www.w3.org/2000/svg";
const svgEl = (tag, attrs) => {
  const e = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  return e;
};
const vpPctLabel = g => g.pct === 0 ? "<1%" : g.pct + "%";
// Drill-down shares: one decimal on every row so rows compare at the same precision; a
// nonzero share that would print as 0.0 says "<0.1%" instead of claiming zero.
const vpPct1 = p => p === null ? DASH
  : p > 0 && p < 0.05 ? "<0.1%" : p.toFixed(1) + "%";

function renderVersionPie() {
  const sec = $("versionPieSection");
  if (!sec) return;
  const basis = DATA ? softwareBasis(DATA) : null;
  if (!basis) { sec.hidden = true; return; }
  sec.hidden = false;
  const slices = vpSlices(basis);
  if (VP_OPEN && !slices.some(g => g.key === VP_OPEN)) VP_OPEN = null;

  $("vpCap").textContent = "Share of the " + fmt(basis.total) + " " + basis.label +
    ", the same count as the table below. Select a slice to list what is in it.";

  // ---- the pie ----
  const R = 118, LR = R * 0.66, POP = 7;
  const n1 = v => Math.round(v * 100) / 100;
  const svg = svgEl("svg", { viewBox: "-130 -130 260 260", role: "img",
    "aria-label": "Pie chart of " + fmt(basis.total) + " nodes by software: " +
      slices.map(g => g.name + " " + fmt(g.total) + " (" + vpPctLabel(g) + ")").join(", ") + "." });
  const gSlices = svgEl("g"), gLabels = svgEl("g", { "aria-hidden": "true" });
  let a0 = -Math.PI / 2;
  for (const g of slices) {
    const sweep = g.total / basis.total * 2 * Math.PI;
    const a1 = a0 + sweep, mid = a0 + sweep / 2;
    let shape;
    if (slices.length === 1) {
      shape = svgEl("circle", { cx: 0, cy: 0, r: R });
    } else {
      const x0 = n1(R * Math.cos(a0)), y0 = n1(R * Math.sin(a0));
      const x1 = n1(R * Math.cos(a1)), y1 = n1(R * Math.sin(a1));
      shape = svgEl("path", { d: "M0 0L" + x0 + " " + y0 + "A" + R + " " + R + " 0 " +
        (sweep > Math.PI ? 1 : 0) + " 1 " + x1 + " " + y1 + "Z" });
    }
    shape.setAttribute("class", "vp-slice");
    shape.setAttribute("style", "fill:" + g.color);
    shape.dataset.key = g.key;
    if (g.key === VP_OPEN) {
      shape.classList.add("sel");
      shape.setAttribute("transform", "translate(" + n1(POP * Math.cos(mid)) + " " +
        n1(POP * Math.sin(mid)) + ")");
    }
    const t = svgEl("title");
    t.textContent = g.name + ": " + fmt(g.total) + " nodes (" + vpPctLabel(g) + ")";
    shape.append(t);
    shape.addEventListener("click", () => vpToggle(g.key));
    gSlices.append(shape);
    if (g.share >= VP_LABEL_SHARE) {
      const off = g.key === VP_OPEN ? POP : 0;
      const lbl = svgEl("text", { class: "vp-lbl", x: n1((LR + off) * Math.cos(mid)),
        y: n1((LR + off) * Math.sin(mid)), "text-anchor": "middle", "dominant-baseline": "central" });
      lbl.textContent = vpPctLabel(g);
      gLabels.append(lbl);
    }
    a0 = a1;
  }
  svg.append(gSlices, gLabels);
  const host = $("vpHost");
  host.classList.toggle("has-sel", VP_OPEN !== null);
  host.replaceChildren(svg);

  // ---- legend: one button per slice ----
  $("vpLegend").replaceChildren(...slices.map(g => {
    const b = el("button", { type: "button", class: "vp-leg", "aria-controls": "vpDrill",
        "aria-expanded": g.key === VP_OPEN ? "true" : "false" },
      el("span", { class: "vp-sw", style: "background:" + g.color, "aria-hidden": "true" }),
      el("span", { class: "vp-name" }, g.name),
      el("span", { class: "vp-n" }, fmt(g.total)),
      el("span", { class: "vp-p" }, vpPctLabel(g)));
    b.addEventListener("click", () => vpToggle(g.key));
    return b;
  }));

  // ---- drill-down for the open slice ----
  const drill = $("vpDrill");
  const open = slices.find(g => g.key === VP_OPEN);
  if (!open) { drill.hidden = true; drill.replaceChildren(); return; }
  const by = open.kind === "plumb" ? "Plumb version"
           : open.kind === "older" ? "Release" : "User agent";
  const rows = [...open.members.entries()].sort((a, b) => b[1] - a[1] ||
    (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  drill.hidden = false;
  drill.replaceChildren(
    el("h3", null, open.name + ": " + fmt(open.total) +
      (open.total === 1 ? " node" : " nodes") + ", by " +
      (open.kind === "plumb" ? "Plumb version" : by.toLowerCase())),
    el("div", { class: "scroll" }, el("table", null,
      el("thead", null, el("tr", null,
        el("th", { scope: "col" }, by),
        el("th", { scope: "col", style: "text-align:right" }, "Nodes"),
        el("th", { scope: "col", style: "text-align:right" }, "Share of all"))),
      el("tbody", null, ...rows.map(([name, c]) => el("tr", null,
        el("td", by === "User agent" ? { class: "ua" } : null,
          name === "" ? "(no user agent)" : name),
        el("td", { class: "n" }, fmt(c)),
        el("td", { class: "n" }, vpPct1(pctOf(c, basis.total)))))))));
}

function vpToggle(key) {
  VP_OPEN = VP_OPEN === key ? null : key;
  // Re-render, then put focus back on the same legend button so a keyboard user does not
  // lose their place when the legend is rebuilt.
  const idx = [...$("vpLegend").children].findIndex(b => b === document.activeElement);
  renderVersionPie();
  if (idx >= 0 && $("vpLegend").children[idx]) $("vpLegend").children[idx].focus();
}

function renderStable(s) {
  if (!s || typeof s !== "object") throw new Error("stable-nodes.json is not an object");
  $("stQual").textContent = fmtOr(s.qualifying_count);
  $("stSeen").textContent = fmtOr(s.observed_count);
  const ageD = numOr(s.crawler_age_days, null);
  $("stAge").textContent = ageD === null ? DASH : ageD.toFixed(1);
  const crit = (s.criterion && typeof s.criterion === "object") ? s.criterion : {};
  const critPct = numOr(crit.threshold_pct, null);
  $("stCrit").textContent = (critPct === null || !crit.window)
    ? DASH
    : "≥" + critPct + "% over " + String(crit.window);

  // Addresses and window labels come off the wire; they are escaped like any other
  // remote string, and every uptime figure is guarded so a missing one cannot print NaN.
  const pctCell = v => {
    const x = numOr(v, null);
    if (x === null) return DASH;
    // clamp passes -0 straight through and (-0).toFixed(1) is "-0.0".
    const y = clamp(x, 0, 100);
    return (y === 0 ? 0 : y).toFixed(1) + "%";
  };
  // Which uptime columns to show. The table used to be a fixed 2h/1d/7d, but the window
  // the qualifying rule is actually decided on widens as the crawler ages, so on an 8h or
  // a 30d criterion the page listed three columns and the one the "qualifies" flag came
  // from was not among them: every number shown was then beside the point.
  //
  // The three defaults stay (they are the short/medium/long read most people want) and the
  // deciding window is added when it is not already one of them, in length order so the
  // columns still run shortest to longest. It is marked, so the reader can see which
  // column the bar was applied to.
  const win = (typeof crit.window === "string" && crit.window.trim()) ? crit.window.trim() : null;
  const cols = ["2h", "1d", "7d"];
  if (win && !cols.includes(win)) {
    // Sort by the label's own length in seconds. An unrecognised label sorts last rather
    // than being dropped: it is the deciding column, so it has to appear.
    const secs = lbl => { const m = /^(\d+)([hd])$/.exec(lbl);
      return m ? Number(m[1]) * (m[2] === "h" ? 3600 : 86400) : Infinity; };
    cols.push(win);
    cols.sort((a, b) => secs(a) - secs(b));
  }
  $("stableHead").replaceChildren(
    el("th", { scope: "col" }, "Address"),
    ...cols.map(c => el("th", { scope: "col", style: "text-align:right" }, c,
      c === win ? el("span", { class: "tag" }, " rule") : null)));

  const rows = Array.isArray(s.nodes) ? s.nodes.slice(0, 25) : [];
  $("stableRows").replaceChildren(...(rows.length
    ? rows.map(n => {
        const u = (n && n.uptime && typeof n.uptime === "object") ? n.uptime : {};
        return el("tr", null,
          el("td", { style: "font-family:var(--sans);font-size:12.5px;word-break:break-all" },
            String((n && n.address) != null ? n.address : DASH)),
          ...cols.map(c => el("td", { class: "n" }, pctCell(u[c]))));
      })
    : [el("tr", null, el("td", { colspan: String(cols.length + 1), style: "color:var(--text-3)" },
        "No node clears the bar yet. The crawler needs more observation time before any " +
        "longer-window figure is trustworthy."))]));
}

// ---- policy adoption over time (policy-history.json): exclusive buckets ----
// Reachable BLAKE2b nodes grouped by the newest policy their software enforces, each as a
// share of the reachable total, over time. Absent/short series hide the whole section.
let POLICY_SERIES = null;        // {pts:[{ts,reach,buckets}], ids:[...], labels:{}}
let POLICY_LABELS = {};
let POLICY_MIN = {};             // id -> enforcing_min_version, from policies.json

// First time the crawler saw a FINAL build (no -rcN) of an official Knots release at or above
// this policy's minimum version. Release candidates are left out on purpose: one rc node weeks
// before the release would otherwise pull the line to the wrong day. null = unknown, in which
// case no marker is drawn rather than a guessed one.
const OFFICIAL_UA = /\/Satoshi:(\d+\.\d+(?:\.\d+)?)(?:\([A-Za-z0-9 .,;_?@-]*\))?\/Knots:\d{8}(rc\d+)?\//;
function verParts(v) { const p = String(v).split(".").map(Number); while (p.length < 3) p.push(0); return p; }
function verAtLeast(a, b) { for (let i = 0; i < 3; i++) if (a[i] !== b[i]) return a[i] > b[i]; return true; }
function policyReleaseTs(id) {
  if (!Array.isArray(RELEASE_ROWS) || !/^\d+\.\d+(\.\d+)?$/.test(POLICY_MIN[id] || "")) return null;
  const min = verParts(POLICY_MIN[id]);
  let best = null;
  for (const r of RELEASE_ROWS) {
    const ts = numOr(r && r.first_ts, null);
    if (ts === null || ts <= 0 || typeof r.ua !== "string") continue;
    const m = OFFICIAL_UA.exec(r.ua);
    // ...and a real release, not merely a release-shaped string: a fork claiming a version
    // above the minimum would otherwise date the marker to the day that fork appeared.
    if (!m || m[2] || !verAtLeast(verParts(m[1]), min) || !isVerifiedKnots(r.ua, ts)) continue;
    if (best === null || ts < best) best = ts;
  }
  return best;
}
const PC_PALETTE = ["var(--beacon)", "var(--signal)", "var(--warn)", "var(--crit)", "var(--ok)"];

function pcColor(id, i, preFirst) { return id === "pre" ? "var(--text-3)" : PC_PALETTE[(i - (preFirst ? 1 : 0) + PC_PALETTE.length) % PC_PALETTE.length]; }
// Legend label for a bucket id. policies.json is the source, but it is an independent fetch
// that can 404 or fail on its own, and the legend then read "maturity45" -- an internal id
// the page never explains anywhere. data.json names the current and the next epoch itself
// (policy.short / next_policy.short), which between them cover the ids the chart is
// actually about, so fall back to those before showing a raw id.
function pcLabel(id) {
  const fromFile = POLICY_SERIES && POLICY_SERIES.labels && POLICY_SERIES.labels[id];
  if (fromFile) return String(fromFile);
  if (id === "pre") return "Pre-fork / older";
  for (const p of [obj(DATA && DATA.policy), obj(DATA && DATA.next_policy)]) {
    if (p && p.id === id) {
      const name = String(p.short || p.name || "").trim();
      if (name) return name;
    }
  }
  return id;
}

function renderPolicyHistory(h, labels) {
  const sec = $("policyChartSection");
  if (!sec) return;
  if (!Array.isArray(h)) { sec.hidden = true; return; }
  const pts = [];
  for (const raw of h) {
    if (!raw || typeof raw !== "object") continue;
    const ts = numOr(raw.ts, null);
    if (ts === null || ts <= 0) continue;
    const reach = Math.max(0, numOr(raw.b2b_reachable, 0));
    // buckets_recent / total_recent are the same grouping over the population every other
    // panel counts; buckets is the older rated-good view, which excludes pruned nodes and is
    // the fallback for points published before the newer pair existed. Preferred per point,
    // and the basis is kept so the sample where the two meet can be marked: the share steps
    // there, and that step is a change of measurement, not of adoption.
    // BOTH groupings are kept on the point; which one the chart draws is decided once, for
    // the whole series, below. buckets_recent / total_recent group the population every
    // other panel counts; buckets is the older rated-good view, which excludes pruned nodes.
    const br = obj(raw.buckets_recent), tr = Math.max(0, numOr(raw.total_recent, 0));
    const bg = obj(raw.buckets);
    const rec = br && tr > 0 ? { buckets: br, denom: tr } : null;
    const good = bg && reach > 0 ? { buckets: bg, denom: reach } : null;
    if (!rec && !good) continue;  // no denominator to divide by -> never a fake 0%
    pts.push({ ts, reach, rec, good });
  }
  pts.sort((a, b) => a.ts - b.ts);
  if (pts.length < 2) { sec.hidden = true; return; }
  // One basis for the whole chart, by the same rule every other chart here uses: the wider
  // population is drawn only once it has a week of its own samples behind it, so a short
  // tail of it is never spliced onto the end of the narrower line.
  const ch = chooseBasis(pts, p => p.rec !== null);
  for (const p of pts) {
    const side = basisPick(ch, p, p.rec, p.good);
    if (side) { p.buckets = side.buckets; p.denom = side.denom; }
  }
  const usable = pts.filter(p => p.buckets);
  if (usable.length < 2) { sec.hidden = true; return; }
  const ids = [];
  if (usable.some(p => "pre" in p.buckets)) ids.push("pre");
  for (const p of usable) for (const k of Object.keys(p.buckets)) if (!ids.includes(k)) ids.push(k);
  if (!ids.length) { sec.hidden = true; return; }
  POLICY_SERIES = { pts: usable, ids, labels: labels || {}, basis: ch,
                    switchTs: ch.switchTs };
  sec.hidden = false;
  drawPolicyChart();
}

function drawPolicyChart() {
  const host = $("pcHost");
  if (!host || !POLICY_SERIES || POLICY_SERIES.pts.length < 2) return;
  const { pts, ids } = POLICY_SERIES;
  const preFirst = ids[0] === "pre";
  const old = host.querySelector("svg"); if (old) old.remove();

  const W = Math.max(280, Math.round(numOr(host.clientWidth, 0) || 600));
  const H = W < 430 ? 200 : W < 640 ? 225 : 250;
  const padL = 36, padR = W < 430 ? 16 : 24, padT = 12, padB = 34;
  const pw = Math.max(10, W - padL - padR), ph = Math.max(10, H - padT - padB);
  const t0 = pts[0].ts, t1 = pts[pts.length - 1].ts, spanT = (t1 - t0) || 1;
  const n1 = v => Math.round(v * 10) / 10;
  const X = ts => padL + (ts - t0) / spanT * pw;
  const Y = pct => padT + (1 - clamp(pct, 0, 100) / 100) * ph;
  const shareAt = (p, id) => {
    const tot = Object.values(p.buckets).reduce((s, v) => s + Math.max(0, numOr(v, 0)), 0) ||
      p.denom || p.reach || 1;
    return Math.max(0, numOr(p.buckets[id], 0)) / tot * 100;
  };

  let grid = "";
  for (const v of [0, 25, 50, 75, 100]) {
    grid += '<line class="ch-grid" x1="' + padL + '" y1="' + n1(Y(v)) + '" x2="' + n1(padL + pw) +
      '" y2="' + n1(Y(v)) + '"/><text class="ch-axis" x="' + (padL - 7) + '" y="' + n1(Y(v) + 3.5) +
      '" text-anchor="end">' + v + "%</text>";
  }
  // Once the series itself crosses a year boundary, EVERY tick carries its year, including
  // the ones in the viewer's current year: on an axis the labels are read against each
  // other, and "19 Sep ... 4 Jan" with the year on only one end is harder to read than
  // either having it or neither.
  const spansYear = new Date(t0 * 1000).getUTCFullYear() !== new Date(t1 * 1000).getUTCFullYear();
  const tickLabel = d => spansYear ? dayLabelFull(d) : dayLabel(d);
  const nTicks = W < 420 ? 3 : W < 640 ? 4 : 6; const seen = new Set(); let xax = "";
  for (let k = 0; k < nTicks; k++) {
    const i = Math.round(k * (pts.length - 1) / (nTicks - 1));
    if (seen.has(i)) continue; seen.add(i);
    const p = pts[i], d = new Date(p.ts * 1000);
    const anchor = i === 0 ? "start" : i === pts.length - 1 ? "end" : "middle";
    xax += '<text class="ch-axis" x="' + n1(X(p.ts)) + '" y="' + (padT + ph + 15) +
      '" text-anchor="' + anchor + '">' + esc(tickLabel(d)) + "</text>";
  }
  let lines = "", markers = "", legend = [];
  ids.forEach((id, i) => {
    const col = pcColor(id, i, preFirst);
    let dpath = "";
    // Marker = when this policy's release first appeared, not when its bucket first went above
    // zero (a lone release-candidate node would put that weeks too early).
    const markTs = id === "pre" ? null : policyReleaseTs(id);
    // A policy's line starts at the first sample with a node in it; a flat 0% before that would
    // read as "available all along, unused". The pre-fork bucket runs from the start.
    const from = id === "pre" ? 0 : pts.findIndex(p => numOr(p.buckets[id], 0) > 0);
    if (from >= 0) for (const p of pts.slice(from)) dpath += (dpath ? " L" : "M") + n1(X(p.ts)) + " " + n1(Y(shareAt(p, id)));
    const last = pts[pts.length - 1];
    if (dpath) lines += '<path class="pc-line" d="' + dpath + '" style="stroke:' + col + '"/>' +
      '<circle class="pc-dot" cx="' + n1(X(last.ts)) + '" cy="' + n1(Y(shareAt(last, id))) +
      '" r="3.5" style="fill:' + col + '"/>';
    if (markTs && markTs > t0 && markTs <= t1) {
      markers += '<line class="ch-mark" x1="' + n1(X(markTs)) + '" y1="' + padT + '" x2="' +
        n1(X(markTs)) + '" y2="' + n1(padT + ph) + '"/>';
    }
    legend.push({ id, col, pct: shareAt(last, id) });
  });
  // The sample where the denominator widened to the nodes answering now gets no line here: two
  // days after a release marker, it read as another release. The caption states it instead.

  const aria = "Multi-line chart: BLAKE2b nodes grouped by the newest policy their " +
    "software enforces, each a percentage of the total, over time, the groups summing to 100.";
  host.insertAdjacentHTML("afterbegin",
    '<svg viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="xMidYMid meet" role="img" aria-label="' +
    esc(aria) + '">' + grid + xax + markers + lines + "</svg>");

  // Rounded with largest remainder, not one by one. Every node is in exactly one bucket, so
  // the shares really do sum to 100 and the caption and the aria label both say so -- but
  // rounding each share on its own turned 33.3/33.3/33.4 into 33/33/33, and the legend then
  // printed 99% next to a sentence promising 100.
  const legendPct = largestRemainder(legend.map(it => it.pct));
  $("pcLegend").replaceChildren(...legend.map((it, i) => el("span", { class: "pc-leg" },
    el("span", { class: "pc-sw", style: "background:" + it.col }),
    el("span", null, pcLabel(it.id) + " "),
    el("span", { class: "pv" }, legendPct[i] + "%"))));
  const last = pts[pts.length - 1];
  $("pcCap").textContent = fmt(pts.length) + " samples, " + utcLabel(pts[0].ts) + " to " +
    utcLabel(last.ts) + ". Each node counted once, in the newest policy its software " +
    "enforces, as a share of the " + fmt(last.denom) + " " +
    (POLICY_SERIES.basis.useNew ? "BLAKE2b nodes answering now" :
      "BLAKE2b nodes the seeder rated good") + " at the latest sample. " +
    "Dashed lines mark the first time the crawler saw a final (non-candidate) build of each " +
    "policy's release." +
    basisNote(POLICY_SERIES.basis,
              "the seeder's rated-good set",
              "every node answering", "sample", false);
}

// ---- spam share and node versions (spam-share.json) ----
// Two panels on one UTC-day axis: the daily spam share of block weight (cesspool.lol's sewage
// share) with each era's average, and the version shares of rated-good nodes. All aggregation is
// done by tools/gen_spam_share.py; this only validates and draws. Every value is untrusted:
// numbers only through numOr and range checks, text only through textContent, and the only links
// are the fixed cesspool URLs (the block one built from a number). A missing or unusable file
// hides the section; a file without usable block days shows the headline only.
let SPAM_SERIES = null;   // {days, groups, markers, eras, grader, last24, btime, height, ...}
const SS_NS = "http://www.w3.org/2000/svg";
const SS_BLUES = ["var(--ss-v1)", "var(--ss-v2)", "var(--ss-v3)", "var(--ss-v4)", "var(--ss-v5)"];
const SS_GROUP = /^(?:[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|Plumb|other)$/;
const SS_TYPE = /^[a-z0-9_-]{1,40}$/;
const SS_ERA =/^(?:all days|(?:before )?[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})$/;
const SS_STYLE = {
  halo: "paint-order:stroke;stroke:var(--surface);stroke-width:3px",
  era: "fill:var(--text);font-size:10.5px;font-weight:600;paint-order:stroke;stroke:var(--surface);stroke-width:3px"
};
const ssSvg = (name, attrs, text) => {
  const e = document.createElementNS(SS_NS, name);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  if (text !== null && text !== undefined) e.textContent = text;
  return e;
};
// "YYYY-MM-DD" -> UTC day number, or null when it is not a real calendar date.
const ssDay = s => {
  if (typeof s !== "string" || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(s)) return null;
  const ms = Date.parse(s + "T00:00:00Z");
  return Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 10) === s ? Math.round(ms / 864e5) : null;
};
const ssIso = n => new Date(n * 864e5).toISOString().slice(0, 10);
const ssLabel = s => MONTHS[+s.slice(5, 7) - 1] + " " + (+s.slice(8));
const ssP1 = v => v.toFixed(1);
const ssGroupLabel = g => g === "other" ? "other (renamed builds)" : g;
const ssTypeLabel = g => g === "other" ? "other kinds" : g.replace(/[-_]/g, " ");
// Virtual bytes, decimal units: vB under 1,000, then vKB, then vMB (one decimal).
const ssVb = v => {
  if (v < 1000) return fmt(Math.round(v)) + "\u00a0vB";
  const k = Math.round(v / 100) / 10;
  if (k < 1000) return k.toFixed(1) + "\u00a0vKB";
  return (Math.round(v / 1e5) / 10).toFixed(1) + "\u00a0vMB";
};

function renderSpamShare(d) {
  const sec = $("spamShareSection");
  if (!sec) return;
  if (!obj(d)) { sec.hidden = true; return; }
  const pct = v => { const x = numOr(v, null); return x !== null && x >= 0 && x <= 100 ? x : null; };
  const frac = v => { const x = numOr(v, null); return x !== null && x >= 0 && x <= 1 ? x : null; };

  let groups = Array.isArray(d.groups) ? d.groups.slice(0, 9) : [];
  if (!groups.length || groups.length > 8 || groups.some(g => typeof g !== "string" || !SS_GROUP.test(g)) ||
      new Set(groups).size !== groups.length) groups = [];

  // Spam types (optional): up to 8 ids, drawn as stacked areas under the daily spam line.
  let types = Array.isArray(d.types) ? d.types.slice(0, 9) : [];
  if (!types.length || types.length > 8 || types.some(g => typeof g !== "string" || !SS_TYPE.test(g)) ||
      new Set(types).size !== types.length) types = [];
  const tArr = v => {
    if (!types.length || !Array.isArray(v) || v.length !== types.length) return null;
    const a = v.map(pct);
    return a.every(x => x !== null) ? a : null;
  };
  // tv (optional): each kind's amount in virtual bytes, same order as t; only kept beside a t.
  const tvArr = (v, t) => {
    if (!t || !Array.isArray(v) || v.length !== types.length) return null;
    const a = v.map(x => { const y = numOr(x, null); return y !== null && y >= 0 && y <= 1e9 ? y : null; });
    return a.every(x => x !== null) ? a : null;
  };

  // Days: validated, then made dense (one entry per calendar day, null for a missing value)
  // because the x axis is position in this list.
  const rows = new Map();
  for (const r of Array.isArray(d.days) ? d.days.slice(0, 3000) : []) {
    if (!obj(r)) continue;
    const dn = ssDay(r.d);
    if (dn === null) continue;
    const n = numOr(r.n, 0);
    const w = pct(r.w), m = pct(r.m);
    // s2 / c2 are the version shares over the population every other panel counts
    // (archival and pruned together); s / c are the older rated-good pair. BOTH are kept on
    // the row: which one the band draws is decided once, for the whole series, below, by
    // the same rule the line charts use.
    const shares = v => {
      if (!Array.isArray(v) || v.length !== groups.length) return null;
      const t = v.map(pct);
      return t.every(x => x !== null) ? t : null;
    };
    const pos = v => { const x = numOr(v, null); return x !== null && x > 0 ? x : null; };
    const sRecent = shares(r.s2), sGood = shares(r.s);
    const t = n > 0 && w !== null ? tArr(r.t) : null;
    rows.set(dn, { w: n > 0 ? w : null, m: n > 0 ? m : null, n: n > 0 ? n : 0,
                   sRecent, sGood, cRecent: sRecent ? pos(r.c2) : null,
                   cGood: sGood ? pos(r.c) : null,
                   t, tv: tvArr(r.tv, t) });
  }
  const keys = [...rows.keys()].sort((a, b) => a - b);
  const days = [];
  if (groups.length && keys.length && keys[keys.length - 1] - keys[0] < 3000) {
    for (let k = keys[0]; k <= keys[keys.length - 1]; k++) {
      const r = rows.get(k) || { w: null, m: null, n: 0, sRecent: null, sGood: null,
                                 cRecent: null, cGood: null, t: null, tv: null };
      days.push({ date: ssIso(k), ts: k * 86400, w: r.w, m: r.m, n: r.n, t: r.t, tv: r.tv,
                  sRecent: r.sRecent, sGood: r.sGood, cRecent: r.cRecent, cGood: r.cGood });
    }
  }
  // One basis for the whole band. This axis is UTC days, not hourly samples, so the same
  // "a week of its own history" rule is 7 here rather than 168.
  const spamBasis = chooseBasis(days, d => d.sRecent !== null, 7);
  for (const d of days) {
    d.s = basisPick(spamBasis, d, d.sRecent, d.sGood);
    d.c = d.s === null ? null : (d.s === d.sRecent ? d.cRecent : d.cGood);
    d.sb = d.s === null ? null : (d.s === d.sRecent ? "recent" : "good");
  }
  const haveChart = days.filter(x => x.w !== null).length >= 2;
  const idx = {}; days.forEach((x, i) => { idx[x.date] = i; });

  const markers = [];
  for (const r of haveChart && Array.isArray(d.releases) ? d.releases.slice(0, 40) : []) {
    if (!obj(r) || typeof r.v !== "string" || !/^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$/.test(r.v)) continue;
    if (typeof r.d === "string" && r.d in idx) markers.push({ v: r.v, date: r.d });
  }
  const eras = [];
  for (const r of haveChart && Array.isArray(d.eras) ? d.eras.slice(0, 40) : []) {
    if (!obj(r) || typeof r.name !== "string" || !SS_ERA.test(r.name)) continue;
    const w = pct(r.w), m = pct(r.m), n = numOr(r.n, null);
    if (w === null || m === null || n === null || n < 0) continue;
    if (typeof r.start === "string" && r.start in idx && typeof r.end === "string" && r.end in idx &&
        idx[r.start] <= idx[r.end]) eras.push({ name: r.name, start: r.start, end: r.end, w, m, n });
  }
  // First day with version data, and the run of small-sample days that starts there.
  const smallBelow = numOr(d.small_below, 0);
  const firstS = days.findIndex(x => x.s);
  let smallEnd = -1, smallMin = 0, smallMax = 0;
  if (firstS >= 0) {
    let i = firstS;
    while (i < days.length && days[i].s && days[i].c !== null && days[i].c < smallBelow) i++;
    smallEnd = i - 1;
    if (smallEnd >= firstS) {
      const cs = days.slice(firstS, smallEnd + 1).map(x => x.c);
      smallMin = Math.min(...cs); smallMax = Math.max(...cs);
    }
  }
  // Type split only when some day has it. A type is "new" when the earlier days with a split
  // (at least 8) never showed it above 0.05% and one of the last 7 days shows it at 0.5% or more:
  // a type nobody has seen before, or an `unknown` jump, is the first sign of a new spam method.
  const haveTypes = haveChart && days.some(x => x.t);
  const newTypes = [];
  if (haveTypes) {
    const ti = days.map((x, i) => x.t ? i : -1).filter(i => i >= 0);
    const edge = ti[ti.length - 1] - 7;
    const base = ti.filter(i => i <= edge), recent = ti.filter(i => i > edge);
    if (base.length >= 8) {
      types.forEach((g, gi) => {
        if (g === "other") return;
        if (Math.max(...base.map(i => days[i].t[gi])) < 0.05 && Math.max(...recent.map(i => days[i].t[gi])) >= 0.5) newTypes.push(g);
      });
    }
  }
  let last24t = null, last24tv = null;
  if (haveTypes && obj(d.last24h)) { last24t = tArr(d.last24h.t); last24tv = tvArr(d.last24h.tv, last24t); }
  const haveTv = haveTypes && (!!last24tv || days.some(x => x.tv));
  const gv = typeof d.grader_version === "string" && /^[A-Za-z0-9.+_-]{1,64}$/.test(d.grader_version)
    ? d.grader_version : null;
  const lb = obj(d.latest_block) ? d.latest_block : null;
  const height = lb ? numOr(lb.height, null) : null;
  const btime = lb ? numOr(lb.time, null) : null;
  // The first day drawn on the wider population, when the series carries both. Marked with
  // the same dashing as a release marker and named in the note under the chart.
  // Only ever -1 or one index: sb is "recent" from the chosen switch onward and "good"
  // before it, and when the wider basis has not earned the switch yet no day carries
  // "recent" at all, so no marker is drawn.
  let switchIdx = -1, prevBasis = null;
  for (let i = 0; i < days.length; i++) {
    if (!days[i].s) continue;
    if (prevBasis === "good" && days[i].sb === "recent") { switchIdx = i; break; }
    prevBasis = days[i].sb;
  }
  const lastBasis = (() => {
    for (let i = days.length - 1; i >= 0; i--) if (days[i].s) return days[i].sb;
    return null;
  })();
  SPAM_SERIES = {
    days, idx, groups: haveChart ? groups : [], markers, eras, haveChart,
    types: haveTypes ? types : [], newTypes, last24t, last24tv, haveTv, switchIdx, lastBasis,
    smallBelow, spamBasis,
    grader: gv, last24: obj(d.last24h) ? frac(d.last24h.share) : null,
    btime: btime !== null && btime > 0 ? btime : null,
    height: height !== null && height > 0 ? Math.floor(height) : null,
    firstPartial: d.first_partial === true, firstS, smallEnd, smallMin, smallMax,
    cursor: Math.max(0, days.length - 1)
  };
  sec.hidden = false;
  drawSpamChart();
}

function ssBandColour(groups, g) {
  if (g === "Plumb") return "var(--ss-plumb)";
  if (g === "other") return "var(--ss-other)";
  const vers = groups.filter(x => x !== "Plumb" && x !== "other");
  return SS_BLUES[Math.max(0, SS_BLUES.length - vers.length) + vers.indexOf(g)] || SS_BLUES[SS_BLUES.length - 1];
}
function ssSwatch(S, g) {
  const col = ssBandColour(S.groups, g);
  const s = ssSvg("svg", { width: 16, height: 12, "aria-hidden": "true" });
  s.appendChild(ssSvg("rect", { x: 0, y: 1, width: 16, height: 10, fill: col,
    stroke: (g === "Plumb" || g === "other") ? col : "var(--text-3)", "stroke-width": 0.5 }));
  if (g === "other") s.appendChild(ssSvg("path", { d: "M0 11L11 0M5 11L16 0", stroke: "var(--surface)", "stroke-width": 1.5 }));
  return s;
}
// Spam type colours depend on the id only, never on rank: known ids are fixed, `unknown` is the
// red, `other` the muted grey, any other id hashes (FNV-1a) into the same 8-colour palette.
const SS_TYPE_FIXED = { "inscription": 1, "fake-multisig": 2, "fake-multisig-padded": 3, "opreturn-data": 4,
  "witness-data": 5, "fake-multisig-equal": 6, "runes": 7, "bare-multisig": 8 };
function ssTypeColour(S, g) {
  if (g === "unknown") return "var(--ss-unknown)";
  if (g === "other") return "var(--ss-tother)";
  let k = Object.prototype.hasOwnProperty.call(SS_TYPE_FIXED, g) ? SS_TYPE_FIXED[g] : 0;
  if (!k) {
    let h = 0x811c9dc5;
    for (let i = 0; i < g.length; i++) { h ^= g.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
    k = 1 + h % 8;
  }
  return "var(--ss-t" + k + ")";
}
function ssTypeSwatch(S, g) {
  const col = ssTypeColour(S, g);
  const s = ssSvg("svg", { width: 16, height: 12, "aria-hidden": "true" });
  s.appendChild(ssSvg("rect", { x: 0, y: 1, width: 16, height: 10, fill: col }));
  if (g === "other") s.appendChild(ssSvg("path", { d: "M0 11L11 0M5 11L16 0", stroke: "var(--surface)", "stroke-width": 1.5 }));
  return s;
}
function ssLegend(S) {
  const items = [];
  const add = (svg, text) => items.push(el("li", null, svg, el("span", null, text)));
  for (const g of S.groups) add(ssSwatch(S, g), ssGroupLabel(g));
  if (S.types.length) {
    items.push(el("li", { class: "brk", "aria-hidden": "true" }));
    items.push(el("li", { class: "lbl" }, "spam by kind:"));
    for (const g of S.types) {
      add(ssTypeSwatch(S, g), ssTypeLabel(g) + (S.newTypes.includes(g) ? " (new)" : ""));
      if (S.newTypes.includes(g)) items[items.length - 1].classList.add("ss-unk");
    }
    items.push(el("li", { class: "brk", "aria-hidden": "true" }));
  }
  let s = ssSvg("svg", { width: 18, height: 12, "aria-hidden": "true" });
  s.appendChild(ssSvg("line", { x1: 0, x2: 18, y1: 6, y2: 6, stroke: "var(--beacon)", "stroke-width": 2.5, "stroke-linecap": "round" }));
  add(s, "Spam share of block weight (daily, weighted)");
  s = ssSvg("svg", { width: 18, height: 12, "aria-hidden": "true" });
  s.appendChild(ssSvg("line", { x1: 0, x2: 18, y1: 6, y2: 6, stroke: "var(--text-2)", "stroke-width": 1.5 }));
  add(s, "Era weighted average");
  if (S.markers.length) {
    s = ssSvg("svg", { width: 18, height: 12, "aria-hidden": "true" });
    s.appendChild(ssSvg("line", { x1: 9, x2: 9, y1: 0, y2: 12, stroke: "var(--text-2)", "stroke-width": 1.5, "stroke-dasharray": "3 2" }));
    add(s, "Dashed line: version first seen by the census");
  }
  if (S.smallEnd >= S.firstS && S.firstS >= 0) {
    s = ssSvg("svg", { width: 16, height: 12, "aria-hidden": "true" });
    s.appendChild(ssSvg("rect", { x: 0, y: 1, width: 16, height: 10, fill: "var(--surface-2)", stroke: "var(--text-3)", "stroke-width": 0.5 }));
    s.appendChild(ssSvg("path", { d: "M-2 11L9 0M3 13L16 0M9 13L18 4", stroke: "var(--text-3)", "stroke-width": 1 }));
    add(s, "Hatched: small census sample (" + fmt(S.smallMin) + " to " + fmt(S.smallMax) +
      " nodes), before " + S.days[S.smallEnd + 1 < S.days.length ? S.smallEnd + 1 : S.smallEnd].date);
  }
  $("ssLegend").replaceChildren(...items);
}

function drawSpamChart() {
  const S = SPAM_SERIES, box = $("ssHost");
  if (!box || !S) return;
  const days = S.days, N = days.length;
  const chartEls = ["ssLegend", "ssHost", "ssReadout", "ssHint", "ssEras"];
  for (const id of chartEls) { const e = $(id); if (e) e.hidden = !S.haveChart; }
  drawSpamHeadline(S);
  if (!S.haveChart) { box.replaceChildren(); return; }

  const W = Math.max(280, Math.floor(numOr(box.clientWidth, 0) || 600));
  const narrow = W < 520;
  const ml = narrow ? 32 : 40, mr = narrow ? 6 : 12, mt = 40, mb = 26;
  const pw = W - ml - mr;
  const hTop = narrow ? 130 : 170, hBot = narrow ? 150 : 190, gap = 40;
  const H = mt + hTop + gap + hBot + mb;
  const top = { y: mt, h: hTop }, bot = { y: mt + hTop + gap, h: hBot };
  const spamMax = Math.max(...days.map(x => x.w === null ? 0 : x.w));
  const ymax = Math.max(10, Math.ceil(spamMax / 10) * 10);
  const X = i => ml + i / (N - 1) * pw;
  const Ys = v => top.y + top.h * (1 - v / ymax);
  const Yv = v => bot.y + bot.h * (1 - v / 100);
  const step = pw / (N - 1);
  const f = v => v.toFixed(1);
  const halo = SS_STYLE.halo;

  const svg = ssSvg("svg", { width: W, height: H, viewBox: "0 0 " + W + " " + H, role: "img",
    "aria-label": "Daily spam share of block weight" + (S.types.length ? " split by spam kind" : "") +
      ", with each era's average, above stacked node version shares, " +
      days[0].date + " to " + days[N - 1].date });
  const defs = ssSvg("defs");
  const pat = ssSvg("pattern", { id: "ssHatch", width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" });
  pat.appendChild(ssSvg("line", { x1: 0, y1: 0, x2: 0, y2: 6, stroke: "var(--surface)", "stroke-width": 2.5 }));
  defs.appendChild(pat);
  const patO = ssSvg("pattern", { id: "ssHatchO", width: 4, height: 4, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" });
  patO.appendChild(ssSvg("line", { x1: 0, y1: 0, x2: 0, y2: 4, stroke: "var(--surface)", "stroke-width": 1.5 }));
  defs.appendChild(patO);
  svg.appendChild(defs);

  const yaxis = (ticks, Y) => ticks.forEach(t => {
    svg.appendChild(ssSvg("line", { x1: ml, x2: ml + pw, y1: Y(t), y2: Y(t), stroke: "var(--line-soft)", "stroke-width": 1 }));
    svg.appendChild(ssSvg("text", { x: ml - 5, y: Y(t) + 3.5, "text-anchor": "end", class: "ch-axis" }, t + "%"));
  });
  const ticksSpam = []; for (let t = 0; t <= ymax; t += ymax > 40 ? 20 : 10) ticksSpam.push(t);
  yaxis(ticksSpam, Ys);
  yaxis([0, 50, 100], Yv);
  const title = (y, text) => svg.appendChild(ssSvg("text", { x: ml, y, "text-anchor": "start", class: "ch-axis", style: halo }, text));
  title(top.y - 6, "Spam share (weighted)");
  title(bot.y - 6, S.lastBasis === "recent"
    ? "Share of nodes answering, by version"
    : "Share of rated-good nodes by version");

  // x ticks: the 1st and 15th of each month, as many as fit
  const yb = bot.y + bot.h;
  let lastX = -1e9;
  days.forEach((x, i) => {
    const dom = +x.date.slice(8);
    if (dom !== 1 && dom !== 15) return;
    const px = X(i);
    if (px - lastX < (narrow ? 56 : 72) || px < ml + 14 || px > ml + pw - 14) return;
    lastX = px;
    svg.appendChild(ssSvg("line", { x1: px, x2: px, y1: yb, y2: yb + 4, stroke: "var(--text-3)" }));
    svg.appendChild(ssSvg("text", { x: px, y: yb + 17, "text-anchor": "middle", class: "ch-axis" }, ssLabel(x.date)));
  });
  svg.appendChild(ssSvg("line", { x1: ml, x2: ml + pw, y1: yb, y2: yb, stroke: "var(--text-3)" }));

  // stacked version areas, one run per stretch of days that have version data
  const gAreas = ssSvg("g");
  const runs = [];
  days.forEach((x, i) => {
    if (!x.s) return;
    const r = runs[runs.length - 1];
    if (r && r.b === i - 1) r.b = i; else runs.push({ a: i, b: i });
  });
  const cum = days.map(() => 0);
  S.groups.forEach((g, gi) => {
    for (const r of runs) {
      const tp = [], bt = [];
      const lo = r.a === r.b ? -step / 2 : 0, hi = r.a === r.b ? step / 2 : 0;
      for (let i = r.a; i <= r.b; i++) {
        const b0 = cum[i]; cum[i] = b0 + days[i].s[gi];
        tp.push([X(i) + (i === r.a ? lo : 0) + (i === r.b ? hi : 0), Yv(cum[i])]);
        bt.push([X(i) + (i === r.a ? lo : 0) + (i === r.b ? hi : 0), Yv(b0)]);
      }
      const pts = p => p[0].toFixed(1) + " " + p[1].toFixed(1);
      const dpath = "M" + tp.map(pts).join("L") + "L" + bt.reverse().map(pts).join("L") + "Z";
      const thin = g === "Plumb" || g === "other";
      const col = ssBandColour(S.groups, g);
      const a = ssSvg("path", { d: dpath, fill: col, stroke: thin ? col : "var(--surface)",
        "stroke-width": thin ? 1.6 : 1.5, "stroke-linejoin": "round" });
      a.appendChild(ssSvg("title", null, ssGroupLabel(g)));
      gAreas.appendChild(a);
      if (g === "other") gAreas.appendChild(ssSvg("path", { d: dpath, fill: "url(#ssHatchO)", stroke: "none" }));
    }
  });
  svg.appendChild(gAreas);
  // days without version data
  let gi0 = 0;
  while (gi0 < N) {
    if (days[gi0].s) { gi0++; continue; }
    let gi1 = gi0; while (gi1 + 1 < N && !days[gi1 + 1].s) gi1++;
    const x0 = gi0 === 0 ? X(0) : X(gi0) - step / 2, x1 = gi1 === N - 1 ? X(N - 1) : X(gi1) + step / 2;
    svg.appendChild(ssSvg("rect", { x: x0, y: bot.y, width: Math.max(0, x1 - x0), height: bot.h, fill: "var(--surface-2)", opacity: 0.55 }));
    if (gi0 === 0 && x1 - x0 > 56) {
      svg.appendChild(ssSvg("text", { x: (x0 + x1) / 2, y: bot.y + bot.h / 2 - 4, "text-anchor": "middle", class: "ch-axis" }, "no census"));
      svg.appendChild(ssSvg("text", { x: (x0 + x1) / 2, y: bot.y + bot.h / 2 + 9, "text-anchor": "middle", class: "ch-axis" }, "data yet"));
    }
    gi0 = gi1 + 1;
  }
  // The day the version stack changed population. Drawn across the bottom panel only: the
  // spam line above is unaffected by it.
  if (S.switchIdx > 0) {
    const sx = X(S.switchIdx) - step / 2;
    svg.appendChild(ssSvg("line", { x1: sx, x2: sx, y1: bot.y, y2: bot.y + bot.h,
      stroke: "var(--text-2)", "stroke-width": 1.5, "stroke-dasharray": "4 4" }));
  }
  // small census sample
  if (S.firstS >= 0 && S.smallEnd >= S.firstS) {
    const hx0 = X(S.firstS), hx1 = Math.min(ml + pw, X(S.smallEnd + 1));
    svg.appendChild(ssSvg("rect", { x: hx0, y: bot.y, width: Math.max(0, hx1 - hx0), height: bot.h, fill: "url(#ssHatch)", opacity: 0.85 }));
    svg.appendChild(ssSvg("line", { x1: hx1, x2: hx1, y1: bot.y, y2: bot.y + bot.h, stroke: "var(--surface)", "stroke-width": 1.5 }));
  }

  // spam share split by type: stacked areas under the spam line (same total height), one run per
  // stretch of days that have a split; days without one keep the plain line
  if (S.types.length) {
    const tr = [];
    days.forEach((x, i) => {
      if (!x.t) return;
      const r = tr[tr.length - 1];
      if (r && r.b === i - 1) r.b = i; else tr.push({ a: i, b: i });
    });
    // the per-type values are rounded; scale so the stack ends exactly on the line when it is that close
    const kk = days.map(x => {
      if (!x.t) return 1;
      const sum = x.t.reduce((p, q) => p + q, 0);
      return sum > 0 && Math.abs(sum - x.w) <= 0.5 ? x.w / sum : 1;
    });
    const gT = ssSvg("g");
    const tc = days.map(() => 0);
    S.types.forEach((g, gi) => {
      for (const r of tr) {
        const tp = [], bt = [];
        const half = r.a === r.b ? step / 2 : 0;
        for (let i = r.a; i <= r.b; i++) {
          const b0 = tc[i]; tc[i] = b0 + days[i].t[gi] * kk[i];
          const xa = X(i) - (i === r.a ? half : 0), xb = X(i) + (i === r.b ? half : 0);
          tp.push([xa, Ys(Math.min(tc[i], ymax))], [xb, Ys(Math.min(tc[i], ymax))]);
          bt.push([xa, Ys(Math.min(b0, ymax))], [xb, Ys(Math.min(b0, ymax))]);
        }
        const pts = p => p[0].toFixed(1) + " " + p[1].toFixed(1);
        const dpath = "M" + tp.map(pts).join("L") + "L" + bt.reverse().map(pts).join("L") + "Z";
        const col = ssTypeColour(S, g);
        const a = ssSvg("path", { d: dpath, fill: col, stroke: col, "stroke-width": 0.6, "stroke-linejoin": "round",
          "fill-opacity": 0.9 });
        a.appendChild(ssSvg("title", null, "spam: " + ssTypeLabel(g)));
        gT.appendChild(a);
        if (g === "other") gT.appendChild(ssSvg("path", { d: dpath, fill: "url(#ssHatchO)", stroke: "none" }));
      }
    });
    svg.appendChild(gT);
  }

  // era step lines with their weighted average
  for (const e of S.eras) {
    const a = S.idx[e.start], b = S.idx[e.end], y = Ys(e.w);
    svg.appendChild(ssSvg("line", { x1: X(a), x2: X(b) + (b === N - 1 ? 0 : step), y1: y, y2: y,
      stroke: "var(--text-2)", "stroke-width": 1.5 }));
    if ((b - a + 1) * step > 30) {
      svg.appendChild(ssSvg("text", { x: X(a) + 3, y: y > top.y + 14 ? y - 4 : y + 12, "text-anchor": "start",
        style: SS_STYLE.era }, f(e.w) + "%"));
    }
  }
  // spam line, broken at days without blocks
  let dp = "", pen = false;
  days.forEach((x, i) => {
    if (x.w === null) { pen = false; return; }
    dp += (pen ? "L" : "M") + X(i).toFixed(1) + " " + Ys(x.w).toFixed(1); pen = true;
  });
  svg.appendChild(ssSvg("path", { d: dp, fill: "none", stroke: "var(--beacon)", "stroke-width": 2,
    "stroke-linejoin": "round", "stroke-linecap": "round" }));

  // release markers through both panels
  S.markers.forEach((m, k) => {
    const x = X(S.idx[m.date]);
    svg.appendChild(ssSvg("line", { x1: x, x2: x, y1: mt - 2, y2: yb, stroke: "var(--text-2)", "stroke-width": 1.5, "stroke-dasharray": "4 3" }));
    let anchor = "middle", tx = x;
    if (x + 18 > W - 2) { anchor = "end"; tx = Math.min(x + 3, W - 2); }
    svg.appendChild(ssSvg("text", { x: tx, y: (mt - 20) + (k % 2) * 12 + 7, "text-anchor": anchor, class: "ch-axis",
      style: halo + ";fill:var(--text-2);font-weight:600" }, m.v));
  });

  // cursor
  const cur = ssSvg("g", { "pointer-events": "none" });
  const cl = ssSvg("line", { y1: mt - 2, y2: yb, stroke: "var(--text)", "stroke-width": 1 });
  const dot = ssSvg("circle", { r: 4.5, fill: "var(--beacon)", stroke: "var(--surface)", "stroke-width": 2 });
  cur.appendChild(cl); cur.appendChild(dot); svg.appendChild(cur);
  S.parts = { cl, dot, X, Ys, ml, pw, svg };

  box.replaceChildren(svg);
  ssPlace();
  if (!box.dataset.ssBound) {
    box.dataset.ssBound = "1";
    const setFromEvent = ev => {
      const T = SPAM_SERIES; if (!T || !T.parts) return;
      const r = T.parts.svg.getBoundingClientRect();
      const n = T.days.length;
      T.cursor = clamp(Math.round((ev.clientX - r.left - T.parts.ml) / T.parts.pw * (n - 1)), 0, n - 1);
      ssPlace();
    };
    box.addEventListener("pointermove", setFromEvent);
    box.addEventListener("pointerdown", setFromEvent);
    box.addEventListener("keydown", ev => {
      const T = SPAM_SERIES; if (!T || !T.parts) return;
      const k = ev.key, n = T.days.length;
      let i = T.cursor;
      if (k === "ArrowLeft") i -= 1; else if (k === "ArrowRight") i += 1;
      else if (k === "PageUp") i -= 7; else if (k === "PageDown") i += 7;
      else if (k === "Home") i = 0; else if (k === "End") i = n - 1; else return;
      ev.preventDefault();
      T.cursor = clamp(i, 0, n - 1);
      ssPlace();
    });
  }

  ssLegend(S);
  ssEraTable(S);
  // Thin-series note, computed from the data.
  //
  // The peaks SKIP the hatched days -- the run at the start of the series where the census
  // knew fewer than small_below nodes. "other (hatched grey) peaks at 100.0%" was literally
  // true and completely misleading: it was 100% of about 30 nodes on the first day the
  // census ran, before any of this chain's releases existed. The software table already
  // drops peak shares under 50 nodes for exactly this reason; this is the same rule in the
  // same place, applied to the same kind of claim.
  const pi = S.groups.indexOf("Plumb"), oi = S.groups.indexOf("other");
  let pm = 0, om = 0, skipped = 0;
  for (let i = 0; i < days.length; i++) {
    const x = days[i];
    if (!x.s) continue;
    if (S.firstS >= 0 && i >= S.firstS && i <= S.smallEnd) { skipped++; continue; }
    if (pi >= 0) pm = Math.max(pm, x.s[pi]);
    if (oi >= 0) om = Math.max(om, x.s[oi]);
  }
  const bits = [];
  if (S.groups.includes("Plumb")) bits.push("Plumb (violet) peaks at " + pm.toFixed(1) + "% of nodes");
  if (S.groups.includes("other")) bits.push((bits.length ? "other (hatched grey)" : "Other (hatched grey)") + " at " + om.toFixed(1) + "%");
  if (bits.length && skipped > 0) {
    bits[bits.length - 1] += " (ignoring the " + fmt(skipped) +
      " hatched small-sample day" + (skipped === 1 ? "" : "s") + ", where a share off a " +
      "handful of nodes says nothing)";
  }
  const thin = pm < 10 && om < 10 && bits.length;
  const tnote = !S.types.length ? "" :
    "Spam is split by kind where cesspool.lol names it; unknown (red) is spam it has no kind for, so a jump there, or a kind that was never seen before, is the first sign of a new spam method." +
    (S.newTypes.length ? " New in the last 7 days: " + S.newTypes.map(ssTypeLabel).join(", ") + "." : "") +
    " Days without a split show the plain line. " +
    (S.haveTv ? "Amounts by kind are in virtual bytes (block weight / 4), the block space used; the bytes on disk can be up to 4x higher for witness data. " : "");
  $("ssHint").textContent = tnote + (bits.length ?bits.join(" and ") + (thin
    ? ", so both are thin bands at the very top of the stack, drawn with their own colour outline. "
    : ". ") : "") + "Exact values are in the readout." +
    (S.firstS > 0 ? " No version data before " + days[S.firstS].date + "." : "") +
    (S.switchIdx > 0
      ? " The dashed line in the lower panel is " + days[S.switchIdx].date +
        ", where the version shares start counting every node answering rather than only the " +
        "seeder's rated-good set: pruned nodes enter the stack there, so a band can step at " +
        "that day. That is a change of measurement, not of adoption."
      : " The lower panel counts the nodes the seeder rates good, which excludes pruned " +
        "nodes" + (S.spamBasis && S.spamBasis.run > 0
          ? "; the seed has published the same split over every node answering for " +
            fmt(S.spamBasis.run) + " day" + (S.spamBasis.run === 1 ? "" : "s") + " so far, " +
            "and this panel switches to it once there is a week of it rather than splicing " +
            "a short tail onto the end"
          : "") + ".");
}

function ssPlace() {
  const S = SPAM_SERIES;
  if (!S || !S.parts) return;
  const i = S.cursor, x = S.parts.X(i), d = S.days[i];
  S.parts.cl.setAttribute("x1", x); S.parts.cl.setAttribute("x2", x);
  S.parts.dot.setAttribute("cx", x);
  if (d.w === null) S.parts.dot.setAttribute("visibility", "hidden");
  else { S.parts.dot.removeAttribute("visibility"); S.parts.dot.setAttribute("cy", S.parts.Ys(d.w)); }
  ssReadout(S, d, i);
}

function ssReadout(S, d, i) {
  const hd = el("div", { class: "hd" });
  hd.append(el("span", { class: "date" }, d.date + (i === 0 && S.firstPartial ? " (partial day)" : "")));
  const mk = S.markers.find(m => m.date === d.date);
  if (mk) hd.append(el("span", { class: "note" }, "first seen by the census: " + mk.v));
  if (d.s && i >= S.firstS && i <= S.smallEnd) hd.append(el("span", { class: "note" }, "small census sample (" + fmt(d.c) + " nodes)"));
  else if (d.c !== null) hd.append(el("span", { class: "note" }, fmt(d.c) +
    (d.sb === "recent" ? " nodes answering" : " rated-good nodes")));
  const sp = el("div", { class: "spam" });
  if (d.w === null) sp.append(el("span", null, "no graded blocks this day"));
  else {
    sp.append(el("span", null, el("b", null, ssP1(d.w) + "%"), " spam, weighted"),
      el("span", null, el("b", null, ssP1(d.m) + "%"), " per-block mean, " + fmt(d.n) + " blocks"));
  }
  const ul = el("ul");
  S.groups.forEach((g, gi) => {
    const v = d.s ? d.s[gi] : null;
    ul.append(el("li", null, ssSwatch(S, g), el("b", null, v === null ? "no data" : ssP1(v) + "%"),
      el("i", null, g)));
  });
  const parts = [hd, sp];
  if (S.types.length) {
    if (d.w !== null && !d.t) {
      parts.push(el("div", { class: "tt" }, "No spam-kind split for this day (not every block carried one)."));
    } else if (d.t) {
      const tl = el("ul", { class: "ty" });
      S.types.forEach((g, gi) => {
        tl.append(el("li", { class: g === "unknown" ? "unk" : "" }, ssTypeSwatch(S, g), el("b", null, ssP1(d.t[gi]) + "%"),
          el("i", null, ssTypeLabel(g) + (S.newTypes.includes(g) ? " (new)" : "") + (d.tv && d.tv[gi] > 0 ? " · " + ssVb(d.tv[gi]) : ""))));
      });
      parts.push(el("div", { class: "tt" }, "Spam share by kind, percent of the day's block weight" +
        (d.tv ? ", and block space used in virtual bytes (weight / 4)" : "")), tl,
        el("div", { class: "tt" }, "Node versions"));
    }
  }
  parts.push(ul);
  $("ssReadout").replaceChildren(...parts);
}

function ssEraTable(S) {
  const tb = $("ssEraBody");
  if (!tb) return;
  const rows = S.eras.map(e => {
    const nd = S.idx[e.end] - S.idx[e.start] + 1;
    const c0 = el("td", null, e.name.startsWith("before ") ? "Before " + e.name.slice(7) + " first seen"
      : e.name === "all days" ? "All days" : e.name + " era");
    const sm = el("small", null, e.start + " to " + e.end + " (" + nd + " day" + (nd === 1 ? "" : "s") + ")");
    c0.append(sm);
    if (S.firstS > 0 && S.idx[e.start] < S.firstS) sm.append("; no version data before " + S.days[S.firstS].date);
    if (nd < 7) c0.append(el("span", { class: "ss-flag" }, nd + " day" + (nd === 1 ? "" : "s") + ", too short to judge"));
    const bar = (v, cls) => el("div", { class: "ss-bar" + cls }, el("div", { style: "width:" + clamp(v, 0, 100) + "%" }));
    return el("tr", null, c0, el("td", { class: "n" }, ssP1(e.w)), el("td", { class: "n" }, ssP1(e.m)),
      el("td", { class: "n" }, fmt(e.n)), el("td", { class: "ss-bars" }, bar(e.w, ""), bar(e.m, " m")));
  });
  tb.replaceChildren(...rows);
  const sec = $("ssEras"); if (sec) sec.hidden = !rows.length;
}

// Headline. Numbers and text only as text nodes; the links are fixed cesspool URLs, the second
// built from a number. The 24 h figure is "24 h before the newest cached block", so it is only
// "last 24 h" while that block is recent: older than 6 h, say when the block data was last
// updated instead; with no usable 24 h figure, say the block data is unavailable.
function drawSpamHeadline(S) {
  const pc1 = v => (Math.round(v * 1000) / 10) + "%";
  const src = el("span", { class: "ss-src" }, "Block grades: ",
    el("a", { href: "https://cesspool.lol/", rel: "noopener" }, "cesspool.lol"));
  if (S.grader) src.append(" · grader " + S.grader);
  if (S.height !== null) {
    src.append(" · newest graded block ",
      el("a", { href: "https://cesspool.lol/block/" + Number(S.height) + "/", rel: "noopener" }, "#" + fmt(S.height)));
  }
  const bt = S.btime;
  let head;
  if (S.last24 === null || bt === null) {
    head = "Last 24 h: block data unavailable";
  } else if (Date.now() / 1000 - bt > 6 * 3600) {
    head = "Block data last updated " + new Date(bt * 1000).toISOString().slice(0, 16).replace("T", " ") +
      " UTC (24 h to then: " + pc1(S.last24) + " of block weight graded spam)";
  } else {
    head = "Last 24 h: " + pc1(S.last24) + " of block weight graded spam";
  }
  const lastDay = S.haveChart ? [...S.days].reverse().find(x => x.w !== null) : null;
  if (lastDay) head += " · whole day " + ssLabel(lastDay.date) + ": " + ssP1(lastDay.w) + "%";
  const nodes = [head, src];
  if (S.haveChart && S.types.length && S.last24t) {
    const line = el("span", { class: "ss-src" }, "Last 24 h by kind: ");
    S.types.forEach((g, gi) => {
      if (gi) line.append(" · ");
      const part = el("span", { class: g === "unknown" ? "ss-unk" : "" }, ssTypeLabel(g) + " " + ssP1(S.last24t[gi]) + "%" +
        (S.last24tv && S.last24tv[gi] > 0 ? " (" + ssVb(S.last24tv[gi]) + ")" : ""));
      line.append(part);
    });
    nodes.push(line);
  }
  $("ssNow").replaceChildren(...nodes);
}

// ---- history.json: nodes over time, network mix over time, archival vs pruned ----
// One shared line-chart drawer for all three, built to the same recipe drawPolicyChart uses
// (same ch-grid / ch-axis / pc-line / pc-dot classes, same tick rule, same dashed ch-mark
// annotation, same largest-remainder legend), so a reader cannot tell which function drew
// which chart. No library: the page ships one script and a strict CSP.
let HISTORY = null;          // validated history.json points, oldest first

// A round upper bound at or above v: 1, 2 or 5 times a power of ten. Keeps the four gridline
// labels readable instead of 1,457 / 1,092 / 728 / 364.
function chNiceMax(v) {
  if (!(v > 0)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (v <= m * p) return m * p;
  return 10 * p;
}

// pts: [{ts}] oldest first. series: [{label, color, at(p) -> number | null}]. A null breaks
// the line rather than drawing through a gap as if the value had been measured there.
// opts: {max, ticks, fmtVal, aria, marks: [{ts}], dash: bool}
function drawLineChart(host, legendHost, pts, series, opts) {
  if (!host || !Array.isArray(pts) || pts.length < 2) return;
  const old = host.querySelector("svg"); if (old) old.remove();
  const W = Math.max(280, Math.round(numOr(host.clientWidth, 0) || 600));
  const H = W < 430 ? 200 : W < 640 ? 225 : 250;
  const padL = opts.padL || 46, padR = W < 430 ? 16 : 24, padT = 12, padB = 34;
  const pw = Math.max(10, W - padL - padR), ph = Math.max(10, H - padT - padB);
  const t0 = pts[0].ts, t1 = pts[pts.length - 1].ts, spanT = (t1 - t0) || 1;
  const n1 = v => Math.round(v * 10) / 10;
  const X = ts => padL + (ts - t0) / spanT * pw;

  // The axis top: given, or the largest value any series reaches, rounded up.
  let top = numOr(opts.max, null);
  if (top === null) {
    let hi = 0;
    for (const p of pts) for (const s of series) {
      const v = s.at(p);
      if (v !== null && v > hi) hi = v;
    }
    top = chNiceMax(hi);
  }
  const Y = v => padT + (1 - clamp(v / top, 0, 1)) * ph;
  const ticks = opts.ticks || [0, 0.25, 0.5, 0.75, 1].map(f => top * f);
  const fmtVal = opts.fmtVal || (v => fmt(Math.round(v)));

  let grid = "";
  for (const v of ticks) {
    grid += '<line class="ch-grid" x1="' + padL + '" y1="' + n1(Y(v)) + '" x2="' + n1(padL + pw) +
      '" y2="' + n1(Y(v)) + '"/><text class="ch-axis" x="' + (padL - 7) + '" y="' + n1(Y(v) + 3.5) +
      '" text-anchor="end">' + esc(fmtVal(v)) + "</text>";
  }
  const spansYear = new Date(t0 * 1000).getUTCFullYear() !== new Date(t1 * 1000).getUTCFullYear();
  const tickLabel = d => spansYear ? dayLabelFull(d) : dayLabel(d);
  const nTicks = W < 420 ? 3 : W < 640 ? 4 : 6; const seen = new Set(); let xax = "";
  for (let k = 0; k < nTicks; k++) {
    const i = Math.round(k * (pts.length - 1) / (nTicks - 1));
    if (seen.has(i)) continue; seen.add(i);
    const p = pts[i], d = new Date(p.ts * 1000);
    const anchor = i === 0 ? "start" : i === pts.length - 1 ? "end" : "middle";
    xax += '<text class="ch-axis" x="' + n1(X(p.ts)) + '" y="' + (padT + ph + 15) +
      '" text-anchor="' + anchor + '">' + esc(tickLabel(d)) + "</text>";
  }
  let marks = "";
  for (const m of opts.marks || []) {
    if (!(m.ts > t0 && m.ts <= t1)) continue;
    marks += '<line class="ch-mark" x1="' + n1(X(m.ts)) + '" y1="' + padT + '" x2="' +
      n1(X(m.ts)) + '" y2="' + n1(padT + ph) + '"/>';
  }
  let lines = "";
  const legend = [];
  for (const s of series) {
    let dpath = "", pen = false, lastPt = null;
    for (const p of pts) {
      const v = s.at(p);
      if (v === null) { pen = false; continue; }
      dpath += (pen ? " L" : "M") + n1(X(p.ts)) + " " + n1(Y(v));
      pen = true;
      lastPt = { ts: p.ts, v };
    }
    if (dpath) {
      lines += '<path class="pc-line" d="' + dpath + '" style="stroke:' + s.color + '"/>' +
        '<circle class="pc-dot" cx="' + n1(X(lastPt.ts)) + '" cy="' + n1(Y(lastPt.v)) +
        '" r="3.5" style="fill:' + s.color + '"/>';
    }
    legend.push({ label: s.label, color: s.color, v: lastPt ? lastPt.v : null });
  }
  host.insertAdjacentHTML("afterbegin",
    '<svg viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="xMidYMid meet" role="img" ' +
    'aria-label="' + esc(opts.aria || "") + '">' + grid + xax + marks + lines + "</svg>");

  if (legendHost) {
    legendHost.replaceChildren(...legend.map(it => el("span", { class: "pc-leg" },
      el("span", { class: "pc-sw ln", style: "background:" + it.color }),
      el("span", null, it.label + " "),
      el("span", { class: "pv" }, it.v === null ? DASH : fmtVal(it.v)))));
  }
}

// ---- choosing ONE population for a whole chart ----
//
// Several series exist on two populations: the seeder's rated-good set, which the census
// has always published, and the wider recently-polled set, which it started publishing
// later. A chart must draw one of them from end to end. Splicing them produces a step that
// looks exactly like a change in the network and is not one.
//
// The rule, applied identically by every chart here: the newer basis is drawn only once it
// has at least a week of its own history behind it. Until then the chart stays entirely on
// the older basis and the caption says which set it counts and that it will switch. This
// exists because the first version of this page drew fifty days of rated-good data and a
// SINGLE final point on the polled basis, which rendered as a near-vertical cliff at the
// right-hand edge -- Tor apparently falling from 50% to 39% in one hour.
//
// 168 = 7 x 24 hourly samples.
const MIN_BASIS_SAMPLES = 168;

// How many points at the END of the series carry the newer basis. Counted as a trailing
// run, not a total, because that is what makes a one-point tail fail the test.
function newBasisRun(pts, hasNew) {
  let n = 0;
  for (let i = pts.length - 1; i >= 0 && hasNew(pts[i]); i--) n++;
  return n;
}

// Decide, for one series: { useNew, run, switchTs }. switchTs is the first point of the
// trailing run, and is null unless the newer basis actually qualified -- an unmarked switch
// and a marked one are the only two honest options, and this returns the mark for the
// second.
function chooseBasis(pts, hasNew, minRun) {
  const need = minRun === undefined ? MIN_BASIS_SAMPLES : minRun;
  const run = newBasisRun(pts, hasNew);
  const useNew = run >= need;
  return { useNew, run,
           switchTs: useNew && run < pts.length ? pts[pts.length - run].ts : null };
}

// Per point, which side to draw. Before the switch the chart stays on the older basis so
// the earlier history is not thrown away; from the switch onward it is on the newer one,
// and the dashed rule at switchTs tells the reader the step there is the measurement
// changing. Exactly one switch, never an alternation.
function basisPick(choice, p, newer, older) {
  const useNewHere = choice.useNew && (choice.switchTs === null || p.ts >= choice.switchTs);
  if (useNewHere && newer !== null && newer !== undefined) return newer;
  return (older === null || older === undefined)
    ? (newer === undefined ? null : newer) : older;
}

// The caption sentence that goes with that decision, so every chart words it the same way.
// `older` and `newer` name the two populations in the chart's own terms.
// `older` and `newer` are short noun phrases that have to read inside "switches from X to
// Y", so neither may trail a relative clause. The reason the two populations differ is
// spelled out once, in the sentence that only appears while the chart is still on the
// older one.
// `marked` is false for a chart that states the switch here but draws no line for it.
function basisNote(choice, older, newer, unit, marked = true) {
  const u = unit || "sample";
  if (choice.useNew) {
    return choice.switchTs === null ? "" :
      (marked ? " The dashed line is " + utcLabel(choice.switchTs) + ", where this switches from "
              : " At " + utcLabel(choice.switchTs) + " this switches from ") +
      older + " to " + newer + ": pruned nodes enter the count there, so a value can step " +
      "at that point. That is a change of measurement, not of the network.";
  }
  return " Counted over " + older + ", which excludes pruned nodes. " + (choice.run > 0
    ? "The seed has published the same split over " + newer + " for " + fmt(choice.run) +
      " " + u + (choice.run === 1 ? "" : "s") + " so far; this chart switches to it once " +
      "there is a week of it, rather than splicing a short tail of it onto the end of what " +
      "is drawn here."
    : "This sample publishes no split over " + newer + "; the chart will switch to that " +
      "once the seed has published a week of it.");
}

function drawHistoryCharts() {
  if (!HISTORY || HISTORY.length < 2) return;
  const pts = HISTORY;
  const last = pts[pts.length - 1];

  // A crawler changeover is marked on every count chart: the samples either side of it were
  // taken by different instruments against different address tables, so the step across it
  // is not growth. Flagged by seed-publish, which is the only place that sees the whole
  // series; the page never hardcodes a date.
  const crawlerMarks = pts.filter(p => p.crawler_change).map(p => ({ ts: p.ts }));
  const crawlerNote = crawlerMarks.length
    ? " The dashed line at " + utcLabel(crawlerMarks[crawlerMarks.length - 1].ts) +
      " is a crawler changeover: the number of addresses this seed knows about jumped " +
      "several-fold in one sample, so the counts either side of it were measured against " +
      "different address tables. The rise across it is the new crawler finding the network, " +
      "not the network growing."
    : "";

  // ---- 1. nodes over time ----
  const sec1 = $("nodesChartSection");
  if (sec1) {
    sec1.hidden = false;
    // Both counts are published on every point, so the chart picks one and draws only that
    // one. b2b_polled_recently is the wider, preferred population; b2b_reachable is the
    // rated-good count the census has always carried.
    const ch = chooseBasis(pts, p => p.polled !== null && p.polled > 0);
    const at = p => basisPick(ch, p, p.polled, p.reachable);
    const label = ch.useNew ? "BLAKE2b nodes answering" : "BLAKE2b nodes rated good";
    const lastV = at(last);
    drawLineChart($("ncHost"), $("ncLegend"), pts,
      [{ label, color: "var(--beacon)", at: p => { const v = at(p); return v === null || v <= 0 ? null : v; } }],
      { aria: "Line chart: " + label.toLowerCase() + " at each hourly sample, " +
              utcLabel(pts[0].ts) + " to " + utcLabel(last.ts) + ".",
        marks: crawlerMarks.concat(ch.switchTs === null ? [] : [{ ts: ch.switchTs }]) });
    $("ncCap").textContent = fmt(pts.length) + " hourly samples, " + utcLabel(pts[0].ts) +
      " to " + utcLabel(last.ts) + ". Latest: " +
      (lastV === null ? DASH : fmt(lastV)) + " " + label.toLowerCase().replace("blake2b ", "") +
      "." +
      basisNote(ch, "the seeder's rated-good set",
                "every node answering") +
      crawlerNote + " A lower bound measured by one crawler.";
  }

  // ---- 2. network mix over time ----
  // Shares, not counts, because the question is composition; the count is the chart above.
  const wrap = $("netMixWrap");
  if (wrap) {
    // Pick the basis over the points that have EITHER split, then keep only the points that
    // carry the chosen one. Choosing first and filtering second is what stops a short tail
    // of the newer split from being spliced onto the end of the older line.
    const anyNet = pts.filter(p => p.netGood !== null || p.netRecent !== null);
    const ch = chooseBasis(anyNet, p => p.netRecent !== null);
    const netAt = p => basisPick(ch, p, p.netRecent, p.netGood);
    const mixPts = anyNet.filter(p => netAt(p) !== null);
    if (mixPts.length < 2) {
      wrap.hidden = true;
    } else {
      wrap.hidden = false;
      const shareOf = k => p => {
        const n = netAt(p);
        if (!n) return null;
        const t = n.tor + n.i2p + n.ipv4 + n.ipv6;
        return t > 0 ? clamp(numOr(n[k], 0) / t * 100, 0, 100) : null;
      };
      const NET = [["Tor", "tor", "var(--beacon)"], ["I2P", "i2p", "var(--signal)"],
                   ["IPv4", "ipv4", "var(--ok)"], ["IPv6", "ipv6", "var(--crit)"]];
      drawLineChart($("nmHost"), $("nmLegend"), mixPts,
        NET.map(([label, k, color]) => ({ label, color, at: shareOf(k) })),
        { max: 100, fmtVal: v => Math.round(v) + "%",
          aria: "Multi-line chart: the share of BLAKE2b nodes reached on Tor, I2P, IPv4 and " +
                "IPv6 over time, the four summing to 100.",
          marks: ch.switchTs === null ? [] : [{ ts: ch.switchTs }] });
      const mLast = mixPts[mixPts.length - 1], n = netAt(mLast);
      $("nmCap").textContent = fmt(mixPts.length) + " samples, " + utcLabel(mixPts[0].ts) +
        " to " + utcLabel(mLast.ts) + ". Each node counted once per address, as a share of " +
        "the " + fmt(n.tor + n.i2p + n.ipv4 + n.ipv6) + " " +
        (ch.useNew ? "nodes answering" : "nodes the seeder rated good") +
        " at the latest sample. The four shares sum to 100%." +
        basisNote(ch, "the seeder's rated-good set",
                  "every node answering");
    }
  }

  // ---- 3. archival vs pruned over time ----
  // Two lines rather than a stack: the total is the nodes chart above, and two lines let the
  // reader see each population's own trend instead of reading one off the thickness of a band.
  const stPts = pts.filter(p => p.storage !== null);
  const sec3 = $("storageChartSection");
  if (sec3) {
    if (stPts.length < 2) {
      sec3.hidden = true;
    } else {
      sec3.hidden = false;
      drawLineChart($("scHost"), $("scLegend"), stPts, [
        { label: "Archival", color: "var(--signal)", at: p => numOr(p.storage.archival, 0) },
        { label: "Pruned", color: "var(--beacon)", at: p => numOr(p.storage.pruned, 0) }
      ], { aria: "Two-line chart: archival and pruned BLAKE2b nodes answering the crawler, " +
                 "over time." });
      const sLast = stPts[stPts.length - 1];
      const other = numOr(sLast.storage.other, 0);
      $("scCap").textContent = fmt(stPts.length) + " samples, " + utcLabel(stPts[0].ts) +
        " to " + utcLabel(sLast.ts) + ". Latest: " + fmt(numOr(sLast.storage.archival, 0)) +
        " archival, " + fmt(numOr(sLast.storage.pruned, 0)) + " pruned" +
        (other > 0 ? ", " + fmt(other) + " advertising neither (not drawn)" : "") +
        ". Always counted over the nodes answering — the seeder never rates a pruned node " +
        "good, so there has never been a narrower basis for this split and there is no step " +
        "in these two lines.";
    }
  }
}

// ---- switched-nodes.json: addresses that moved between the SHA256 chain and BLAKE2b ----
let SWITCHED = null;         // validated switched-nodes.json, or null

// Any missing or malformed part hides the whole panel: the count is only honest next to the
// other direction and the limits, so it is never shown without them.
function renderSwitched(raw) {
  const count = v => { const n = numOr(v, null); return n !== null && n >= 0 ? n : null; };
  const plus = (a, b) => a === null || b === null ? null : a + b;
  const side = s => {
    const net = obj(obj(s) && s.networks);
    return net && { n: count(s.count), alive: count(s.answering_1d),
      durable: plus(count(net.tor), count(net.i2p)), ip: plus(count(net.ipv4), count(net.ipv6)) };
  };
  const d = obj(raw) || {}, un = obj(d.unconfirmed) || {}, first = obj(d.first_seen_on) || {};
  const dayTs = v => /^\d{4}-\d\d-\d\d$/.test(v) ? Date.parse(v + "T00:00:00Z") / 1000 : NaN;
  const pts = (Array.isArray(d.series) ? d.series : []).filter(obj)
    .map(p => ({ ts: dayTs(p.day), to: count(p.to_blake2b), back: count(p.to_sha256) }))
    .filter(p => p.ts > 0 && p.to !== null && p.back !== null)
    .sort((a, b) => a.ts - b.ts);
  const s = { to: side(d.to_blake2b), back: side(d.to_sha256), pts, asOf: count(d.as_of),
    need: count(d.confirm_checks), unTo: count(un.to_blake2b), unBack: count(un.to_sha256),
    flap: count(d.back_and_forth), from: count(first.sha256) };
  const whole = s.to && s.back && pts.length >= 2 && s.asOf > 0 && s.need > 0 &&
    [s.to.n, s.to.alive, s.back.n, s.back.alive, s.to.durable, s.to.ip, s.back.durable, s.back.ip,
      s.unTo, s.unBack, s.flap, s.from]
      .every(v => v !== null);
  SWITCHED = whole ? s : null;
  $("switchedSection").hidden = !whole;
  if (!whole) return;

  $("swConfirm").textContent = fmt(s.need);
  $("swTo").textContent = fmt(s.to.n);
  $("swToNote").textContent = fmt(s.to.alive) + " answered in the last 24 hours";
  $("swBack").textContent = fmt(s.back.n);
  $("swBackNote").textContent = fmt(s.back.alive) + " answered in the last 24 hours";
  // Not the net: the confirmation rule removes more switches to SHA256 than to BLAKE2b, so the
  // difference moves with the rule. The unconfirmed counts show the reader both sides of that.
  $("swPending").textContent = fmt(s.unTo + s.unBack);
  $("swPendingNote").textContent = fmt(s.unTo) + " to BLAKE2b \u00b7 " + fmt(s.unBack) + " to SHA256";
  const since = dayLabelFull(new Date(pts[0].ts * 1000));
  $("swLimits").textContent = "These are reachable addresses, not people, and the daily " +
    "records start on " + since + ", so anyone who switched before that is missing. A node " +
    "that changed address when it switched looks like a new node, so it is missed too. Two things " +
    "can push the count up: a home IP address handed to someone else can look like a switch, and " +
    "a node with several addresses counts once for each.";
  drawSwitchedChart();
  $("swCap").textContent = "Updated once a day, last " + utcLabel(s.asOf) +
    ". Running total since " + since + ", each switch on the day the " +
    "crawler first saw it, which can be later than it happened; the last few days can still " +
    "rise. Tor and I2P addresses normally stay with " +
    "their owner, so they are the stronger evidence: " + fmt(s.to.durable) + " to BLAKE2b, " +
    fmt(s.back.durable) + " to SHA256. IPv4 and IPv6: " + fmt(s.to.ip) + " and " +
    fmt(s.back.ip) + ". Not counted: changes with fewer than " + fmt(s.need) +
    " answers in a row so far, and " + fmt(s.flap) + " addresses that went back and forth. For scale, " + fmt(s.from) +
    " addresses were first seen on SHA256.";
}

function drawSwitchedChart() {
  const pts = SWITCHED.pts;
  // Whole-number gridlines: a count this small cannot have a tick at 6.25.
  const hi = Math.max(...pts.map(p => Math.max(p.to, p.back)), 1);
  const step = Math.ceil(chNiceMax(hi / 5));
  const ticks = [0];
  while (ticks[ticks.length - 1] < hi) ticks.push(ticks.length * step);
  drawLineChart($("swHost"), $("swLegend"), pts, [
    { label: "SHA256 to BLAKE2b", color: "var(--beacon)", at: p => p.to },
    { label: "BLAKE2b to SHA256", color: "var(--signal)", at: p => p.back }
  ], { max: ticks[ticks.length - 1], ticks,
       aria: "Two-line chart: running total of addresses that switched from SHA256 to BLAKE2b " +
             "and from BLAKE2b to SHA256, by day." });
}

// ---- rejected-blocks.json: blocks that nodes enforcing the rules turned away ----
let REJECTED = null;         // validated rejected-blocks.json, or null
const RB_OTHERS = ["var(--text-3)", "var(--vp-1)", "var(--warn)", "var(--signal)"];

const RB_STALE = 6 * 3600;   // the file is checked hourly; older than this gets a warning

// Bad rows are dropped. With no usable block, reason or "checked at", the panel stays hidden: the
// list never shrinks, so an empty one is far more likely a fault than a real zero.
function renderRejected(raw) {
  const whole = v => { const n = numOr(v, null); return Number.isInteger(n) && n >= 0 ? n : null; };
  // Unix seconds only: this also refuses milliseconds and anything Date cannot represent.
  const time = v => { const n = whole(v); return n !== null && n > 1.2e9 && n < 4.1e9 ? n : null; };
  const text = v => typeof v === "string" ? v.trim() : "";
  const d = obj(raw) || {}, reasons = obj(d.reasons) || {};
  const s = { checked: time(d.checked_ts), height: whole(d.checked_height),
              since: whole(d.since_height), reasons: new Map(), blocks: [], marks: [] };
  for (const [id, r] of Object.entries(reasons)) {
    const label = text(obj(r) && r.label);
    if (label) s.reasons.set(id, { label, text: text(r.text) || label });
  }
  const seen = new Set();
  for (const b of Array.isArray(d.blocks) ? d.blocks : []) {
    if (!obj(b) || typeof b.hash !== "string" || !/^[0-9a-f]{64}$/i.test(b.hash)) continue;
    // sats stays null when the file has no usable reward yet: the block counts, its reward is
    // shown as not known, and the totals say so.
    // early_txids: the early spends found in the block, at least one, maybe not all. Bad entries
    // are dropped; none left (or an old file without the field) shows nothing extra.
    const early = Array.isArray(b.early_txids) ? [...new Set(b.early_txids
      .filter(t => typeof t === "string" && /^[0-9a-f]{64}$/i.test(t)).map(t => t.toLowerCase()))]
      .slice(0, 100) : [];
    const row = { height: whole(b.height), hash: b.hash.toLowerCase(), ts: time(b.ts),
                  sats: whole(b.reward_sats), reason: s.reasons.has(b.reason) ? b.reason : null,
                  early: early.length ? early : null, complete: b.early_txids_complete === true };
    if (row.height === null || row.ts === null || seen.has(row.hash)) continue;
    seen.add(row.hash);
    s.blocks.push(row);
  }
  s.blocks.sort((a, b) => b.ts - a.ts);      // newest first
  // Oldest first. Only a block whose every first input was checked (early_txids_complete) may
  // say "same txs as X" (all in one earlier block) or "N new"; all new says nothing extra. One
  // not fully checked only names the first earlier block it shares a txid with, or a minimum.
  const before = [], union = new Set();
  for (const r of [...s.blocks].reverse()) {
    if (!r.early) continue;
    const same = before.find(p => r.early.every(t => p.set.has(t)));
    const fresh = r.early.filter(t => !union.has(t)).length;
    const shared = before.find(p => r.early.some(t => p.set.has(t)));
    r.seen = !r.complete ? (shared ? "repeats txs from " + fmt(shared.height) + ", not fully checked"
                                   : "at least " + fmt(r.early.length) + ", not fully checked")
      : same ? "same txs as " + fmt(same.height)
      : fresh === r.early.length ? "" : fresh ? fmt(fresh) + " new" : "all seen before";
    before.push({ height: r.height, set: new Set(r.early) });
    r.early.forEach(t => union.add(t));
  }
  for (const m of Array.isArray(d.marks) ? d.marks : []) {
    const ts = time(obj(m) && m.ts), label = text(obj(m) && m.label);
    if (ts !== null && label) s.marks.push({ ts, label });
  }
  s.marks.sort((a, b) => a.ts - b.ts);
  const ok = s.blocks.length && s.reasons.size && s.checked !== null && s.height !== null && s.since !== null;
  REJECTED = ok ? s : null;
  $("rejectedSection").hidden = !ok;
  if (ok) paintRejected();
}

// null is a reason the file does not describe: still counted, under a neutral name.
const rbReason = id => REJECTED.reasons.get(id) || { label: "another rule", text: "broke another rule" };

// The rule in force comes from data.json, which can land after this file, so render() calls
// this again. Until then, or for a rule the file does not know, the newest maturity reason.
function rbCurrent() {
  const id = obj(DATA && DATA.policy) && DATA.policy.id;
  if (REJECTED.reasons.has(id)) return id;
  const b = REJECTED.blocks.find(x => /^maturity/.test(x.reason)) || REJECTED.blocks[0];
  return b.reason;
}

// [{id, label, n, color}]: the current rule first, then the rest by count.
function rbGroups() {
  const cur = rbCurrent(), n = new Map([[cur, 0]]);
  for (const b of REJECTED.blocks) n.set(b.reason, (n.get(b.reason) || 0) + 1);
  const rest = [...n.keys()].filter(id => id !== cur).sort((a, b) => n.get(b) - n.get(a));
  return [cur, ...rest].map((id, i) => ({ id, label: rbReason(id).label, n: n.get(id),
    color: i === 0 ? "var(--crit)" : RB_OTHERS[(i - 1) % RB_OTHERS.length] }));
}

// "3 for 45-day maturity", "1 whose reason is not known yet"
const rbCount = g => fmt(g.n) + (g.id === "unknown" ? " whose reason is not known yet" : " for " + g.label);

// Short txids of a block's early spends, each linked to the explorer the block links to.
function rbTxs(b) {
  if (!b.early) return null;
  const kids = ["early spends:"];
  for (const t of b.early) kids.push(" ", el("a", { href: "https://mempool.kilombino.com/tx/" + t,
    rel: "noopener noreferrer", title: t, "aria-label": "transaction " + t, class: "num",
    style: "color:var(--signal)" }, t.slice(0, 8)));
  if (b.seen) kids.push(" \u00b7 ", el("span", { style: "color:var(--text-2)" }, b.seen));
  return el("div", { style: "margin-top:3px;font-size:12px;color:var(--text-3);" +
    "overflow-wrap:anywhere" }, ...kids);
}

function paintRejected() {
  const { blocks, checked, height, since } = REJECTED;
  const cur = rbCurrent(), rule = rbReason(cur).label;
  const mine = blocks.filter(b => b.reason === cur), rest = blocks.filter(b => b.reason !== cur);
  $("rbCur").textContent = fmt(mine.length);
  $("rbCurK").textContent = (mine.length === 1 ? "block" : "blocks") +
    (cur === "unknown" ? " rejected, reason not known yet" :
     " rejected for breaking " + (cur === null ? rule : "the " + rule + " rule"));
  $("rbCurNote").textContent = mine.length ? "last one " + utcLabel(mine[0].ts) : "none seen";
  const xbt = list => (list.reduce((t, b) => t + b.sats, 0) / 1e8).toFixed(2);
  // Rewards that are not known are named, never added in as zero.
  const without = list => { const n = list.filter(b => b.sats === null).length;
    return n ? "; the reward of " + fmt(n) + " is not known yet" : ""; };
  const xbtOrDash = list => list.length && list.every(b => b.sats === null) ? DASH : xbt(list);
  $("rbXbt").textContent = xbtOrDash(mine);
  if ($("rbXbtNote")) $("rbXbtNote").textContent = "block reward plus fees" + without(mine);
  $("rbXbtAll").textContent = xbtOrDash(blocks);
  $("rbXbtAllNote").textContent = "running total across all " + fmt(blocks.length) +
    " rejected blocks" + without(blocks);
  $("rbAll").textContent = fmt(blocks.length);
  $("rbAllK").textContent = (blocks.length === 1 ? "block" : "blocks") +
    " rejected for any reason since block " + fmt(since);
  $("rbAllNote").textContent = rbGroups().filter(g => g.n).sort((a, b) => b.n - a.n)
    .map(rbCount).join(" \u00b7 ");

  const row = b => { const d = new Date(b.ts * 1000); return el("tr", null,
    el("td", { class: "num" }, el("a", { href: "https://mempool.kilombino.com/block/" + b.hash,
      rel: "noopener noreferrer", style: "color:var(--signal)" }, fmt(b.height))),
    el("td", { class: "num", style: "white-space:nowrap" }, dayLabel(d) + " " + timeLabel(d)),
    el("td", { style: "min-width:24ch" }, rbReason(b.reason).text, rbTxs(b)),
    el("td", { class: "n" }, b.sats === null ? "not known yet" : (b.sats / 1e8).toFixed(4))); };
  $("rbCurWrap").hidden = !mine.length;
  $("rbCurRows").replaceChildren(...mine.map(row));
  $("rbOldWrap").hidden = !rest.length;
  $("rbOldSummary").textContent = fmt(rest.length) +
    (rest.length === 1 ? " block" : " blocks") + (rest.some(b => b.reason === "unknown")
      ? " rejected for other reasons, or not known yet" : " rejected for other reasons");
  $("rbOldRows").replaceChildren(...rest.map(row));

  // The oldest enforcing release comes from policies.json; without it, no version is named.
  const min = /^\d+\.\d+(\.\d+)?$/.test(POLICY_MIN[cur] || "") ? POLICY_MIN[cur] : "";
  $("rbCap").textContent = "At least this many: a node only records the rejected blocks that " +
    "reach it, so the real number can be higher. Checked every hour, last at " + utcLabel(checked) +
    ", block " + fmt(height) + "." + (cur === null || cur === "unknown" ? "" :
    (min ? " Releases older than " + min : " Older releases") + " do not enforce the " + rule +
    " rule, so miners still on one should upgrade.");
  if ($("rbStale")) {
    $("rbStale").hidden = !(Date.now() / 1000 - checked > RB_STALE);
    $("rbStaleText").textContent = "This panel may be out of date. It is checked every hour, but " +
      "the last check that worked was at " + utcLabel(checked) + ".";
  }
  drawRejectedChart();
}

// Stacked bars, one per UTC day, to drawLineChart's recipe. The marks are numbered on the chart
// and named under it: the first sits on the left edge, where a name would not fit.
function drawRejectedChart() {
  const host = $("rbHost"), { blocks, marks, checked } = REJECTED;
  const old = host.querySelector("svg"); if (old) old.remove();
  const W = Math.max(280, Math.round(numOr(host.clientWidth, 0) || 600));
  const H = W < 430 ? 200 : W < 640 ? 225 : 250;
  const padL = 36, padR = W < 430 ? 16 : 24, padT = 24, padB = 34;
  const pw = Math.max(10, W - padL - padR), ph = Math.max(10, H - padT - padB);
  const n1 = v => Math.round(v * 10) / 10;
  const dayOf = ts => Math.floor(ts / 86400), dateOf = day => new Date(day * 864e5);
  const times = [...blocks, ...marks].map(x => x.ts);
  const d0 = dayOf(Math.min(...times)), n = dayOf(Math.max(checked, ...times)) - d0 + 1;
  const X = ts => padL + (ts / 86400 - d0) / n * pw;
  const groups = rbGroups(), perDay = new Map();
  for (const b of blocks) {
    const k = dayOf(b.ts);
    if (!perDay.has(k)) perDay.set(k, new Map());
    perDay.get(k).set(b.reason, (perDay.get(k).get(b.reason) || 0) + 1);
  }
  // Whole-number gridlines, as in drawSwitchedChart.
  const hi = Math.max(...[...perDay.values()].map(m => [...m.values()].reduce((a, b) => a + b, 0)));
  const step = Math.ceil(chNiceMax(hi / 5));
  const ticks = [0];
  while (ticks[ticks.length - 1] < hi) ticks.push(ticks.length * step);
  const Y = v => padT + (1 - v / ticks[ticks.length - 1]) * ph;

  let grid = "";
  for (const v of ticks) {
    grid += '<line class="ch-grid" x1="' + padL + '" y1="' + n1(Y(v)) + '" x2="' + n1(padL + pw) +
      '" y2="' + n1(Y(v)) + '"/><text class="ch-axis" x="' + (padL - 7) + '" y="' + n1(Y(v) + 3.5) +
      '" text-anchor="end">' + fmt(v) + "</text>";
  }
  const spansYear = dateOf(d0).getUTCFullYear() !== dateOf(d0 + n - 1).getUTCFullYear();
  const tickLabel = d => spansYear ? dayLabelFull(d) : dayLabel(d);
  const nTicks = W < 420 ? 3 : W < 640 ? 4 : 6; const seen = new Set(); let xax = "";
  for (let k = 0; k < nTicks; k++) {
    const i = Math.round(k * (n - 1) / (nTicks - 1));
    if (seen.has(i)) continue; seen.add(i);
    const anchor = i === 0 ? "start" : i === n - 1 ? "end" : "middle";
    const x = i === 0 ? padL : i === n - 1 ? padL + pw : padL + (i + 0.5) / n * pw;
    xax += '<text class="ch-axis" x="' + n1(x) + '" y="' + (padT + ph + 15) +
      '" text-anchor="' + anchor + '">' + esc(tickLabel(dateOf(d0 + i))) + "</text>";
  }
  // A number that would touch the one before it is moved right; its line stays on its time.
  let rules = "", lastX = -Infinity;
  marks.forEach((m, i) => {
    const x = n1(X(m.ts)), tx = Math.max(x, lastX + 14);
    lastX = tx;
    rules += '<line class="ch-mark" x1="' + x + '" y1="' + (padT - 6) + '" x2="' + x + '" y2="' +
      n1(padT + ph) + '"/><text class="ch-axis" x="' + n1(tx) + '" y="' + (padT - 10) +
      '" text-anchor="middle" style="fill:var(--text);font-weight:600">' + (i + 1) + "</text>";
  });
  const slot = pw / n, bw = clamp(slot * 0.8, 1.5, 24);
  let bars = "";
  for (const [day, counts] of perDay) {
    let base = 0;
    for (const g of groups) {
      const c = counts.get(g.id);
      if (!c) continue;
      const y = Y(base + c);
      bars += '<rect x="' + n1(padL + (day - d0 + 0.5) * slot - bw / 2) + '" y="' + n1(y) +
        '" width="' + n1(bw) + '" height="' + n1(Y(base) - y) + '" style="fill:' + g.color +
        '"><title>' + esc(dayLabelFull(dateOf(day)) + ": " + fmt(c) + (c === 1 ? " block, " : " blocks, ") +
        g.label) + "</title></rect>";
      base += c;
    }
  }
  const markText = m => m.label + ", " + dayLabel(new Date(m.ts * 1000));
  const aria = "Stacked bar chart: rejected blocks per UTC day, " + dayLabelFull(dateOf(d0)) + " to " +
    dayLabelFull(dateOf(d0 + n - 1)) + ". " + groups.map(rbCount).join(", ") +
    "." + (marks.length ? " Marked: " + marks.map(markText).join("; ") + "." : "");
  host.insertAdjacentHTML("afterbegin",
    '<svg viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="xMidYMid meet" role="img" ' +
    'aria-label="' + esc(aria) + '">' + grid + xax + rules + bars + "</svg>");
  $("rbLegend").replaceChildren(...groups.map(g => el("span", { class: "pc-leg" },
    el("span", { class: "pc-sw", style: "background:" + g.color }),
    el("span", null, g.label + " "),
    el("span", { class: "pv" }, fmt(g.n)))));
  $("rbMarks").replaceChildren(...marks.map((m, i) => el("span", { class: "pc-leg" },
    el("span", { class: "pv" }, String(i + 1)),
    el("span", null, markText(m)))));
}

// ---- Upgrade speed: how long each release took to reach a quarter, half, three quarters ----
// Reads releases.json, which carries days_to_25 / _50 / _75 and the basis they were measured
// over. Nothing is recomputed here; the page only decides which rows to show and how to word
// the pace.
// A plain official release user agent and nothing else: the leading segment, anchored at
// both ends, so no wrapper and no release candidate matches.
const UPG_PLAIN = /^\/Satoshi:\d+\.\d+(?:\.\d+)?\/Knots:\d{8}\/$/;

function renderUpgrade() {
  const sec = $("upgradeSection");
  if (!sec) return;
  if (!Array.isArray(RELEASE_ROWS)) { sec.hidden = true; return; }
  // Plain final releases only, and nothing else.
  //
  // UPG_PLAIN is anchored at BOTH ends, so a wrapper build is excluded: a Plumb or PATUM
  // user agent verifies as the release it wraps, and without the closing anchor the table
  // filled with /Satoshi:29.5.1/Knots:20260508/Plumb:18/ and five more variants of one
  // release, every one of them a row of em-dashes reading "never reached a quarter".
  // Wrapper adoption is a different question and the software table already answers it.
  //
  // The closing anchor also excludes release candidates (a date followed by rcN cannot end
  // the segment); the explicit rc test stays as belt and braces. And an unverified build is
  // not a release at all, so it has no upgrade curve to report.
  const rows = RELEASE_ROWS.filter(r => obj(r) && typeof r.ua === "string" &&
    r.knots_release !== false && UPG_PLAIN.test(r.ua) &&
    isVerifiedKnots(r.ua, numOr(r.first_ts, null)) &&
    !/rc\d/i.test(r.ua) &&
    (numOr(r.days_to_25, null) !== null || numOr(r.nodes_now, 0) > 0));
  // A releases.json published before days_to_* existed would give a table of nothing but
  // em-dashes. Hide the whole section instead: an empty panel reads as a broken one.
  if (!rows.length || !rows.some(r => numOr(r.days_to_25, null) !== null ||
                                      numOr(r.days_to_50, null) !== null ||
                                      numOr(r.days_to_75, null) !== null)) {
    sec.hidden = true; return;
  }
  sec.hidden = false;
  // Newest release first. Sorted by first sighting, which is the only ordering the file can
  // support honestly: the version string alone does not order 29.5 against 29.4.3 without
  // re-parsing it, and first_ts is what the days are measured from.
  rows.sort((a, b) => numOr(b.first_ts, 0) - numOr(a.first_ts, 0));
  const dayCell = v => { const n = numOr(v, null);
    return n === null ? DASH : (n < 1 ? "<1 day" : fmt(n) + (n === 1 ? " day" : " days")); };
  const dayOf = ts => { const t = numOr(ts, null);
    return t === null || t <= 0 ? DASH : dayLabel(new Date(t * 1000)); };
  // The pace sentence is derived, never asserted: it names the slowest threshold reached.
  //
  // A release that already held three quarters at its own first measurable sample was not
  // adopted during the census, it was what the census found running. Saying it "reached
  // three quarters" would credit this crawler with watching an upgrade it never saw.
  const pace = r => {
    const d75 = numOr(r.days_to_75, null), d50 = numOr(r.days_to_50, null),
          d25 = numOr(r.days_to_25, null);
    if (d25 === 0 && d75 === 0) return "already the incumbent when the census began";
    if (d75 !== null) return "reached three quarters of the network";
    if (d50 !== null) return "reached half, never three quarters";
    if (d25 !== null) return "reached a quarter, never half";
    return "never reached a quarter";
  };
  $("upgRows").replaceChildren(...rows.map(r => el("tr", null,
    el("td", { class: "ua" }, r.ua),
    el("td", { class: "n" }, dayOf(r.first_ts)),
    el("td", { class: "n" }, dayCell(r.days_to_25)),
    el("td", { class: "n" }, dayCell(r.days_to_50)),
    el("td", { class: "n" }, dayCell(r.days_to_75)),
    el("td", { class: "n" }, numOr(r.nodes_now_pct, null) === null
      ? DASH
      : pctStr(clamp(numOr(r.nodes_now_pct, 0), 0, 100))),
    el("td", { class: "pace" }, pace(r)))));
  const bases = new Set(rows.map(r => typeof r.days_to_basis === "string" ? r.days_to_basis : null)
    .filter(Boolean));
  const mixed = bases.has("mixed") || bases.size > 1;
  $("upgNote").textContent = "Days from the first time this crawler saw a release to the " +
    "first hourly sample at which it held that share. An em-dash means it never did, which " +
    "is the usual answer for 75%. " +
    (bases.size === 0
      ? "This file publishes no basis for the figures."
      : mixed
        ? "Shares were measured over the seeder's rated-good set for the earlier part of the " +
          "series and over every node answering after the seed began publishing the " +
          "archival/pruned split, so a release whose curve spans that change is measured " +
          "against both."
        : bases.has("storage")
          ? "Shares are over the nodes answering, archival and pruned together — the same " +
            "population as the headline count."
          : "Shares are over the seeder's rated-good set, which excludes pruned nodes: this " +
            "series predates the wider split.") +
    " Samples where the crawler knew fewer than 50 nodes are not eligible, so an early " +
    "release cannot be credited with holding 75% of a six-node network.";
}

let redrawPending = false;
window.addEventListener("resize", () => {
  if (redrawPending) return;
  if (!POLICY_SERIES && !SPAM_SERIES && !HISTORY && !SWITCHED && !REJECTED) return;
  redrawPending = true;
  requestAnimationFrame(() => {
    redrawPending = false;
    if (POLICY_SERIES) drawPolicyChart();
    if (SPAM_SERIES) drawSpamChart();
    if (HISTORY) drawHistoryCharts();
    if (SWITCHED) drawSwitchedChart();
    if (REJECTED) drawRejectedChart();
  });
});

// Cache-bust so a refresh shows the newest push rather than a cached copy.
fetch("data.json?t=" + Date.now())
  .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
  // A file that is valid JSON but not a census sample -- [] or {}, a half-written file,
  // or something else served from this path -- used to render an entirely blank page
  // with no banner, which reads as "the network is empty" rather than "this is broken".
  // The timestamp is the test because every figure on the page is only meaningful as of
  // one: no usable ts means nothing below can be trusted either.
  .then(d => {
    if (!obj(d) || numOr(d.ts, null) === null) {
      showError("The census file loaded but is not a census sample: it has no usable " +
        "timestamp, so none of the figures below would mean anything. The publisher on " +
        "the seed host may have written a partial file.");
      return;
    }
    render(d);
  })
  .catch(e => showError("The census file could not be fetched (" + e.message +
    "). The page itself is fine; the publisher on the seed host may not have run yet."));

// Independent of the census fetch: one failing should not blank the other.
fetch("stable-nodes.json?t=" + Date.now())
  .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
  .then(renderStable)
  .catch(() => { document.getElementById("stableSection").style.display = "none"; });

// history.json: the nodes-over-time, network-mix and archival/pruned charts. Independent of
// every other fetch; on any failure the three sections stay hidden and nothing else is
// affected. (It used to feed a single-series adoption chart that duplicated the per-policy
// chart, and was dropped for that reason; the series it carries now are not duplicated
// anywhere.)
//
// Every point is validated here rather than trusted: a point with no usable ts is dropped, a
// point with no usable count draws a gap rather than a zero, and `net` / `storage` are
// nulled unless they are objects whose four or three known keys are present. None of these
// values can reach the DOM except through numOr and fmt.
function renderHistory(raw) {
  if (!Array.isArray(raw)) { HISTORY = null; return; }
  const pts = [];
  for (const r of raw) {
    if (!obj(r)) continue;
    const ts = numOr(r.ts, null);
    if (ts === null || ts <= 0) continue;
    // The two node counts are kept SEPARATE rather than collapsed into one series here:
    // picking between them is the chart's job, because only the chart knows whether the
    // wider one has enough history to be worth switching to (see chooseBasis). A zero or a
    // missing value becomes null, which draws a gap rather than a published zero.
    const pos = v => { const n = numOr(v, null); return n !== null && n > 0 ? n : null; };
    const reachable = pos(r.b2b_reachable);
    let polled = pos(r.b2b_polled_recently);
    // A point from before b2b_polled_recently existed may still carry the pre-spliced
    // `nodes` field; it is only the polled count when the basis says so.
    if (polled === null && r.nodes_basis === "recent") polled = pos(r.nodes);
    if (reachable === null && polled === null) continue;   // nothing to draw on this point

    const netAt = key => {
      const rawNet = obj(r[key]);
      if (!rawNet) return null;
      const t = {};
      for (const k of ["tor", "i2p", "ipv4", "ipv6"]) t[k] = Math.max(0, numOr(rawNet[k], 0));
      return (t.tor + t.i2p + t.ipv4 + t.ipv6) > 0 ? t : null;
    };
    const rawSt = obj(r.storage);
    let storage = null;
    if (rawSt) {
      const t = {};
      for (const k of ["archival", "pruned", "other"]) t[k] = Math.max(0, numOr(rawSt[k], 0));
      if (t.archival + t.pruned + t.other > 0) storage = t;
    }
    pts.push({ ts, reachable, polled,
               netGood: netAt("net_good"), netRecent: netAt("net_recent"),
               storage, crawler_change: r.crawler_change === true });
  }
  pts.sort((a, b) => a.ts - b.ts);
  HISTORY = pts.length >= 2 ? pts : null;
  if (HISTORY) drawHistoryCharts();
}

fetch("history.json?t=" + Date.now())
  .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
  .then(renderHistory)
  .catch(() => {
    HISTORY = null;
    for (const id of ["nodesChartSection", "storageChartSection"]) {
      const e = $(id); if (e) e.hidden = true;
    }
    const w = $("netMixWrap"); if (w) w.hidden = true;
  });

// switched-nodes.json: optional. Missing or malformed leaves the panel hidden.
fetch("switched-nodes.json?t=" + Date.now())
  .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
  .then(renderSwitched)
  .catch(() => { SWITCHED = null; $("switchedSection").hidden = true; });

// rejected-blocks.json: optional, updated hourly. Missing or malformed leaves the panel hidden.
fetch("rejected-blocks.json?t=" + Date.now())
  .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
  .then(renderRejected)
  .catch(() => { REJECTED = null; $("rejectedSection").hidden = true; });

// Donate: copy the address to the clipboard. Independent of every fetch above, so it works
// even if the census file never loads. The address is read from the button's own data
// attribute, so a copy never depends on how the <code> element happened to render. Covers
// both the strip under the figures and the full section at the bottom.
for (const btn of document.querySelectorAll("button.donate-copy")) {
  btn.addEventListener("click", () => {
    const addr = btn.getAttribute("data-addr") || "";
    if (!navigator.clipboard) return;
    navigator.clipboard.writeText(addr).then(() => {
      const prev = btn.textContent;
      btn.textContent = "Copied";
      btn.classList.add("done");
      setTimeout(() => { btn.textContent = prev; btn.classList.remove("done"); }, 1600);
    }).catch(() => {});
  });
}

// releases.json: first seen, last seen and peak for the software table, plus the first-seen
// marker times on the policy chart. Independent of the census fetch; on failure the table
// still renders from data.json with em-dashes in those three columns.
fetch("releases.json?t=" + Date.now())
  .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
  .then(r => {
    RELEASE_ROWS = Array.isArray(r) ? r : null;
    if (DATA) renderSoftware();             // data.json may have landed before this
    renderUpgrade();                        // the upgrade table is read from this file alone
    if (POLICY_SERIES) drawPolicyChart();   // the chart may have drawn before this arrived
  })
  .catch(() => { RELEASE_ROWS = null; const s = $("upgradeSection"); if (s) s.hidden = true; });

// knots-releases.json: the real Knots release tags the publisher classified against, so this
// page reaches the same verdict about a user agent instead of trusting its shape. Independent
// of every other fetch. On any failure -- missing file, HTTP error, wrong shape, no usable
// tag in it -- KNOTS_TAGS stays null and every official-shaped build counts as official,
// which is how this page behaved before the file existed.
fetch("knots-releases.json?t=" + Date.now())
  .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
  .then(j => {
    const names = obj(j) && Array.isArray(j.tags) ? j.tags : null;
    if (!names) return;
    const keys = new Set();
    for (const n of names) { const k = knotsTagKey(n); if (k !== null) keys.add(k); }
    if (!keys.size) return;                 // a list with no usable tag is no list at all
    // first_seen is additive and optional: absent or malformed -> existence only. A name with
    // no usable entry is left out of the map, i.e. trusted, exactly as before the map existed.
    let fsMap = null;
    if (obj(j.first_seen)) {
      fsMap = new Map();
      for (const n of names) {
        const k = knotsTagKey(n), v = numOr(j.first_seen[n], null);
        if (k === null || v === null || v < 0) continue;
        if (!fsMap.has(k) || v < fsMap.get(k)) fsMap.set(k, v);
      }
    }
    KNOTS_TAGS = keys;
    KNOTS_FIRST_SEEN = fsMap;
    if (DATA) { renderSoftware(); renderVersionPie(); }
    if (POLICY_SERIES) drawPolicyChart();   // the release markers are scored against it
  })
  .catch(() => { KNOTS_TAGS = null; KNOTS_FIRST_SEEN = null; });

// policies.json: the policy chart's id->label names, and the fallback source of policy NAMES
// for the activation section when the published sample predates data.policy/next_policy. It
// is never used to decide which releases enforce a rule. On any failure the ids fall back to
// readable defaults and the activation section falls back to neutral wording.
fetch("policies.json?t=" + Date.now())
  .then(r => (r.ok ? r.json() : []))
  .then(pol => {
    if (Array.isArray(pol)) {
      POLICY_LIST = pol;
      for (const p of pol) if (p && p.id) {
        POLICY_LABELS[p.id] = p.short || p.name || p.id;
        POLICY_MIN[p.id] = p.enforcing_min_version;
      }
      if (DATA) { renderActivation(); renderSoftware(); }
      if (REJECTED) paintRejected();        // its caption names the oldest enforcing release
    }
  })
  .catch(() => {})
  .finally(() => fetch("policy-history.json?t=" + Date.now())
    .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
    .then(h => renderPolicyHistory(h, POLICY_LABELS))
    .catch(() => { POLICY_SERIES = null; $("policyChartSection").hidden = true; }));

// spam-share.json: independent of every fetch above. Any failure leaves the section hidden.
fetch("spam-share.json?t=" + Date.now())
  .then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
  .then(renderSpamShare)
  .catch(() => { SPAM_SERIES = null; $("spamShareSection").hidden = true; });
