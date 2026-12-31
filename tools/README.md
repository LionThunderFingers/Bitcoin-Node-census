# Census pipeline

Hourly census of the reachable post-fork network, published to
https://lionthunderfingers.github.io/Bitcoin-Node-census/ from the seed host. The scripts and
systemd units here are what runs there. They are installed by hand and are never executed from a
clone of this repo, so a push here cannot change what runs on the host.

- `seed-census` reads the seeder's `dnsseed.dump` and appends one JSON line to `census.jsonl`:
  version mix, height spread, `networks` (tor/i2p/ipv4/ipv6), `storage_archival` /
  `storage_pruned` / `storage_other` and `versions_storage` (that same split per user agent).
  The storage split covers nodes that completed a handshake in the last 83 minutes, so it sums to
  `b2b_polled_recently`, and `versions_storage` summed over all user agents equals it bucket by
  bucket. It deliberately does not use the seeder's "good" flag, which excludes pruned nodes.
  It also emits `b2b_answered_1d` / `_7d` / `_30d`: fork addresses whose last successful
  handshake is under 1 / 7 / 30 days old, cumulative, so
  `b2b_polled_recently <= _1d <= _7d <= _30d <= b2b`. Those exist because the page published
  `b2b_polled_recently / b2b` as a polling rate and it is not one: `b2b` is every fork
  ADDRESS the seeder has ever completed a handshake with, and the seeder re-checks all of
  them every 15 minutes, so the remainder are addresses that no longer answer, not addresses
  left unpolled. `seed-census --self-test` checks those invariants against a fixture dump.
- `cesspool-fetch` (separate, unprivileged) downloads cesspool.lol's per-block grade files
  (`/api/v1/tip.json`, `/api/v1/blocks/<n>.json`) into `/var/lib/census-cesspool/`. It runs as
  system user `census-fetch`, which cannot read the deploy key, `/etc/default/seed-publish` or the
  site clone. Per block it keeps only `height`, `hash`, `time`, `sewage_share`, `weight`, and when
  valid the kind maps, `size`, `fees`, `sewage_fees`, `pool` and `datum_miner`. The only text cached is
  `grader_version` and the `pool` name, both pattern-checked. Hourly = 2 requests; a full re-read happens when
  `grader_version` changes and every 24 h, at 2.5 s spacing, all downloads finish before any file is written. On any failure it
  exits 1 and leaves the cache untouched, and `seed-publish` just keeps the previous output.
  `cesspool-fetch --self-test` runs its checks (no network).
