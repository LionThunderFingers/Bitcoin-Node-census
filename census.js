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

// ---- spam by kind, release by release (spam-share.json) ----
// One stacked bar per UTC day of cesspool.lol's sewage share, split by kind, above a strip of
// node versions on the same time axis, with the day each final Knots release was first seen.
// tools/gen_spam_share.py works out the daily figures; this validates, adds up and draws them.
// Every value is untrusted: numbers only through numOr and range checks, names only through a
// pattern, text only as text nodes, and the only links are the fixed cesspool URLs (the block
// one built from a number). A missing or unusable file hides the section; a file without usable
// block days shows the source line only.
let SPAM_SERIES = null;   // {days, kinds, groups, markers, eras, bars, geo, ...}
const SS_VIEW = { mode: "share", range: 0 };   // the two switches; range 0 = every day
const SS_NS = "http://www.w3.org/2000/svg";
const SS_GROUP = /^(?:[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|Plumb|other)$/;
const SS_KIND = /^[a-z0-9_-]{1,40}$/;
const SS_ERA = /^(?:all days|(?:before )?[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})$/;
const SS_WIDE = 700;      // chart width from which names sit beside the chart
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
const ssDate = iso => dayLabel(new Date(iso + "T00:00:00Z"));
const ssSum = a => a.reduce((p, q) => p + q, 0);
const ssPc = v => v > 0 && v < 0.05 ? "under 0.1%" : (v < 9.95 ? v.toFixed(1) : Math.round(v)) + "%";
// Bytes as a plain size, decimal units.
const ssSize = v => v >= 999.5e6 ? (v / 1e9).toFixed(2) + "\u00a0GB"
  : v >= 999.5e3 ? (v / 1e6).toFixed(v < 9.95e6 ? 1 : 0) + "\u00a0MB"
  : v >= 1000 ? Math.round(v / 1000) + "\u00a0KB" : Math.round(v) + "\u00a0bytes";
const ssAnd = a => a.length > 1 ? a.slice(0, -1).join(", ") + " and " + a[a.length - 1] : a.join("");

// Names, order and colours of the kinds depend on the id only, never on the position in `types`,
// which changes over time.
function ssKindName(g) {
  if (g === "other") return "Everything else";
  if (g === "unknown") return "Unknown kind";
  const s = g.replace(/[-_]+/g, " ").trim() || g;
  return s[0].toUpperCase() + s.slice(1);
}
const SS_ORDER = ["fake-multisig", "fake-multisig-padded", "fake-multisig-equal", "fake-multisig-*",
  "small-output-run", "runes", "*", "unknown", "other"];
const SS_FIXED = new Map(Object.entries({
  "fake-multisig": "m1", "fake-multisig-padded": "m2", "fake-multisig-equal": "m3",
  "small-output-run": "sm", "runes": "ru", "unknown": "unknown", "other": "tother",
  "swap-memo": "k1", "opreturn-data": "k2", "opreturn-text": "k3", "token-json": "k4", "counterparty": "k5" }));
function ssKindRank(g) {
  const i = SS_ORDER.indexOf(g);
  return i >= 0 ? i : SS_ORDER.indexOf(g.startsWith("fake-multisig-") ? "fake-multisig-*" : "*");
}
// A kind without a fixed colour hashes (FNV-1a) into the five spare ones, moving on to the next
// when another kind on the chart already has it.
function ssKindColours(kinds) {
  const out = new Map(), used = new Set();
  for (const g of kinds) {
    const c = SS_FIXED.get(g) || (g.startsWith("fake-multisig-") ? "m4" : null);
    if (c) { out.set(g, "var(--ss-" + c + ")"); used.add(c); }
  }
  for (const g of [...kinds].sort()) {
    if (out.has(g)) continue;
    let h = 0x811c9dc5;
    for (let i = 0; i < g.length; i++) { h ^= g.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
    let k = h % 5;
    for (let i = 0; i < 5 && used.has("k" + (k + 1)); i++) k = (k + 1) % 5;
    used.add("k" + (k + 1));
    out.set(g, "var(--ss-k" + (k + 1) + ")");
  }
  return out;
}
function ssGroupColour(groups, g) {
  if (g === "Plumb") return "var(--ss-plumb)";
  if (g === "other") return "var(--ss-other)";
  const vers = groups.filter(x => x !== "Plumb" && x !== "other");
  return "var(--ss-v" + clamp(6 - vers.length + vers.indexOf(g), 1, 5) + ")";
}
const ssGroupName = g => g === "other" ? "Other" : g;
const ssChip = colour => el("i", { class: "ss-chip", style: "background:" + colour, "aria-hidden": "true" });

function renderSpamShare(d) {
  const sec = $("spamShareSection");
  if (!sec) return;
  if (!obj(d)) { sec.hidden = true; return; }
  const within = (v, lo, hi) => { const x = numOr(v, null); return x !== null && x >= lo && x <= hi ? x : null; };
  const pct = v => within(v, 0, 100);
  const names = (v, re) => Array.isArray(v) && v.length <= 8 && new Set(v).size === v.length &&
    v.every(g => typeof g === "string" && re.test(g)) ? v : [];
  const list = (v, len, f) => {
    if (!len || !Array.isArray(v) || v.length !== len) return null;
    const a = v.map(f);
    return a.every(x => x !== null) ? a : null;
  };
  const groups = names(d.groups, SS_GROUP), types = names(d.types, SS_KIND);
  const kinds = [...types].sort((a, b) => ssKindRank(a) - ssKindRank(b) || (a < b ? -1 : 1));
  const order = kinds.map(g => types.indexOf(g));
  const inOrder = a => a && order.map(i => a[i]);

  // Days: validated, then made dense (one entry per calendar day), because the x axis is the
  // position in this list.
  const rows = new Map();
  for (const r of Array.isArray(d.days) ? d.days.slice(0, 3000) : []) {
    const dn = obj(r) ? ssDay(r.d) : null;
    if (dn === null) continue;
    const n = within(r.n, 1, 1e6), w = n === null ? null : pct(r.w);
    const has = w !== null;
    // b, z and h (optional): the day's block size in virtual bytes, its blocks without spam, and
    // its blocks that are more than half spam
    const b = has ? within(r.b, 1, n * 1e6 + 1) : null, z = has ? within(r.z, 0, n) : null,
      h = has ? within(r.h, 0, n) : null;
    const t = has ? inOrder(list(r.t, types.length, pct)) : null;
    const tv = t ? inOrder(list(r.tv, types.length, v => within(v, 0, 1e10))) : null;
    // rb and rt (optional): the day's blocks and each kind's spam in real bytes, as stored on disk
    const rb = t ? within(r.rb, 1, n * 4e6) : null;
    const rt = rb !== null ? inOrder(list(r.rt, types.length, v => within(v, 0, rb))) : null;
    // f and sf (optional): all fees of the day's blocks and the part paid by spam, in sats
    const sf = has ? within(r.sf, 0, within(r.f, 0, 21e14) ?? -1) : null, f = sf === null ? null : numOr(r.f, null);
    // s2 / c2 are the version shares over every node answering; s / c the older rated-good pair.
    // Both are kept: which one is drawn is decided once for the whole series, below.
    const sRecent = list(r.s2, groups.length, pct), sGood = list(r.s, groups.length, pct);
    rows.set(dn, { w, m: has ? pct(r.m) : null, n: has ? n : 0, b, z, h, t, tv, rb, rt, f, sf, sRecent, sGood,
                   cRecent: sRecent && within(r.c2, 1, 1e9), cGood: sGood && within(r.c, 1, 1e9) });
  }
  const seen = [...rows.keys()].sort((a, b) => a - b), lo = seen[0], hi = seen[seen.length - 1];
  const days = [], none = { w: null, m: null, n: 0, b: null, z: null, h: null, t: null, tv: null, rb: null, rt: null, f: null, sf: null,
                            sRecent: null, sGood: null, cRecent: null, cGood: null };
  if (seen.length && hi - lo < 3000) {
    for (let k = lo; k <= hi; k++) days.push({ date: ssIso(k), ts: k * 86400, ...(rows.get(k) || none) });
  }
  const idx = new Map(days.map((x, i) => [x.date, i]));
  // One basis for the whole version strip. This axis is UTC days, not hourly samples, so the
  // "a week of its own history" rule is 7 here rather than 168.
  const basis = chooseBasis(days, x => x.sRecent !== null, 7);
  let switchIdx = -1, recent = null;
  days.forEach((x, i) => {
    x.s = basisPick(basis, x, x.sRecent, x.sGood);
    x.c = null;
    if (x.s === null) return;
    const now = x.s === x.sRecent;
    x.c = now ? x.cRecent : x.cGood;
    if (recent === false && now && switchIdx < 0) switchIdx = i;
    recent = now;
  });

  // Per day, in stacking order: `sh` the percent of block weight and `vb` the size of each kind,
  // with one more entry at the end for spam on a day that has no split by kind. The
  // published shares are rounded, so they are scaled to end exactly on the day's total.
  // Sizes are real bytes when every graded day has them, else virtual for every day, never a mix.
  const disk = days.every(x => x.w === null || x.rt !== null);
  const blank = kinds.map(() => 0);
  const cum = [...blank, 0];
  let haveCum = true, cumB = 0;
  for (const x of days) {
    x.sh = x.vb = null;
    x.size = disk ? x.rb : x.b;
    if (x.w !== null) {
      const sum = x.t ? ssSum(x.t) : 0;
      const k = sum > 0 && Math.abs(sum - x.w) <= 0.5 ? x.w / sum : 1;
      x.sh = x.t ? [...x.t.map(v => v * k), 0] : [...blank, x.w];
      x.vb = disk ? [...x.rt, 0] : x.tv ? [...x.tv, 0] : x.b !== null ? x.sh.map(v => v / 100 * x.b) : null;
      if (x.vb) x.vb.forEach((v, j) => { cum[j] += v; }); else haveCum = false;
      cumB += x.size || 0;
    }
    x.cum = cum.slice();
    x.cumB = cumB;
  }
  const graded = days.filter(x => x.w !== null);
  const haveChart = graded.length >= 2;

  const markers = [], eras = [];
  for (const r of haveChart && Array.isArray(d.releases) ? d.releases.slice(0, 200) : []) {
    if (!obj(r) || typeof r.v !== "string" || !/^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$/.test(r.v)) continue;
    if (idx.has(r.d)) markers.push({ v: r.v, i: idx.get(r.d) });
  }
  markers.sort((a, b) => a.i - b.i);
  for (const r of haveChart && Array.isArray(d.eras) ? d.eras.slice(0, 200) : []) {
    if (!obj(r) || typeof r.name !== "string" || !SS_ERA.test(r.name)) continue;
    const w = pct(r.w), n = within(r.n, 0, 1e9);
    if (w === null || n === null || !idx.has(r.start) || !idx.has(r.end)) continue;
    const a = idx.get(r.start), b = idx.get(r.end);
    if (a <= b) eras.push({ name: r.name, a, b, w, m: pct(r.m), n });
  }
  // The first day with version data, and the run of small-sample days that starts there.
  const smallBelow = numOr(d.small_below, 0);
  const firstS = days.findIndex(x => x.s);
  for (let i = firstS; i >= 0 && i < days.length && days[i].c !== null && days[i].c < smallBelow; i++) {
    days[i].small = true;
  }

  // new_kinds (optional) covers every kind. One bad entry and the whole list is not trusted.
  let newKinds = null;
  if (Array.isArray(d.new_kinds) && d.new_kinds.length <= 100) {
    const a = d.new_kinds.map(r => obj(r) && typeof r.kind === "string" && SS_KIND.test(r.kind) &&
      ssDay(r.first) !== null && pct(r.share) !== null
      ? { kind: r.kind, first: r.first, share: pct(r.share) } : null);
    if (a.every(x => x !== null)) newKinds = a;
  }
  // half (optional): the fewest blocks that hold half of all spam, and how many blocks there are
  const ho = obj(d.half) ? within(d.half.of, 1, 1e9) : null, hb = ho === null ? null : within(d.half.blocks, 1, ho);
  const lb = obj(d.latest_block) ? d.latest_block : {};
  SPAM_SERIES = {
    days, idx, groups: firstS >= 0 ? groups : [], kinds, colours: ssKindColours(kinds), markers, eras,
    disk, haveChart, haveB: haveChart && graded.every(x => x.b !== null), haveCum: haveChart && haveCum,
    haveFees: haveChart && disk && haveCum && graded.every(x => x.f !== null && x.b !== null && x.tv !== null),
    half: haveChart && disk && hb !== null ? hb / ho : null, pools: haveChart ? ssPools(d.pools) : null,
    firstS, switchIdx, recent, first: graded[0], last: graded[graded.length - 1],
    firstPartial: d.first_partial === true,
    grader: typeof d.grader_version === "string" && /^[A-Za-z0-9.+_-]{1,64}$/.test(d.grader_version)
      ? d.grader_version : null,
    last24: obj(d.last24h) ? within(d.last24h.share, 0, 1) : null,
    height: within(lb.height, 1, 1e9), btime: within(lb.time, 1, 1e11),
    bars: [], cursor: -1, geo: null
  };
  sec.hidden = false;
  ssSource(SPAM_SERIES);
  $("ssBody").hidden = !haveChart;
  if (!haveChart) return;
  ssAlert(SPAM_SERIES, newKinds);
  ssFigures(SPAM_SERIES);
  ssMonths(SPAM_SERIES);
  ssPoolTable(SPAM_SERIES);
  ssEraTable(SPAM_SERIES);
  ssHowTo(SPAM_SERIES);
  ssBind();
  if ($("ssDaily").open) ssDailyTable();
  drawSpamChart();
}

// pools (optional): the last 30 days per pool, as {name, own, via} with [blocks, bytes, spam
// bytes] for the blocks the pool built and for those its miners built. One bad entry and the
// whole table is left out.
const SS_POOL = /^[A-Za-z0-9][A-Za-z0-9 ._+&()-]{0,39}$/;
function ssPools(p) {
  if (!obj(p) || ssDay(p.start) === null || ssDay(p.end) === null || !Array.isArray(p.list) ||
      !p.list.length || p.list.length > 100) return null;
  const part = a => {
    if (!Array.isArray(a) || a.length !== 3) return null;
    const [n, size, spam] = a.map(v => numOr(v, -1));
    return n >= 0 && n <= 1e6 && size >= 0 && size <= n * 4e6 && spam >= 0 && spam <= size ? { n, size, spam } : null;
  };
  const row = r => {
    const own = obj(r) ? part(r.own) : null, via = own && part(r.via);
    return via ? { name: r.name, own, via, n: own.n + via.n, spam: own.spam + via.spam } : null;
  };
  const list = p.list.map(r => obj(r) && typeof r.name === "string" && SS_POOL.test(r.name) ? row(r) : null);
  const rest = row(p.rest);
  return rest && list.every(Boolean) ? { start: p.start, end: p.end, list, rest } : null;
}

// Sums over days for the fee figures: bytes on disk, counted (virtual) bytes and fees in sats,
// each for spam and for everything.
function ssTotals(days) {
  const t = { spam: 0, all: 0, vspam: 0, vall: 0, sf: 0, f: 0 };
  for (const x of days) {
    t.spam += ssSum(x.vb); t.all += x.size; t.vspam += ssSum(x.tv); t.vall += x.b; t.sf += x.sf; t.f += x.f;
  }
  return t;
}

// Average of f over days, weighted by block size (by block count when the file has no sizes).
function ssAvg(S, days, f) {
  let a = 0, w = 0;
  for (const x of days) {
    const k = S.haveB ? x.b : x.n;
    a += f(x) * k; w += k;
  }
  return w > 0 ? a / w : null;
}
const ssGraded = (S, a, b) => S.days.slice(Math.max(0, a), b + 1).filter(x => x.w !== null);

// "yesterday", or the date when the newest whole day of data is an older one.
const ssWhen = S => S.last.ts === Math.floor(Date.now() / 864e5) * 86400 - 86400
  ? "yesterday" : "on " + ssDate(S.last.date);

function ssFigures(S) {
  const L = S.last, li = S.idx.get(L.date), week = ssGraded(S, li - 7, li - 1), when = ssWhen(S);
  const before = v => v === null ? "" : ssPc(v) + " in the week before";
  const figs = [[ssPc(L.w), "of block space was spam " + when, before(ssAvg(S, week, x => x.w))]];
  if (S.haveCum) {
    const spam = ssSum(L.cum);
    figs.push([ssSize(spam), S.disk ? "of spam on a full node's disk" : "of block space taken by spam",
      (S.disk ? "since " : "virtual size, since ") + ssDate(S.first.date) + (S.haveB ? " · " + ssPc(100 * spam / L.cumB) + (S.disk ? " of all block data" : " of all block space") : "") +
      " · +" + ssSize(ssSum(L.vb)) + " " + when]);
  }
  if (S.haveFees) {
    const t = ssTotals(ssGraded(S, 0, li));
    if (t.f > 0) {
      figs.push([ssPc(100 * t.sf / t.f), "of all fees came from spam",
        "since " + ssDate(S.first.date) + ", for " + ssPc(100 * t.spam / t.all) + " of all block data"]);
    }
  }
  if (L.z !== null) {
    const zs = week.filter(x => x.z !== null), n = ssSum(zs.map(x => x.n));
    // the worst day for blocks that were mostly spam; a day with few blocks says little
    const half = x => 100 * x.h / x.n;
    const worst = S.days.filter(x => x.h > 0 && x.n >= 50).reduce((p, x) => p && half(p) >= half(x) ? p : x, null);
    figs.push([ssPc(100 * L.z / L.n), "of blocks had no spam " + when,
      [before(n ? 100 * ssSum(zs.map(x => x.z)) / n : null),
        worst && ssPc(half(worst)) + " were mostly spam on " + ssDate(worst.date) + ", the worst day"].filter(Boolean).join(" · ")]);
  }
  if (L.b !== null) {
    const bs = week.filter(x => x.b !== null), n = ssSum(bs.map(x => x.n));
    figs.push([ssPc(L.b / L.n / 1e4), "average block fullness " + when,
      before(n ? ssSum(bs.map(x => x.b)) / n / 1e4 : null)]);
  }
  $("ssFigs").replaceChildren(...figs.map(([v, k, note]) =>
    el("div", null, el("b", null, v), el("span", null, k), el("small", null, note))));
}

// The alert line, and each kind's status for the legend. With new_kinds missing or unusable the
// page checks the last 7 days itself, over the kinds the file names: never above 0.05% before
// (on at least 8 days), then 0.5% or more.
function ssAlert(S, newKinds) {
  const { days, kinds } = S;
  const split = days.map((x, i) => x.t ? i : -1).filter(i => i >= 0);
  const edge = split[split.length - 1] - 7;
  let fresh = newKinds;
  if (!fresh) {
    fresh = [];
    const base = split.filter(i => i <= edge), late = split.filter(i => i > edge);
    kinds.forEach((g, j) => {
      if (g === "other" || base.length < 8 || base.some(i => days[i].t[j] >= 0.05)) return;
      const hit = late.find(i => days[i].t[j] >= 0.5);
      if (hit !== undefined) {
        fresh.push({ kind: g, first: days[hit].date, share: Math.max(...late.map(i => days[i].t[j])) });
      }
    });
  }
  const isNew = new Map(fresh.map(r => [r.kind, r.first]));

  S.status = kinds.map((g, j) => {
    if (isNew.has(g)) return { text: "new since " + ssDate(isNew.get(g)), fresh: true };
    if (!split.length) return { text: "" };
    const peak = Math.max(...split.map(i => days[i].t[j]));
    // A trace of unnamed spam is not worth an alarm colour in the legend.
    if (g === "unknown" && peak < 0.05) return { text: "under 0.1%", trace: true };
    if (peak < 1) return { text: peak >= 0.05 ? "never above " + ssPc(peak) : "under 0.1%" };
    const now = ssAvg(S, ssGraded(S, days.length - 7, days.length - 1).filter(x => x.t), x => x.t[j]);
    const state = now === null ? "" : now >= 1 ? "now " + ssPc(now)
      : "quiet since " + ssDate(days[split.filter(i => days[i].t[j] >= 1).pop()].date);
    return { text: "peak " + ssPc(peak) + (state && ", " + state), state };
  });

  const box = $("ssAlert");
  box.classList.toggle("new", fresh.length > 0);
  box.hidden = split.length < 9 && !fresh.length;    // too little history to say anything
  if (fresh.length) {
    box.replaceChildren(el("strong", null, fresh.length > 1 ? "New spam kinds: " : "New spam kind: "),
      ssAnd(fresh.map(r => (r.kind === "unknown" ? "spam that cesspool.lol has no name for yet"
        : ssKindName(r.kind).toLowerCase()) + ", since " + ssDate(r.first) + ", up to " +
        ssPc(r.share) + " of a day's block space" +
        (kinds.includes(r.kind) ? "" : " (part of “everything else” in the chart)"))) + ".");
    return;
  }
  const span = newKinds ? 14 : 7;
  let text = "No new spam kind in the " + (ssWhen(S) === "yesterday" ? "last " + span + " days."
    : span + " days to " + ssDate(S.last.date) + ".");
  // The kind that was the latest to reach 5% of a day's block space. One that was already there
  // on the first day has no known start.
  let latest = null;
  kinds.forEach((g, j) => {
    if (g === "other") return;
    const i = split.find(k => days[k].t[j] >= 5);
    if (i !== undefined && i !== split[0] && (!latest || i > latest.i)) latest = { g, j, i };
  });
  if (latest) {
    const rel = S.markers.filter(m => m.i <= latest.i).pop(), n = rel ? latest.i - rel.i : 0;
    text += " The latest to pass 5% of block space was " + ssKindName(latest.g).toLowerCase() + ", on " +
      ssDate(days[latest.i].date) + (!rel ? "" : n === 0 ? ", the day " + rel.v + " was first seen"
        : ", " + n + (n === 1 ? " day" : " days") + " after " + rel.v) + ".";
    const st = S.status[latest.j].state;
    if (st) text += " " + st[0].toUpperCase() + st.slice(1) + ".";
  }
  box.replaceChildren(text);
}

// ---- the chart ----
// Text widths come from a canvas, so labels can be placed before anything is drawn.
let ssCanvas = null;
function ssTextWidth(text, bold) {
  if (!ssCanvas) ssCanvas = document.createElement("canvas").getContext("2d");
  if (!ssCanvas) return text.length * 7;
  ssCanvas.font = (bold ? "600 " : "") + "12px " + getComputedStyle($("ssHost")).fontFamily;
  return ssCanvas.measureText(text).width;
}
// Round axis steps, about n of them, from 0 to at least max.
function ssScale(max, n) {
  const raw = max / n, p = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 5, 10].find(m => m * p >= raw * 0.999) * p;
  return Array.from({ length: Math.ceil(max / step - 1e-6) + 1 }, (_, i) => +(i * step).toPrecision(6));
}

// The bars on screen: one per day, or one per week (counted back from the newest day, so only
// the oldest can be short) when a day would be under 2 px wide.
function ssBars(S, from, size) {
  const out = [];
  for (let b = S.days.length - 1; b >= from; b -= size) {
    const a = Math.max(from, b - size + 1);
    const ds = S.days.slice(a, b + 1), gs = ds.filter(x => x.w !== null), vs = ds.filter(x => x.s);
    const mean = (xs, k) => xs.length && xs.every(x => x[k])
      ? xs[0][k].map((_, j) => ssSum(xs.map(x => x[k][j])) / xs.length) : null;
    out.push({
      a, b, n: ssSum(gs.map(x => x.n)), w: ssAvg(S, gs, x => x.w),
      sh: gs.length ? gs[0].sh.map((_, j) => ssAvg(S, gs, x => x.sh[j])) : null,
      vb: mean(gs, "vb"),                                           // average per day
      size: gs.length && S.haveB ? ssSum(gs.map(x => x.size)) / gs.length : null,
      full: gs.length && S.haveB ? ssSum(gs.map(x => x.b)) / ssSum(gs.map(x => x.n)) / 1e4 : null,
      z: gs.length && gs.every(x => x.z !== null) ? ssSum(gs.map(x => x.z)) : null,
      cum: ds[ds.length - 1].cum,
      s: mean(vs, "s"), c: vs.length ? vs[vs.length - 1].c : null, small: vs.length > 0 && vs.every(x => x.small)
    });
  }
  return out.reverse();
}

function drawSpamChart() {
  const S = SPAM_SERIES, box = $("ssChart");
  if (!box || !S || !S.haveChart) return;
  const days = S.days, total = days.length;
  const can = { share: true, vol: S.haveB };
  if (!can[SS_VIEW.mode]) SS_VIEW.mode = "share";
  if (SS_VIEW.range >= total) SS_VIEW.range = 0;
  const mode = SS_VIEW.mode;
  for (const b of $("ssMode").children) {
    b.hidden = !can[b.dataset.v];
    b.setAttribute("aria-pressed", String(b.dataset.v === mode));
  }
  for (const b of $("ssRange").children) {
    b.hidden = +b.dataset.v >= total;
    b.setAttribute("aria-pressed", String(+b.dataset.v === SS_VIEW.range));
  }
  $("ssMode").hidden = !can.vol;
  $("ssRange").hidden = total <= 30;

  const W = Math.max(240, Math.floor(numOr(box.clientWidth, 0) || 600));
  const wide = W >= SS_WIDE, from = SS_VIEW.range ? total - SS_VIEW.range : 0, N = total - from;
  const ml = wide ? 156 : 40, mr = wide ? 122 : 2, pw = W - ml - mr;
  const st = pw / N, size = st < 2 ? 7 : 1;
  const X = i => ml + (i - from) * st;
  const bars = ssBars(S, from, size);
  const slot = st * size, gap = slot > 5 ? 2 : slot > 3 ? 1 : 0.4;
  const barX = q => X(q.a), barW = q => Math.max(0.6, (q.b - q.a + 1) * st - gap);

  // scale: percent, or MB / GB
  const tops = bars.map(q => !q.sh ? 0
    : mode === "share" ? q.w : Math.max(q.size, ssSum(q.vb)));
  let max = Math.max(...tops);
  // A few very large days would flatten every other bar, so volume is cut off above them.
  if (mode === "vol") {
    const cut = [...tops].sort((a, b) => a - b)[Math.floor(tops.length * 0.88)] * 1.35;
    if (cut > 0) max = Math.min(max, cut);
  }
  const unit = mode === "share" ? 1 : max >= 2e9 ? 1e9 : 1e6;
  const ticks = ssScale(Math.max(max / unit, mode === "share" ? 4 : 0.01), 4);
  const ymax = ticks[ticks.length - 1];
  const over = i => tops[i] / unit > ymax * 1.001;

  // Release names: newest first, each on the lower row if it fits, else on the upper one. With
  // no room on either, the line still marks it and the details box names it.
  const levels = [[], []], tags = [];
  for (const m of S.markers.filter(m => m.i >= from).reverse()) {
    const half = ssTextWidth(m.v, true) / 2, x = X(m.i), c = clamp(x, half, W - half);
    const row = levels.findIndex(r => r.every(([p, q]) => c + half + 5 < p || c - half - 5 > q));
    if (row >= 0) levels[row].push([c - half, c + half]);
    tags.push({ v: m.v, x, c, row });
  }
  const yAvg = (wide ? 0 : 20) + levels.filter(r => r.length).length * 15 + 14;
  const T = yAvg + (mode === "share" ? 8 : -2), ht = wide ? 250 : 200;
  const strip = S.groups.length > 0, vh = strip ? 112 : 0;
  // one row per kind that ever took 1% of a day's block space
  const K = S.kinds.length, rh = 15;
  const rows = S.kinds.map((g, j) => ({ g, j })).filter(r => r.g !== "other" && days.some(x => x.sh && x.sh[r.j] >= 1));
  const ty = T + ht + (rows.length ? (wide ? 22 : 34) : 0), yt = ty + rows.length * rh;
  const vy = yt + (strip ? (wide ? 26 : 34) : 0), yb = vy + vh, H = yb + 24;
  const Y = v => T + ht * (1 - clamp(v, 0, ymax) / ymax);
  const f = v => v.toFixed(1);

  const svg = ssSvg("svg", { width: W, height: H, viewBox: "0 0 " + W + " " + H, "aria-hidden": "true" });
  const add = (name, attrs, text) => { const e = ssSvg(name, attrs, text); svg.appendChild(e); return e; };
  const title = (y, a, b, c) => {
    if (wide) {
      add("text", { x: 0, y: y + 12, class: "nm" }, a);
      add("text", { x: 0, y: y + 28 }, b);
      if (c) add("text", { x: 0, y: y + 44 }, c);
    } else {
      add("text", { x: 0, y: y - 8 }).append(ssSvg("tspan", { class: "nm" }, a), ", " + b + (c ? ", " + c : ""));
    }
  };
  const big = unit === 1e9 ? "GB" : "MB";
  const [name, sub] = mode === "share" ? ["All spam", "% of block weight"]
    : ["All block data", big + " per day"];
  title(wide ? T : 20, name, sub, size > 1 ? "weekly" : "");
  for (const t of ticks) {
    add("line", { x1: ml, x2: ml + pw, y1: Y(t), y2: Y(t), stroke: "var(--line-soft)" });
    add("text", { x: ml - 6, y: Y(t) + 4, "text-anchor": "end" }, fmt(t) + (mode === "share" ? "%" : ""));
  }

  // stacked bars, one path per kind
  const bands = [...S.kinds.map(g => S.colours.get(g)), "var(--ss-nosplit)"];
  if (mode === "vol") bands.push("var(--ss-rest)");
  const values = bars.map(q => mode === "share" ? q.sh
    : q.vb && [...q.vb, Math.max(0, q.size - ssSum(q.vb))]);
  const base = bars.map(() => 0);
  bands.forEach((fill, j) => {
    let p = "";
    bars.forEach((q, i) => {
      if (!values[i]) return;
      const y0 = Y(base[i]); base[i] += values[i][j] / unit;
      const h = y0 - Y(base[i]);
      if (h > 0.15) p += "M" + f(barX(q)) + " " + y0.toFixed(2) + "h" + f(barW(q)) + "v" + (-h).toFixed(2) + "h" + f(-barW(q)) + "z";
    });
    if (p) add("path", { d: p, fill });
  });
  bars.forEach((q, i) => {
    if (over(i)) add("path", { d: "M" + f(barX(q) + barW(q) / 2 - 3.5) + " " + (T - 2) + "l3.5 -5l3.5 5z", fill: "var(--text-2)" });
  });

  // the days each kind was active. Days without a split by kind stay empty.
  if (rows.length) title(ty, size > 1 ? "Active weeks" : "Active days", "1% or more", "");
  rows.forEach((r, n) => {
    const y = ty + n * rh, fits = (t, w) => ssTextWidth(t) <= w;
    let track = "", on = "", free = [0, 0], start = ml;
    const gap = end => { if (end - start > free[1] - free[0]) free = [start, end]; };
    bars.forEach(q => {
      if (!q.sh || q.sh[K] > 0) return;
      const x0 = X(q.a), x1 = X(q.b + 1), box = "M" + f(x0) + " " + (y + 2) + "H" + f(x1) + "v" + (rh - 4) + "H" + f(x0) + "z";
      track += box;
      if (q.sh[r.j] >= 1) { on += box; gap(x0); start = x1; }
    });
    gap(ml + pw);
    if (track) add("path", { d: track, fill: "var(--surface-2)", "shape-rendering": "crispEdges" });
    if (on) add("path", { d: on, fill: S.colours.get(r.g), "shape-rendering": "crispEdges" });
    // the name goes beside the row, or on a narrow screen into its widest empty stretch
    let name = ssKindName(r.g).replace(/^Fake multisig (?=.)/, "Multisig ");
    if (wide) {
      while (name.length > 4 && !fits(name, mr - 14)) name = name.replace(/.…?$/, "…");
      add("text", { x: ml + pw + 12, y: y + 11 }, name);
    } else if (fits(name, free[1] - free[0] - 8)) {
      add("text", { x: free[0] + 4, y: y + 11, class: "in" }, name);
    }
  });

  // node versions
  if (strip) {
    title(vy, "Node versions", "% of BLAKE2b nodes");
    const sum = bars.map(() => 0);
    S.groups.forEach((g, j) => {
      const p = ["", ""], fill = ssGroupColour(S.groups, g);
      bars.forEach((q, i) => {
        if (!q.s) return;
        const y0 = vy + vh * (1 - sum[i] / 100);
        sum[i] = Math.min(100, sum[i] + q.s[j]);
        const y1 = vy + vh * (1 - sum[i] / 100), x1 = Math.min(ml + pw, X(q.b + 1) + 0.4);
        if (y0 > y1) p[q.small ? 1 : 0] += "M" + f(barX(q)) + " " + f(y0) + "H" + f(x1) + "V" + f(y1) + "H" + f(barX(q)) + "z";
      });
      if (p[0]) add("path", { d: p[0], fill });
      if (p[1]) add("path", { d: p[1], fill, opacity: 0.55 });
    });
    const empty = X(clamp(S.firstS, from, total)) - ml;
    if (empty > ssTextWidth("no census yet") + 12) {
      add("text", { x: ml + empty / 2, y: vy + vh / 2 + 4, "text-anchor": "middle" }, "no census yet");
    }
  }
  const lastV = days.slice(from).reverse().find(x => x.s);
  $("ssVers").hidden = wide || !lastV;
  if (lastV && wide) {
    // names at the right edge, level with their band, pushed apart where bands are thin
    let c = 0, prev = Infinity;
    const at = S.groups.map((g, j) => {
      const mid = vy + vh * (1 - (c + lastV.s[j] / 2) / 100) + 4;
      c += lastV.s[j];
      return (prev = Math.min(mid, prev - 14));
    });
    for (let j = at.length - 1, top = vy + 6; j >= 0; j--, top += 14) at[j] = Math.max(at[j], top);
    S.groups.forEach((g, j) => {
      add("rect", { x: ml + pw + 12, y: at[j] - 9, width: 9, height: 9, fill: ssGroupColour(S.groups, g) });
      add("text", { x: ml + pw + 26, y: at[j] }, ssGroupName(g) + "  " + ssPc(lastV.s[j]));
    });
  } else if (lastV) {
    $("ssVers").replaceChildren(...S.groups.map((g, j) => el("li", null, ssChip(ssGroupColour(S.groups, g)),
      el("span", null, ssGroupName(g) + " ", el("small", null, ssPc(lastV.s[j]))))).reverse());
  }

  // days along the bottom: the 1st and 15th, or every 7th day on a short range
  let edge = -Infinity, year = new Date().getUTCFullYear();
  for (let i = from; i < total; i++) {
    const [y, mon, dom] = days[i].date.split("-").map(Number);
    if (!(N <= 31 ? (i - from) % 7 === 0 : dom === 1 || (dom === 15 && N <= 200))) continue;
    const label = dom + " " + MONTHS[mon - 1] + (y !== year ? " " + y : "");
    const half = ssTextWidth(label) / 2, x = X(i) + st / 2;
    if (x - half < edge + 14 || x - half < 0 || x + half > W) continue;
    edge = x + half; year = y;
    add("text", { x, y: H - 6, "text-anchor": "middle" }, label);
  }

  // releases: all lines first, then the names over them
  for (const g of tags) {
    // a line from the upper row does not run through a name on the lower one
    const crosses = g.row === 1 && levels[0].some(([p, q]) => g.x > p - 2 && g.x < q + 2);
    const top = g.row < 0 ? yAvg + 2 : yAvg - 11 - (crosses ? 0 : g.row * 15);
    for (const [y1, y2] of wide ? [[top, yb]] : [[top, T + ht], [ty, yt], [vy, yb]]) {
      if (y1 === y2) continue;
      add("line", { x1: g.x, x2: g.x, y1, y2, stroke: "var(--text-2)", "stroke-dasharray": "3 3" });
    }
  }
  for (const g of tags) {
    if (g.row >= 0) add("text", { x: g.c, y: yAvg - 15 - g.row * 15, "text-anchor": "middle", class: "nm rel" }, g.v);
  }
  for (const e of mode === "share" ? S.eras : []) {
    if (e.b < from) continue;
    const x = X(Math.max(e.a, from)), room = X(e.b + 1) - x - 9;
    const text = ["avg " + ssPc(e.w), ssPc(e.w)].find(t => ssTextWidth(t) <= room);
    if (text) add("text", { x: x + 5, y: yAvg, class: "av" }, text);
  }

  const mark = add("rect", { x: 0, y: T, width: 0, height: yb - T, fill: "var(--text)", opacity: 0.13 });
  box.replaceChildren(svg);
  S.bars = bars;
  S.geo = { W, H, T, ml, pw, mark, x0: barX, x1: q => X(q.b + 1), size };
  ssHide();
  ssLegend(S, mode);
  $("ssNote").textContent = [
    size === 1 ? "" : "Each bar is the average of one week.",
    tops.some((_, i) => over(i)) ? "▲ marks a bar that is cut off at the top. Pick it to see its size." : ""
  ].filter(Boolean).join(" ");
}

function ssLegend(S, mode) {
  const item = (colour, name, text, fresh) => el("li", null, ssChip(colour), el("span", null, name + " ",
    el("small", { class: fresh ? "new" : "" }, text)));
  const k = S.kinds.length;
  const total = j => ssSize(S.last.cum[j]) + " in total";
  // Volume gives each kind's size since the first graded day, and when it stopped or started.
  const text = ({ text, state = "", fresh }, j) => mode === "share" ? text
    : total(j) + (fresh ? ", " + text : state.startsWith("quiet") ? ", " + state : "");
  const items = S.kinds.map((g, j) => S.status[j].trace ? null
    : item(S.colours.get(g), ssKindName(g), text(S.status[j], j), S.status[j].fresh)).filter(Boolean);
  if (S.days.some(x => x.sh && x.sh[k] > 0)) {
    items.push(item("var(--ss-nosplit)", k ? "Spam not split by kind" : "Spam", mode === "vol" ? total(k) : ""));
  }
  if (mode === "vol") items.push(item("var(--ss-rest)", "Not spam", ""));
  $("ssLegend").replaceChildren(...items);
}

// ---- one bar's details: the box, and the same text for screen readers ----
// Lines are [value, text, colour]; null is a divider.
function ssDetails(S, q) {
  const perDay = q.b > q.a ? " a day" : "", lines = [], k = S.kinds.length;
  const rels = S.markers.filter(m => m.i >= q.a && m.i <= q.b).map(m => m.v);
  const head = (q.b > q.a ? ssDate(S.days[q.a].date) + " to " : "") + ssDate(S.days[q.b].date) +
    (q.a === 0 && S.firstPartial ? " (partial day)" : "") + (rels.length ? " · " + ssAnd(rels) + " first seen" : "");
  const ranked = a => a.map((v, j) => [v, j]).sort((x, y) => y[0] - x[0]);
  if (!q.sh) lines.push(["", "no graded blocks"]);
  else {
    lines.push([ssPc(q.w), "spam" + (q.vb ? ", " + ssSize(ssSum(q.vb)) + perDay : "")]);
    if (q.size !== null) lines.push([ssSize(q.size), "of blocks" + perDay]);
  }
  if (S.haveCum) lines.push([ssSize(ssSum(q.cum)), "spam so far"]);
  if (q.sh) {
    lines.push(null);
    for (const [v, j] of ranked(q.sh)) {
      if (v >= 0.05) lines.push(j === k ? [ssPc(v), "not split by kind", "var(--ss-nosplit)"]
        : [ssPc(v), ssKindName(S.kinds[j]), S.colours.get(S.kinds[j])]);
    }
    if (lines[lines.length - 1]) lines.push(null);
    lines.push(q.z === null ? [fmt(q.n), "blocks"] : [ssPc(100 * q.z / q.n), "of " + fmt(q.n) + " blocks spam-free"]);
    if (q.full !== null) lines.push([ssPc(q.full), "average block fullness"]);
  }
  if (q.s) {
    lines.push(null);
    for (const [v, j] of ranked(q.s).slice(0, 3)) {
      const g = S.groups[j];
      if (v > 0) lines.push([ssPc(v), (g === "other" ? "other" : g) + " nodes", ssGroupColour(S.groups, g)]);
    }
    if (q.small) lines.push(["", "small sample" + (q.c === null ? "" : ": " + fmt(q.c) + " nodes")]);
  }
  return { head, lines };
}

function ssShow(i) {
  const S = SPAM_SERIES;
  i = clamp(i, 0, S.bars.length - 1);
  if (i === S.cursor) return;
  S.cursor = i;
  const q = S.bars[i], G = S.geo, tip = $("ssTip"), d = ssDetails(S, q), x0 = G.x0(q), x1 = G.x1(q);
  G.mark.setAttribute("x", x0);
  G.mark.setAttribute("width", x1 - x0);
  $("ssLive").textContent = d.head + ": " + d.lines.filter(Boolean).map(l => (l[0] + " " + l[1]).trim()).join(", ") + ".";
  tip.replaceChildren(el("div", { class: "h" }, d.head), ...d.lines.map(l => l === null ? el("hr")
    : el("div", null, l[2] ? ssChip(l[2]) : null, l[0] ? el("b", null, l[0]) : null, el("span", null, l[1]))));
  tip.hidden = false;
  tip.classList.remove("flat");
  tip.style.left = "0px";
  tip.style.width = "";
  // Beside the bar when either side has room. Otherwise as wide as the screen, above or below
  // the chart, so it never covers the day it describes.
  const r = $("ssChart").getBoundingClientRect(), w = tip.offsetWidth;
  let left = x1 + 10 + w <= G.W ? x1 + 10 : x0 - 10 - w, top;
  if (left >= 0) {
    top = clamp(Math.max(G.T, 8 - r.top), 0, Math.max(0, G.H - tip.offsetHeight));
  } else {
    const view = document.documentElement, wide = Math.min(view.clientWidth - 12, 480);
    left = clamp((x0 + x1 - wide) / 2, 6 - r.left, view.clientWidth - 6 - r.left - wide);
    tip.classList.add("flat");
    tip.style.width = wide + "px";
    const h = tip.offsetHeight + 4, above = r.top, below = view.clientHeight - r.bottom;
    // above: may slide down over the release names, but not over the bars, to stay on screen
    top = below >= h || (above + G.T < h && below > above) ? G.H + 4 : Math.min(G.T - h, Math.max(-h, 2 - above));
  }
  tip.style.left = left + "px";
  tip.style.top = top + "px";
}
function ssHide() {
  const S = SPAM_SERIES;
  $("ssTip").hidden = true;
  $("ssLive").textContent = "";
  if (!S || !S.geo) return;
  S.cursor = -1;
  S.geo.mark.setAttribute("width", 0);
}

function ssBind() {
  const host = $("ssHost"), chart = $("ssChart");
  if (host.dataset.ssBound) return;
  host.dataset.ssBound = "1";
  const ready = () => SPAM_SERIES && SPAM_SERIES.geo ? SPAM_SERIES : null;
  const pick = ev => {
    const S = ready();
    if (!S) return;
    const G = S.geo, x = ev.clientX - chart.getBoundingClientRect().left;
    if (x < G.ml || x >= G.ml + G.pw) ssHide();
    else ssShow(S.bars.findIndex(q => x < G.x1(q) || q === S.bars[S.bars.length - 1]));
  };
  chart.addEventListener("pointermove", pick);
  chart.addEventListener("pointerdown", pick);
  // a finger always "leaves" when it lifts; the box stays until the next tap elsewhere
  chart.addEventListener("pointerleave", ev => { if (ev.pointerType !== "touch") ssHide(); });
  document.addEventListener("pointerdown", ev => { if (!chart.contains(ev.target)) ssHide(); });
  host.addEventListener("blur", ssHide);
  host.addEventListener("keydown", ev => {
    const S = ready();
    if (!S || ev.altKey || ev.ctrlKey || ev.metaKey) return;
    if (ev.key === "Escape") { ssHide(); return; }
    const end = S.bars.length - 1, at = S.cursor, page = S.geo.size > 1 ? 4 : 7;
    const to = new Map([["ArrowLeft", at - 1], ["ArrowRight", at + 1], ["PageUp", at - page],
      ["PageDown", at + page], ["Home", 0], ["End", end]]).get(ev.key);
    if (to === undefined) return;
    ev.preventDefault();
    ssShow(at < 0 && ev.key !== "Home" ? end : to);
  });
  const onPick = (id, set) => $(id).addEventListener("click", ev => {
    const b = ev.target.closest("button");
    if (b) { set(b.dataset.v); drawSpamChart(); }
  });
  onPick("ssMode", v => { SS_VIEW.mode = v; });
  onPick("ssRange", v => { SS_VIEW.range = +v; });
  $("ssDaily").addEventListener("toggle", () => { if ($("ssDaily").open) ssDailyTable(); });
}

// ---- month by month, and the line under it ----
function ssMonths(S) {
  const graded = ssGraded(S, 0, S.days.length - 1), rate = (a, b) => b > 0 ? (a / b).toFixed(2) : DASH;
  $("ssMonths").hidden = !S.haveFees;
  if (S.haveFees) {
    const months = new Map();
    for (const x of graded) {
      const k = x.date.slice(0, 7);
      if (!months.has(k)) months.set(k, []);
      months.get(k).push(x);
    }
    const rows = [...months].map(([k, days]) => {
      const a = +days[0].date.slice(8), end = days[days.length - 1];
      const from = days[0] === S.first && a > 1 ? "from the " + a + (a % 10 === 1 && a !== 11 ? "st"
        : a % 10 === 2 && a !== 12 ? "nd" : a % 10 === 3 && a !== 13 ? "rd" : "th") : "";
      const open = end === S.last && ssIso(ssDay(end.date) + 1).slice(0, 7) === k ? "so far" : "";
      return { name: MONTHS[+k.slice(5) - 1] + " " + k.slice(0, 4), note: [from, open].filter(Boolean).join(", "), t: ssTotals(days) };
    });
    const max = Math.max(...rows.map(r => r.t.spam), 1);
    const row = ({ name, note, t }, all) => el("tr", { class: all ? "all" : "" },
      el("th", { scope: "row" }, name, note ? el("small", null, note) : null),
      el("td", { class: "n" }, ssSize(t.spam), all ? null
        : el("i", { class: "ss-mbar", style: "width:" + (100 * t.spam / max).toFixed(1) + "%", "aria-hidden": "true" })),
      ...[t.all > 0 ? ssPc(100 * t.spam / t.all) : DASH, t.f > 0 ? ssPc(100 * t.sf / t.f) : DASH,
        rate(t.sf, t.spam), rate(t.f - t.sf, t.all - t.spam)].map(v => el("td", { class: "n" }, v)));
    const head = (text, note) => el("th", { class: "n", scope: "col" }, text, note ? el("small", null, note) : null);
    $("ssMonthTable").replaceChildren(
      el("thead", null, el("tr", null, el("th", { scope: "col" }, "Month"), head("Spam on disk"),
        head("Share of block data"), head("Share of fees"), head("Spam pays", "sat per byte"), head("The rest pays", "sat per byte"))),
      el("tbody", null, ...rows.map(r => row(r)), row({ name: "Since the fork", t: ssTotals(graded) }, true)));
  }

  const text = [];
  if (S.half !== null) text.push("Half of all spam sits in " + ssPc(100 * S.half) + " of blocks.");
  // Bytes on disk against counted bytes, for kinds with at least 1% of all spam. The fake
  // multisig kinds are one method, so they are added up first.
  if (S.disk && graded.every(x => x.tv)) {
    const sums = new Map();
    S.kinds.forEach((g, j) => {
      if (g === "other" || g === "unknown") return;
      const k = g.startsWith("fake-multisig") ? "fake-multisig" : g, s = sums.get(k) || { k, disk: 0, v: 0 };
      s.disk += ssSum(graded.map(x => x.vb[j])); s.v += ssSum(graded.map(x => x.tv[j]));
      sums.set(k, s);
    });
    const spam = ssSum(S.last.cum);
    const by = [...sums.values()].filter(s => s.v > 0 && s.disk >= spam / 100)
      .map(s => ({ ...s, x: s.disk / s.v })).sort((a, b) => b.x - a.x);
    if (by.length && by[0].x >= 1.5) {
      const same = by.filter(s => s.x < 1.1).sort((a, b) => b.disk - a.disk)[0];
      text.push(ssKindName(by[0].k) + " takes " + by[0].x.toFixed(1) + " times its counted size on disk" +
        (same ? ", " + ssKindName(same.k).toLowerCase() + " about the same as counted" : "") + ".");
    }
  }
  $("ssFacts").textContent = text.join(" ");
}

// ---- the folds ----
function ssPoolTable(S) {
  const P = S.pools;
  $("ssPools").hidden = !P;
  if (!P) return;
  $("ssPoolNote").textContent = "Blocks from " + ssDate(P.start) + " to " + ssDate(P.end) + ". With DATUM a miner's own node can " +
    "pick the transactions, so those blocks are counted apart: the pool usually did not choose what went in them. " +
    "A pool that runs its own gateway can look the same from outside, so the split is not exact. " +
    "Percentages are of block data, in bytes on disk.";
  const total = ssSum([...P.list, P.rest].map(r => r.spam));
  const part = p => p.n ? [p.size > 0 ? ssPc(100 * p.spam / p.size) : DASH, el("small", null, fmt(p.n) + (p.n === 1 ? " block" : " blocks"))] : [DASH];
  const row = (r, name, note) => el("tr", null, el("th", { scope: "row" }, name, note ? el("small", null, note) : null),
    el("td", { class: "n" }, fmt(r.n)), el("td", { class: "n" }, total > 0 ? ssPc(100 * r.spam / total) : DASH),
    el("td", { class: "n" }, ...part(r.own)), el("td", { class: "n" }, ...part(r.via)));
  $("ssPoolTable").replaceChildren(
    el("thead", null, el("tr", null, el("th", { scope: "col" }, "Pool"), ...["Blocks", "Share of all spam",
      "Spam in blocks the pool built", "Spam in blocks its miners built"].map(t => el("th", { class: "n", scope: "col" }, t)))),
    el("tbody", null, ...P.list.map(r => r.name === "DATUM miners" ? row(r, r.name, "pool unknown") : row(r, r.name)),
      row(P.rest, "Everyone else", "solo miners and small pools")));
}

// All spam comes from the published release averages; the kinds are worked out from the days,
// which needs each day's block size.
function ssEraTable(S) {
  $("ssEras").hidden = !S.eras.length;
  const one = v => v === null ? DASH : v.toFixed(1) + "%";
  const head = e => {
    const n = e.b - e.a + 1;
    return el("th", { class: "n", scope: "col" }, e.name[0].toUpperCase() + e.name.slice(1),
      el("small", null, ssDate(S.days[e.a].date) + " to " + ssDate(S.days[e.b].date)),
      el("small", { class: n < 7 ? "ss-flag" : "" }, n + (n === 1 ? " day" : " days") + (n < 7 ? ", too short to judge" : "")));
  };
  const row = (name, f, cls) => el("tr", { class: cls || "" }, el("th", { scope: "row" }, name),
    ...S.eras.map(e => el("td", { class: "n" }, f(e))));
  $("ssEraTable").replaceChildren(
    el("thead", null, el("tr", null, el("th", { scope: "col" }, "% of block weight"), ...S.eras.map(head))),
    el("tbody", null, row("All spam", e => one(e.w), "all"),
      ...(S.haveB ? S.kinds : []).map((g, j) => row(ssKindName(g),
        e => one(ssAvg(S, ssGraded(S, e.a, e.b).filter(x => x.t), x => x.t[j])))),
      row("All spam, every block counted equally", e => one(e.m)),
      row("Blocks", e => fmt(e.n))));
}

function ssDailyTable() {
  const S = SPAM_SERIES;
  if (!S || !S.haveChart) return;
  const one = v => v === null ? DASH : v.toFixed(1) + "%";
  const cols = [["Spam", x => one(x.w)]];
  if (S.haveCum) cols.push(["Spam size", x => x.vb ? ssSize(ssSum(x.vb)) : DASH], ["Spam so far", x => ssSize(ssSum(x.cum))]);
  if (S.haveFees) cols.push(["Spam fees", x => one(x.f ? 100 * x.sf / x.f : null)]);
  if (S.haveB) cols.push(["Block size", x => x.size === null ? DASH : ssSize(x.size)], ["Block fullness", x => one(x.b && x.b / x.n / 1e4)]);
  cols.push(["Blocks", x => fmt(x.n)]);
  if (S.last.z !== null) cols.push(["Spam-free blocks", x => one(x.z === null ? null : 100 * x.z / x.n)]);
  if (S.last.h !== null) cols.push(["Mostly spam blocks", x => one(x.h === null ? null : 100 * x.h / x.n)]);
  S.kinds.forEach((g, j) => cols.push([ssKindName(g), x => one(x.t && x.t[j])]));
  if (S.groups.length) cols.push(["Nodes", x => x.c === null ? DASH : fmt(x.c)]);
  S.groups.forEach((g, j) => cols.push([ssGroupName(g) + " nodes", x => one(x.s && x.s[j])]));
  $("ssDayTable").replaceChildren(
    el("thead", null, el("tr", null, el("th", { scope: "col" }, "Day (UTC)"),
      ...cols.map(c => el("th", { class: "n", scope: "col" }, c[0])))),
    el("tbody", null, ...[...S.days].reverse().map(x => el("tr", null, el("th", { scope: "row" }, x.date),
      ...cols.map(c => el("td", { class: "n" }, c[1](x)))))));
}

function ssHowTo(S) {
  const full = x => dayLabelFull(new Date(x.date + "T00:00:00Z"));
  $("ssHowSize").textContent = (S.disk
    ? "Sizes are real bytes, what a full node stores on disk. The daily percentages are of block weight instead, which " +
      "counts witness data at a quarter of its bytes. Spam is mostly witness data, so its share of the disk is higher."
    : "Sizes are virtual: block weight divided by 4, which counts witness data at a quarter of its " +
      "real bytes. Spam is mostly witness data, so it takes up more room than this on a node's disk.") + (S.haveCum ? " The total starts on " +
    full(S.first) + ", the first graded day" + (S.firstPartial ? " (part of a day)" : "") +
    ", not at the start of the chain." : "");
  let fees = "";
  if (S.haveFees) {
    const t = ssTotals(ssGraded(S, 0, S.days.length - 1));
    if (t.sf > 0 && t.spam > 0 && t.vspam > 0 && t.all > t.spam && t.vall > t.vspam && t.f > t.sf) {
      const a = t.sf / t.vspam, b = (t.f - t.sf) / (t.vall - t.vspam);
      fees = "Fees are what transactions paid, without the block reward. Part of the gap in fees per byte is the " +
        "witness discount, because fees are bid on counted (virtual) bytes. Per counted byte, spam paid " + a.toFixed(2) +
        " sat and everything else " + b.toFixed(2) + (a < b / 2 ? ", so spam pays less than half even on counted size."
          : a < b * 0.95 ? ", so spam pays less even on counted size." : ".");
    }
  }
  $("ssHowFees").textContent = fees;
  $("ssHowNodes").textContent = !S.groups.length ? "" : (S.switchIdx > 0
    ? "From " + full(S.days[S.switchIdx]) + " the node versions count every BLAKE2b node answering, pruned " +
      "nodes included. Before that they count only the nodes the seeder rated good. A small step on that " +
      "day is the change of measurement, not nodes upgrading."
    : S.recent ? "The node versions count every BLAKE2b node answering, pruned nodes included."
    : "The node versions count the nodes the seeder rates good, which leaves out pruned nodes.") +
    (S.days.some(x => x.small) ? " The fainter days at the start are a small sample of nodes." : "");
}

// The 24 h figure is "24 h to the newest graded block", so it comes with that block's time, and
// a newest block older than 6 h is said first.
function ssSource(S) {
  const link = (href, text) => el("a", { href, rel: "noopener noreferrer" }, text);
  const p = $("ssSource"), at = S.btime === null ? null : utcLabel(S.btime);
  p.replaceChildren();
  if (at && Date.now() / 1000 - S.btime > 6 * 3600) p.append(el("strong", null, "Block data last updated " + at + ". "));
  p.append("Spam grades: ", link("https://cesspool.lol/", "cesspool.lol"));
  if (S.grader) p.append(", grader " + S.grader);
  if (S.height !== null) {
    const h = Math.floor(S.height);
    p.append(", newest graded block ", link("https://cesspool.lol/block/" + h + "/", "#" + fmt(h)), at ? " (" + at + ")" : "");
  }
  p.append(". " + (S.last24 === null || at === null ? "No block data for the last 24 hours."
    : "In the 24 hours to that block, " + ssPc(100 * S.last24) + " of block weight was spam.") +
    " Node versions: this census.");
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
        // only while those days are still on the chart
        (mixPts[0].ts < Date.UTC(2026, 10, 16) / 1000 ? " The dips on 13 to 15 Nov are the seeder " +
          "struggling to reach Tor nodes, not nodes leaving." : "") +
        (mixPts[0].ts < Date.UTC(2026, 10, 28) / 1000 ? " The I2P fall from 17 Nov follows a " +
          "StartOS Knots update that stopped giving nodes an I2P address by default. Most of " +
          "those nodes have probably not left." : "") +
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