- `knots-tags-fetch` (separate, unprivileged) downloads the RELEASE TAG NAMES of BOTH Knots
  repositories -- github.com/bitcoinknots/bitcoin and github.com/knots-dev/bitcoin -- and
  writes their UNION to `/var/lib/census-knots-tags/tags.json` (`$KNOTS_TAGS_CACHE`). Both are
  needed: the release engineer cut the 29.4.3 release candidates in `knots-dev/bitcoin` and
  they exist nowhere else (`bitcoinknots/bitcoin` has the 29.4.3 final and no rc tag for it),
  so a bitcoinknots-only list would have classed 29.4.3rc1..rc5 -- real builds, up to 44 nodes
  at once -- as unrecognised versions. A tag in either repository counts. The cache keeps a
  per-repository `sources` map for auditing; `tags` is the union and is the only field
  anything reads. It runs as system user `census-tags`, which cannot read the deploy key,
  `/etc/default/seed-publish`, the site clone or the cesspool cache. Only names matching
  `^v<1-3>.<1-3>[.<1-3>].knots<8 digits>[rc<1-2>]$` are kept; no other text from the API
  reaches the cache, and that strictness also drops knots-dev's `.lts` tags, which no node
  ever reports in a user agent. Unauthenticated, 4 requests an hour, paginated by
  `Link: rel=next` (GitHub answers with the numeric-id path form, which the URL guard allows;
  a page walk may not cross from one repository to the other). It is all-or-nothing: if
  EITHER repository fails, or yields no valid tag, it exits 1 and leaves the cache untouched.
  Same for the case where the fetched union is MISSING a tag the cache already holds -- the
  list must never shrink, because un-verifying a release that was real yesterday does the same
  damage as inventing one. The error names every vanished tag, so a pulled tag is diagnosable
  from `journalctl` alone. A tag MOVING between the two repositories is not a shrink.
  `knots-tags-fetch --self-test` runs its checks (no network).
  `knots-tags.default.json` is the committed fallback with the same shape. `policy_model`
  UNIONS the cache with it, so a host whose fetcher has never run still recognises every
  release that existed at deploy time.

  Why it exists: an official-SHAPED user agent is not proof of an official build. One node
  advertising `/Satoshi:29.5.2/Knots:20260508/`, a version Knots has never released, was
  classified ENFORCING, given a row in `releases.json`, and given a release marker, a version
  band and a spam era in `spam-share.json` -- and every hourly publish recreated all of it
  after the rows were deleted by hand. `policy_model.classify_enforcing` now requires the
  version and knots date to match a real tag; `gen_releases.py` emits no row for an
  official-shaped user agent that matches none (per row, never out of a denominator, so no
  other release's share moves) and flags the rest with `knots_release`; `gen_spam_share.py`
  verifies release markers and sends unverified official-shaped builds to "other";
  `gen_policy_history.py` buckets them as "pre". A renamed fork (`/OracleKnots:...`,
  `/GrayersDad:...`) is NOT official-shaped and is unaffected -- it never claimed to be a
  release. seed-census is deliberately NOT filtered: `census.jsonl` keeps every raw user
  agent, so the whole history is rescored, not rewritten, on the next publish.

  **When a tag appeared (`first_seen`).** A tag existing is not enough. Knots keeps one knots
  date across a point series (29.5 and 29.5.1 are both `knots20260508`), and a fork already
  broadcasts `/Satoshi:29.5.2/Knots:20260508/`; if a real `v29.5.2.knots20260508` is tagged,
  the hourly rebuild would otherwise verify that fork over its WHOLE past. So the cache carries
  an additive `"first_seen": {tag: unix}` map, and a user agent verifies in a sample only when
  the sample's ts is at or after its tag's first_seen. Fetcher rules: a cached tag keeps its
  value exactly; a new tag gets the run's time; a cache written before the map existed has
  all its tags set to 0 ("trusted for all history") on the first run, which is how the live
  cache migrates. `policy_model` takes the MIN over sources and gives every tag in
  `knots-tags.default.json` 0, so only add a tag there that is already historic (or give that
  file its own `first_seen` entry, which `policy_model` honours and old code ignores). Every
  history rebuild passes the sample's ts: `gen_releases.py` (a row cannot start, peak or cross
  a threshold before T), `gen_spam_share.py` (each day is scored at the ts of the sample its
  counts come from), `gen_policy_history.py`, and `seed-publish`'s `data.json` and
  `history.json`. `knots-releases.json` publishes the same map; `census.js` scores the shown
  sample with `data.json`'s ts and falls back to existence-only when the map is absent.

  **Nodes that wore a version before it was released.** From first_seen on, the fork's string
  verifies, so `seed-census` also remembers addresses. `/var/lib/dnsseed/census-prerelease-marks.tsv`
  (`$CENSUS_MARKS`, root, mode 0600) holds one `address <tab> version <tab> time` line per BLAKE2b
  node seen with an official-shaped version that had no tag (extra segments and comments
  ignored, 29.5 = 29.5.0). A mark is for good, and only for that address with that version. The
  file is private: never commit or publish it. Only counts leave the host, as the
  `*_prerelease` fields below, and every generator and `census.js` subtract them.
  - *When a node is marked.* Only if its last handshake is at or before the cache's `fetched`
    time and that list lacks the tag. So a stale cache cannot mark someone who upgraded to a
    genuine release after the last download; those wait, with a warning. No usable cache means
    no new marks. `seed-census.service` pulls in `knots-tags-fetch.service` first so the list
    is normally minutes old. The committed fallback list proves nothing here (it is as old as
    the deploy) but a tag in it does stop marking.
  - *Removing a wrong mark.* Every new mark is logged with its version and count
    (`journalctl -u seed-census`). Delete the line, or all of a version:
    `sed -i '/\tv29.5.2.knots20260508\t/d' /var/lib/dnsseed/census-prerelease-marks.tsv`.
    Versions are always three-component there. Do it once the tag is in the cache, or the node
    is marked again. Samples already written keep their counts. The likely cause is a release
    tagged somewhere the fetcher does not look, or someone building a release before its tag.
  - *Damaged or missing file.* The census still runs and warns. A damaged file is copied to
    `*.corrupt-<ts>` and the lines that parse stay in use; the warning repeats until the copy is
    moved away. Back the file up: marks for a version that is already out cannot be rebuilt.
  - *Limits.* A fake node that first appears, or changes address or port, after the real tag
    exists cannot be told apart by its string. Nor can one that only appeared after the last
    tag download before the release. Self-builders who ran a version before its tag are
    undercounted, by choice.
- `gen_switched_nodes.py` counts node addresses that switched between SHA256 and BLAKE2b, from
  the private daily dumps in `/var/lib/seed-archive/dumps`. `seed-switched.timer` runs it once a
  day (00:50 UTC, after `seed-archive`); the hourly publish only validates and copies the result.
  - *Definition.* A check is a handshake newer than the last one known for that address, at most
    one per dump; a repeated old record is not a check. Switched = the first check on record was
    on one chain and the latest 3 or more in a row are on the other. An address that changed 3 or
    more times needs 14 in a row. All other addresses seen on both chains are published as
    `unconfirmed` or `back_and_forth`.
  - *Files*, in `/var/lib/seed-switched` (root, 0700): `state.tsv` holds **node addresses, never
    commit or publish it**; `switched-nodes.json` holds counts only. Deleting `state.tsv` is safe:
    the next run rebuilds it from the archives with the same result. A changed or late archive
    triggers the same rebuild, unless older archives have been deleted by then.
  - *Failures.* A missing day is skipped and counted in `days_missing`; so is a corrupt archive,
    until it is replaced. If the job fails, the last good result stays published and the panel
    shows its date. Check `journalctl -u seed-switched`.
- `rejected-fetch.py` (separate, unprivileged, user `census-fetch`) finds the blocks nodes rejected.
  `rejected-fetch.timer` runs it at :12 every hour; the publish after it only validates and copies
  the result.
  - *Source.* `/api/v1/chain-tips` of mempool.guide and mempool.kilombino.com. Nothing else they
    say is trusted: block headers, blocks and spent transactions are fetched raw and must hash to
    what was asked for. Only mempool.kilombino.com hands out raw rejected blocks, so while it is
    down new ones wait.
  - *Paused.* mempool.guide is not asked since 2026-12-30 (`PAUSED` in the script): it stopped
    answering on 2026-12-27 and now redirects, and its operator revoked his key as compromised. With one site left, a block whose
    violation we can't find waits. To resume, set `PAUSED = frozenset()`.
  - *Trust.* Published if both sites call the hash invalid, or one does and we found the violation.
    Never if a site that is up has it on its active chain. Everything else waits in `state.json` and
    is logged. Of an invalid branch longer than one block, only blocks with a violation we found.
  - *Files*, in `/var/lib/census-rejected`: `state.json` (nothing private) and
    `rejected-blocks.json`. A damaged state is rebuilt from the last result.
  - *Limits.* Per run 1200 requests, 10 minutes and 8 new blocks; the rest waits for the next run. An
    unexplained block is retried 6 times hourly, then daily, 30 times in all.
  - *Failures.* With both sites down nothing changes, the exit code is 0 and the page warns once
    `checked_ts` is over 6 hours old. A site whose tip has not moved for 6 hours is ignored. Check
    `journalctl -u rejected-fetch`.
  - *Editing by hand.* `seed-publish` merges the result into the published file: blocks, reason
    texts and marks already there win, so an edit pushed to the repo stays. To remove a block, take
    it out of the published file and out of `state.json` and `rejected-blocks.json` on the host.
  - *early_txids.* A maturity block lists its early spends: first from coinbases already looked up,
    then the parent of every other transaction's first input (CHUNK at a time, within the run's
    cap, carried on over runs in `state.json` "early"; 30 runs without progress and it stops).
    `early_txids_complete` turns true when that pass is through. Blocks published before that get
    both once with `rejected-fetch.py --dir /var/lib/census-rejected --backfill-txids` (timer
    stopped, as `census-fetch`): one raw block each, a short scan only if nothing known matches,
    then the same pass; what is left the hourly run carries on. Safe to run again; it never
    changes another field. The list is the first 100 in block order of all early spends found (the state keeps them all
    while checking), so it does not depend on the order they were found in. The merge lets a list
    be added or grow, a full list of 100 replace another, and complete go false to true.
  - If the publish says "rejected-blocks.json generation failed", the reason is printed by
    `rejected-fetch.py --check /var/lib/census-rejected/rejected-blocks.json /var/lib/census-site/rejected-blocks.json`.
- `seed-stable.py` lists consistently reachable nodes (`stable-nodes.json`).
- `seed-publish` turns the newest census line and the whole series into `data.json`, `history.json`,
  `policy-history.json`, `releases.json`, `spam-share.json`, `knots-releases.json`, `seeds.txt` and
  `stable-nodes.json`, and pushes them with a repo-scoped deploy key. `knots-releases.json` is the
  effective release-tag list this publish classified against (cache UNION committed fallback),
  published so `census.js` reaches the same verdict about a user agent instead of trusting its
  shape; it is optional, and the page falls back to its old behaviour when it is absent. `spam-share.json` comes from `gen_spam_share.py`, which
  reads the cesspool cache (`CESSPOOL_CACHE`, default `/var/lib/census-cesspool`, read-only),
  `census.jsonl` and the `releases.json` generated just before it. It never fails the publish: a generator failure keeps the previous file; a
  missing or unreadable cache (no readable `state.json`) keeps the previous file, or on the very
  first publish writes one with `days: []`; a stale but present cache regenerates from the stale
  data (the panel shows its latest block).
- `policy_model.py`, `gen_releases.py`, `gen_policy_history.py`, `gen_spam_share.py` are the shared Python that
  `seed-publish` imports (`seed-publish --self-test` runs their checks, and also
  `seed-census --self-test` — it resolves `seed-census` on `PATH`, or `SEED_CENSUS=/path/to/it`).
- `data.json` additions: `versions_storage` (canonicalized), `policy` (`{id,name,short}` of the
  epoch in force) and `next_policy` (the same plus `activation`, `end` and its own
  `enforcing_versions`, or `null` once the last epoch has activated). The page titles its
  activation section from them; nothing existing changed meaning.
- `../policies.json` is data, not code: the ordered policy epochs. A malformed file aborts the whole
  publish, so validate it first with `python3 policy_model.py --self-test` and `parse_policies`.

The systemd drop-ins point both services at the seeder dump (`/var/lib/lionseed/lionseed.dump`).
Files must keep LF line endings (`.gitattributes` enforces it); CRLF breaks them on Linux.

## Install

```
install -m 0755 tools/seed-census         /usr/local/bin/seed-census
install -m 0755 tools/seed-stable.py      /usr/local/bin/seed-stable
install -m 0755 tools/seed-publish        /usr/local/bin/seed-publish
install -d -m 0755 /usr/local/lib/census-tools
install -m 0755 tools/policy_model.py tools/gen_releases.py tools/gen_policy_history.py tools/gen_spam_share.py tools/gen_switched_nodes.py tools/rejected-fetch.py /usr/local/lib/census-tools/
# NOT optional: policy_model refuses to classify anything without a tag list, so a deploy
# that forgets this file fails closed (the publish aborts) rather than trusting user agents.
install -m 0644 tools/knots-tags.default.json /usr/local/lib/census-tools/
install -m 0600 tools/seed-publish.default.example /etc/default/seed-publish   # then edit
cp -r tools/systemd/* /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now seed-census.timer seed-publish.timer seed-switched.timer
systemctl start seed-switched   # first run reads every archive, then check `journalctl -u seed-switched`
```

The cesspool fetcher is installed separately:

```
useradd --system --no-create-home --shell /usr/sbin/nologin census-fetch
install -m 0755 tools/cesspool-fetch.py /usr/local/bin/cesspool-fetch
cp tools/systemd/cesspool-fetch.{service,timer} /etc/systemd/system/
systemctl daemon-reload && systemctl start cesspool-fetch   # once, then check `journalctl -u cesspool-fetch` and /var/lib/census-cesspool
systemctl enable --now cesspool-fetch.timer
```

Run the fetcher once and check its output before installing the new `seed-publish`; otherwise the first publish commits `days: []` to the public file.

The rejected-blocks fetcher uses the same user. It must start from the published file, or it would
have to work out every old block again:

```
install -m 0755 tools/rejected-fetch.py /usr/local/lib/census-tools/rejected-fetch.py
cp tools/systemd/rejected-fetch.{service,timer} /etc/systemd/system/
install -d -o census-fetch -g census-fetch -m 0755 /var/lib/census-rejected
install -o census-fetch -g census-fetch -m 0644 /var/lib/census-site/rejected-blocks.json /var/lib/census-rejected/
systemctl daemon-reload
systemctl start rejected-fetch   # once
journalctl -u rejected-fetch -n 20 --no-pager   # must end with a line like "35 rejected blocks, 0 waiting, ..."
systemctl enable --now rejected-fetch.timer
```

The Knots tag fetcher is installed the same way, under its own user:

```
useradd --system --no-create-home --shell /usr/sbin/nologin census-tags
install -m 0755 tools/knots-tags-fetch.py /usr/local/bin/knots-tags-fetch
cp tools/systemd/knots-tags-fetch.{service,timer} /etc/systemd/system/
systemctl daemon-reload && systemctl start knots-tags-fetch   # once, then check `journalctl -u knots-tags-fetch` and /var/lib/census-knots-tags/tags.json
# the cache must list BOTH repositories under "sources"; a missing one means that fetch failed
jq -r '.sources | to_entries[] | "\(.key) \(.value | length)"' /var/lib/census-knots-tags/tags.json
systemctl enable --now knots-tags-fetch.timer
```

It is not required for the publish to work -- the committed
`/usr/local/lib/census-tools/knots-tags.default.json` is enough until Knots cuts a new
release -- but without it a release published after this deploy would be classified as an
unrecognised version until the fallback file is updated by hand.

## Published fields added by the page restructure

Everything in this section is **additive**. No existing field or file was renamed, removed
or given a new meaning, because xbtstats.com consumes these files. Fields named `*_recent`
are measured over the **recently-polled set** (`b2b_polled_recently`: fork nodes that
completed a handshake inside `POLL_FRESH_SECONDS`, archival and pruned together), not over
the seeder's narrower rated-good set that `networks`, `heights` and `heights_by_version`
have always used. Both sets are published side by side; consumers can keep reading either.

`census.jsonl` and `data.json`, from `seed-census`:

| field | meaning |
| --- | --- |
| `networks_recent` | `{tor,i2p,ipv4,ipv6}` over the polled set. Sums to `b2b_polled_recently`. |
| `heights_recent` | `{tip,near,day,behind}` over the polled set, same bucket boundaries and same `max_height` reference as `h_*`. Sums to `b2b_polled_recently`. |
| `heights_by_version_recent` | the same four buckets per user agent. Each bucket sums across user agents to `heights_recent`. |
| `uptime7d_recent` | `{p99,p90,p50,low}` over the polled set, from the dump's `%(7d)` column (`$7`): at least 99%, 90 to 99, 50 to 90, under 50. Sums to `b2b_polled_recently`. Not `%(30d)`: that column is depressed for the whole population at once by seeder restarts and by the rule that time before an address was first known counts as downtime, so on live data no node reaches 99% and the bands carry no signal. |
| `answered_recent_all` | rows of **any** chain whose `lastSuccess` is inside the same freshness window. Still published, but the page no longer divides by it. |
| `answered_1d_all` | rows of any chain whose `lastSuccess` is inside 24 hours. The denominator for the page's "BLAKE2b share of what answered" tile, paired with `b2b_answered_1d` so numerator and denominator share a window. |
| `answered_30d_all` | rows of any chain whose `lastSuccess` is inside 30 days. |
| `versions_prerelease`, `versions_storage_prerelease`, `heights_by_version_prerelease`, `heights_by_version_recent_prerelease` | how many of the nodes in the map of the same name wore that version before it was released. Same shape and keys, only user agents with such a node. The maps themselves still count everyone: subtract to get the real release. Absent means not checked. |

`max_height` is deliberately **not** recomputed over the polled set. It is an existing
published field, `seed-publish` picks the in-force policy epoch from it, and the robust-tip
rule (median, discard more than 1008 above, highest remaining) is only robust because it
runs over a vetted set. Pruned nodes report a real tip in the dump's `blocks` column, so
including them in the buckets costs nothing and changing the reference would gain nothing.

`data.json`, from `seed-publish`:

| field | meaning |
| --- | --- |
| `heights_by_enforcement_recent` | `heights_by_version_recent` split into `enforcing` / `not_enforcing` by the same tag-verified classification as `heights_by_enforcement`. |

`history.json` points, from `seed-publish`:

| field | meaning |
| --- | --- |
| `b2b_polled_recently` | the polled-set count at that sample, when the sample published one. |
| `nodes` | the series the page plots: `b2b_polled_recently`, falling back to `b2b_reachable`. |
| `nodes_basis` | `"recent"` or `"reachable"`, so a consumer can see where the basis changed. |
| `net_good` | `{tor,i2p,ipv4,ipv6}` over the rated-good set (from `networks`); omitted when the sample has none. Sums to `b2b_reachable`. |
| `net_recent` | the same four keys over the polled set (from `networks_recent`); omitted when the sample has none. Sums to `b2b_polled_recently`. |
| `crawler_change` | `true` on the one sample where `total` more than tripled against the previous sample, i.e. the crawler was replaced or restarted from an empty address table. Absent otherwise. |
| `storage` | `{archival,pruned,other}` at that sample; omitted when absent. Always on the polled basis -- the seeder never rates a pruned node good, so this split has never had a narrower one. |

`policy-history.json` points, from `gen_policy_history.py`:

| field | meaning |
| --- | --- |
| `buckets_recent` | the policy buckets over the polled set, from `versions_storage`; omitted when the sample has no usable storage split. |
| `total_recent` | what `buckets_recent` sums to. |
| `basis` | `"storage"` when `buckets_recent` is present, else `"versions"`. Always present. |

`buckets` and `b2b_reachable` keep their rated-good meaning. Switching them would have
changed a published field's meaning, which the downstream contract forbids.

`releases.json` rows, from `gen_releases.py`:

| field | meaning |
| --- | --- |
| `days_to_25`, `days_to_50`, `days_to_75` | days from `first_ts` to the first sample at which the release held that share of the population, to one decimal; `null` if it never did. Samples below the 50-node floor are not eligible. |
| `days_to_basis` | `"storage"`, `"versions"` or `"mixed"` -- which population the thresholds were measured over. |

`spam-share.json` day rows, from `gen_spam_share.py`:

| field | meaning |
| --- | --- |
| `s2` | the version-band shares for that day over the polled set, same band order as `s`; omitted when the day has no `versions_storage`. |
| `c2` | the node count `s2` was measured over. |
| `b` | total size of the day's blocks in virtual bytes (summed weight / 4, rounded half up); omitted when the day has no blocks. |
| `z` | how many of the day's blocks have a sewage share of exactly 0; omitted when the day has no blocks. |
| `rb` | total size of the day's blocks in real bytes, as stored on disk; omitted unless every block has cesspool's `size` and `sewage_size_by_kind`. |
| `rt` | each spam kind's real bytes, same order as `types`; present exactly when `rb` is. |
| `f` | transaction fees of the day's blocks in sats, without the block reward; omitted unless every block has cesspool's `fees` and `sewage_fees`. |
| `sf` | the part of `f` paid by spam; present exactly when `f` is. |
| `h` | how many of the day's blocks have a sewage share above 0.5, so more than half spam; omitted when the day has no blocks. |

and at the top level `new_kinds`, `[{kind, first, share}]`: spam kinds at 0.5% of a day's block weight
or more within the last 14 complete days (`NEW_KIND_DAYS`) and never above 0.05% before that. It is
worked out from every kind, because `types` folds the small ones into `other`. Omitted when there is
no kind data; `census.js` then falls back to its own 7-day check over `types`.

Also at the top level: `half`, `{blocks, of}`, the fewest blocks that hold half of all spam bytes; and
`pools`, spam per pool over the last 30 complete days (`POOL_DAYS`), with the blocks a pool built (`own`)
apart from those its miners built with their own DATUM gateways (`via`). Pool names are self-chosen
tags, so only those with 40 blocks (`POOL_MIN_BLOCKS`) and 1% of the window are published. Either is
omitted when a block lacks the data, and the page then hides that part.

`s` and `c` are unchanged and still over the rated-good set.

`switched-nodes.json` (a new file, optional), from `gen_switched_nodes.py` via `seed-publish`:

| field | meaning |
| --- | --- |
| `as_of`, `first_day`, `last_day` | newest handshake read (unix seconds), first and last daily dump. |
| `days_read`, `days_missing` | dumps used, and days in that span without a readable one. |
| `confirm_checks` | checks in a row on the new chain before a switch counts. |
| `to_blake2b`, `to_sha256` | `count`; `answering_1d`, those with a handshake in the 24 hours before `as_of`; `networks`, `{tor,i2p,ipv4,ipv6}`, sums to `count`. |
| `net_to_blake2b` | `to_blake2b.count - to_sha256.count`. Can be negative. |
| `unconfirmed` | per direction, addresses that changed but have too few checks since. Not in `count`. |
| `back_and_forth` | addresses that answered on both chains and are in neither of the above. |
| `first_seen_on` | every address that ever answered, by the chain of its first check. |
| `series` | one point per day: running totals of today's `count`, each switch on the day of its first check on the new chain. Rewritten daily, not a log of past publishes. |

`rejected-blocks.json` (optional), from `rejected-fetch.py` via `seed-publish`. Was edited by hand
until 2026-12-20. Added since: the reason id `unknown`, and blocks without `reward_sats` while the reward is not known. The full
field list is in the main README.

One behaviour change worth flagging to consumers, because it is a fix rather than an
addition: `gen_spam_share.ua_group()` now tag-verifies **every** user agent, not only those
already in the official shape. A renamed fork such as `/OracleKnots:29.5.1/...` used to fall
through to a bare version-token search and land inside the real `29.5.1` band; it is now
counted in `other`, where it belongs. Historical `s` values for a band can therefore differ
slightly from what was published before this deploy.

### Both populations, not one spliced series

`history.json` publishes `net_good` and `net_recent` side by side rather than one
pre-chosen series, and the node counts are already both there as `b2b_reachable` and
`b2b_polled_recently`. The page needs both because it draws exactly ONE population across a
whole chart and only switches to the wider one once that one has at least a week of its own
samples (168 hourly, or 7 daily for the spam band). A series spliced here would hand the
page a step it cannot undo.

This matters in practice: at the time of writing, `networks_recent` existed on a single
sample, and a chart that preferred it per point drew fifty days of rated-good data followed
by one point on the wider basis -- a vertical cliff at the right-hand edge that looked like
Tor losing eleven points of share in an hour. `nodes` / `nodes_basis` remain published as a
convenience ("the best count available at this sample") for readers who want one number per
point, but the page does not use them to choose a basis.

### Why the share tile divides by the 24-hour band

LionSeed re-checks fork nodes every 15 minutes and everything else once a day
(`nonfork_retry_hours`, default 24). Inside 24 hours every reachable node of either kind
has been tried once, so `b2b_answered_1d / answered_1d_all` measures the network. Inside
the 83-minute freshness window only the fork nodes have been tried, so that ratio measures
the crawl schedule: two dumps taken an hour apart gave 47% and 73% with the fork count
unchanged. On the same two dumps the 24-hour ratio read **5.3% and 5.3%**.

Both windows stay published. The additive-only contract means `answered_recent_all` keeps
its name and meaning; the page simply stopped showing it.
