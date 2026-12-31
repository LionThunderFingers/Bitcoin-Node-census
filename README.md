# Bitcoin Node Census

An hourly count of the reachable BLAKE2b (service bit 28) Bitcoin nodes, taken by crawling the network from one independent DNS seed, `seed.thelionpool.org`. Every hour the seed host writes a new sample, turns it into the JSON and text files in this repository and pushes them here. The page at https://lionthunderfingers.github.io/Bitcoin-Node-census/ reads the same files. The seeder that does the crawling is https://github.com/LionThunderFingers/LionSeed.

## Using the data

All files are in the root of `main` and can be fetched from either URL:

| File | GitHub Pages | Raw |
|---|---|---|
| `data.json` | https://lionthunderfingers.github.io/Bitcoin-Node-census/data.json | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/data.json |
| `history.json` | https://lionthunderfingers.github.io/Bitcoin-Node-census/history.json | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/history.json |
| `releases.json` | https://lionthunderfingers.github.io/Bitcoin-Node-census/releases.json | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/releases.json |
| `policy-history.json` | https://lionthunderfingers.github.io/Bitcoin-Node-census/policy-history.json | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/policy-history.json |
| `spam-share.json` | https://lionthunderfingers.github.io/Bitcoin-Node-census/spam-share.json | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/spam-share.json |
| `switched-nodes.json` | https://lionthunderfingers.github.io/Bitcoin-Node-census/switched-nodes.json | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/switched-nodes.json |
| `rejected-blocks.json` | https://lionthunderfingers.github.io/Bitcoin-Node-census/rejected-blocks.json | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/rejected-blocks.json |
| `knots-releases.json` | https://lionthunderfingers.github.io/Bitcoin-Node-census/knots-releases.json | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/knots-releases.json |
| `stable-nodes.json` | https://lionthunderfingers.github.io/Bitcoin-Node-census/stable-nodes.json | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/stable-nodes.json |
| `seeds.txt` | https://lionthunderfingers.github.io/Bitcoin-Node-census/seeds.txt | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/seeds.txt |
| `policies.json` | https://lionthunderfingers.github.io/Bitcoin-Node-census/policies.json | https://raw.githubusercontent.com/LionThunderFingers/Bitcoin-Node-census/main/policies.json |

**Update cadence.** A sample is taken once an hour and published a few minutes later (`tools/systemd/*.timer`). `switched-nodes.json` is recounted once a day. `rejected-blocks.json` is checked once an hour; if that check fails the old file stays, so use its `checked_ts`. A commit is made only when the content changed, which in practice is every hour. Use `ts` inside the file for the time of the measurement; the commit time is only when it was pushed.

**Fetch example.**

```sh
curl -s https://lionthunderfingers.github.io/Bitcoin-Node-census/data.json \
  | jq '{ts, rated_good: .b2b_reachable, polled_recently: .b2b_polled_recently, known: .b2b, max_height}'
```

**Past snapshots.** Every publish is a commit whose message is `census YYYY-MM-DD HH:MM UTC`, so any earlier state of any file can be read back from git history:

```sh
git clone https://github.com/LionThunderFingers/Bitcoin-Node-census.git && cd Bitcoin-Node-census
git log --format='%H %s' -- data.json          # one line per published snapshot
git show <sha>:data.json > data-<sha>.json     # that snapshot's file
```

The first published `data.json` is from 2026-09-19; `seeds.txt` starts on 2026-09-27. `history.json` only carries the most recent 2000 samples (`tools/seed-publish`, history block), so for anything older than that use git history. `releases.json` and `policy-history.json` are rebuilt from the full sample series every hour.

**Compatibility.** Changes are additive only. Existing field names and their meanings are never changed or removed; new data arrives under new names. Ignore fields you do not recognise. Older snapshots in git history may lack fields that were added later (for example `networks`, `versions_storage`, `policy`, `next_policy` and every `*_recent` field); treat a missing field as "not measured in that sample", not as zero.

**Get notified of changes.** Anything that changes what the published values mean, even with no field renamed (a policy activating, a counting fix), is announced as a [GitHub Release](https://github.com/LionThunderFingers/Bitcoin-Node-census/releases). If you use this data, watch the repository with **Watch → Custom → Releases** to get those by email, or open an issue to say where you use it so you can be told directly.

## How it is measured

- One crawler (LionSeed) connects to each address it learns of and completes a Bitcoin handshake, recording the services, block height, protocol version and user agent the node reports about itself.
- Only nodes that accept incoming connections can be seen. Nodes behind NAT that never listen are invisible, so every count is a lower bound.
- A node is BLAKE2b if it advertises service bit 28 (`0x10000000`, `NODE_BLAKE2B`). That bit is taken only from the node's own handshake, never from addresses gossiped by other peers.
- Clearnet (IPv4, IPv6), Tor and I2P are crawled. Tor and I2P since 27 Sep 2026.
- The crawler bootstraps from BLAKE2b seeds, so the BLAKE2b share of the whole crawl is not an unbiased sample of the Bitcoin network.
- All timestamps are unix seconds, UTC.
- Before 2026-09-27 21:28 UTC the samples came from a different seeder (an older dnsseed); the series has a visible step there.

## Fake and unreleased versions

A node can report any version string it likes, so a string that looks like an official Knots release is not taken at its word. The rule is the same for every version:

- **It counts as a release only if a matching Knots tag exists.** Version and date must both match a tag in `knots-releases.json`, which is refreshed hourly from the Knots repositories.
- **Without a matching tag** it gets no row in `releases.json`, is not enforcing, and goes under `"other"` in `spam-share.json` and `"pre"` in `policy-history.json`.
- **If that version is released later**, it counts only from when the census first saw the tag. Addresses already using the string before then are still not counted as that release, even if they later install the real one. This undercounts slightly, on purpose.
- **The raw maps are not filtered.** `versions`, `versions_storage` and the `heights_by_version*` maps in `data.json` hold what nodes reported. To count a release from them, check it against `knots-releases.json` and subtract the matching `*_prerelease` field.

This cannot catch a fork that copies the string of a version that is already released. Nothing in the handshake tells the two apart.

## The three populations

Fields mix three different sets of BLAKE2b nodes. Read the population column in the tables below before comparing two numbers.

| Name used here | Meaning | Size field |
|---|---|---|
| **rated good** | The seeder's own quality gate: the node is BLAKE2b, its last successful handshake is under an hour old, it is on port 8333 (any port for I2P), it advertises `NODE_NETWORK`, reports protocol >= 70001 and a height at or above the fork, and has a sustained reliability record. Because `NODE_NETWORK` is required, **pruned nodes (which advertise only `NODE_NETWORK_LIMITED`) are never rated good.** Defined in LionSeed `src/node.rs`, `is_good()`. | `b2b_reachable` |
| **polled recently** | Every BLAKE2b node whose last successful handshake is less than 4980 seconds (83 minutes) old when the sample is taken. Archival and pruned nodes alike. (`tools/seed-census`, the `age < 4980` test.) | `b2b_polled_recently` |
| **known** (`b2b`) | Every BLAKE2b node the seeder has ever completed a handshake with and still holds. The seeder never drops a node that has answered, however long it has been offline, so this grows almost monotonically. It can dip by one or two when a node's later handshake no longer advertises bit 28. | `b2b` |

Note the naming: in the JSON, `b2b_reachable` means **rated good**, not "polled recently". The live page's headline "BLAKE2b nodes reachable" is the polled-recently figure (`storage_archival + storage_pruned + storage_other`).

## Field reference

### data.json

The latest sample. One JSON object.

| Field | Type | Population | Meaning |
|---|---|---|---|
| `ts` | int | - | When the sample was taken (unix seconds). |
| `dump_ts` | int | - | Modification time of the seeder dump the sample was read from. |
| `total` | int | all chains | Rows in the seeder dump: every address the seeder has tried at least once, BLAKE2b or not, answered or not. |
| `reachable` | int | rated good, all chains | Rows marked good in the dump. LionSeed only rates BLAKE2b nodes good, so this currently always equals `b2b_reachable`. |
| `b2b` | int | known | BLAKE2b nodes the seeder holds. |
| `b2b_reachable` | int | rated good | BLAKE2b nodes rated good. |
| `b2b_polled_recently` | int | polled recently | BLAKE2b nodes with a successful handshake in the last 4980 s. |
| `b2b_poll_age_median` | int | known | Median seconds since last successful handshake, over all known BLAKE2b nodes. |
| `b2b_poll_age_p90` | int | known | 90th percentile of the same. |
| `b2b_poll_age_max` | int | known | Maximum of the same. |
| `storage_archival` | int | polled recently | Nodes advertising `NODE_NETWORK` (serve the full chain). |
| `storage_pruned` | int | polled recently | Nodes advertising `NODE_NETWORK_LIMITED` without `NODE_NETWORK`. |
| `storage_other` | int | polled recently | Neither bit. `storage_archival + storage_pruned + storage_other == b2b_polled_recently`. |
| `b2b_answered_1d`, `b2b_answered_7d`, `b2b_answered_30d` | int | known | BLAKE2b nodes whose last successful handshake is less than 1, 7 or 30 days old. |
| `answered_recent_all` | int | all chains | Addresses on any chain whose last successful handshake is less than 4980 s old. |
| `answered_1d_all`, `answered_30d_all` | int | all chains | The same for 1 day and 30 days. Compare each only with the `b2b_answered_*` field for the same window. |
| `versions_storage` | object | polled recently | `{user agent: {archival, pruned, other}}`. Summed over all user agents it equals the three `storage_*` fields. User agents are canonicalised as in `versions`. |
| `versions` | object | rated good | `{user agent: node count}`. Sums to `b2b_reachable`. The `-uacomment` in the leading `/Satoshi:X(comment)/` segment is stripped and the counts merged, whatever follows it; every following segment is kept exactly as reported, including a parenthesis of its own (`/BLAKE2B(Firing the miners)/` survives). A string that does not start `/Satoshi:<version>(...)/` — a renamed fork, or one with no comment — is kept as reported. Rated good only, so pruned-only user agents do not appear here; use `versions_storage` for the wider set. |
| `versions_prerelease`, `versions_storage_prerelease`, `heights_by_version_prerelease`, `heights_by_version_recent_prerelease` | object | as the map named | Nodes in the map of the same name that used that version string before the version was released, so they are not counted as the release. Same shape and keys; only user agents that have such a node. The original maps still include them: subtract these when counting a release or summing over `enforcing_versions`. Absent in samples that did not check. |
| `max_height` | int | rated good | Highest block height reported by a rated-good node at its last handshake. Peer-reported, not verified. |
| `heights` | object | rated good | `{tip, near, day, behind}`: nodes at `max_height`, 1-6 blocks behind, 7-144 behind, more than 144 behind. Heights are as of each node's last handshake, so some lag is crawl timing. Sums to `b2b_reachable`. |
| `heights_recent` | object | polled recently | The same four buckets, measured against the same `max_height`. Sums to `b2b_polled_recently`. |
| `heights_by_version` | object | rated good | `{user agent: {tip, near, day, behind}}`, same buckets. User agents are as reported (not canonicalised). Summed over user agents it equals `heights`. |
| `heights_by_version_recent` | object | polled recently | The same per user agent. Summed over user agents it equals `heights_recent`. |
| `heights_by_enforcement` | object | rated good | `{enforcing: {tip, near, day, behind}, not_enforcing: {...}}`: `heights_by_version` split by whether the user agent enforces the policy in `policy`. |
| `heights_by_enforcement_recent` | object | polled recently | The same split, over `heights_by_version_recent`. |
| `networks` | object | rated good | `{ipv4, ipv6, tor, i2p}`, by address type. Sums to `b2b_reachable`. |
| `networks_recent` | object | polled recently | The same four keys. Sums to `b2b_polled_recently`. |
| `uptime7d_recent` | object | polled recently | `{p99, p90, p50, low}`: nodes whose 7-day success rate is at least 99%, 90 to 99%, 50 to 90%, and under 50%. Sums to `b2b_polled_recently`. |
| `policy` | object | - | `{id, name, short}` of the policy epoch in force at `max_height` (or the first epoch, before any has activated). From `policies.json`. |
| `activation_height` | int | - | `activation` of that epoch. |
| `activation_end_height` | int | - | `end` of that epoch. |
| `activation_end_time` | int | - | Only present when that epoch ends by time rather than height: its `end_time` (unix seconds, compared against median time past). When present, `activation_end_height` is only a bucketing bound, not the real end. |
| `enforcing_versions` | array of string | - | Every user agent appearing in `versions`, `versions_storage` or `heights_by_version` that enforces the current policy, sorted. Contains both canonical and as-reported forms, so it can be matched by exact string against any of those three maps. A user agent worn only by nodes that had it before its release is not listed. |
| `next_policy` | object or null | - | The next epoch that has not activated yet: `{id, name, short, activation, end, enforcing_versions}`, where `enforcing_versions` is scored against that epoch's own minimum version. `null` once the last epoch in `policies.json` has activated. Also carries `end_time` when that epoch has one. |

**Which software counts as enforcing.** Only a user agent that starts with an official Knots release string, `/Satoshi:X.Y.Z(optional comment)/Knots:YYYYMMDD(optional rcN)/`, at or above the epoch's `enforcing_min_version`, and only if that version and date match a real Knots release tag (`knots-releases.json`) the census already knew of when the sample was taken. Anything after that prefix is ignored. Renamed forks, plain `/Satoshi:X/`, dev builds, malformed strings and version strings with no matching tag are not enforcing. See `tools/policy_model.py`, `classify_enforcing()`, and the test table in `tools/seed-publish --self-test`.

### history.json

An array, oldest first, one object per sample, last 2000 samples.

| Field | Type | Meaning |
|---|---|---|
| `ts` | int | Sample time. |
| `b2b` | int | Known BLAKE2b nodes. |
| `b2b_reachable` | int | Rated-good BLAKE2b nodes. |
| `max_height` | int | As in `data.json`. |
| `enforcing` | int | Rated-good nodes whose user agent enforces the policy currently in force. The whole series is rescored with today's policy every hour, so this is not what was enforcing at the time in any historical sense. For the per-epoch view use `policy-history.json`. |
| `b2b_polled_recently` | int | Polled-recently BLAKE2b nodes. Absent before the census published it. |
| `nodes` | int | `b2b_polled_recently` when the sample has it, else `b2b_reachable`. **Mixes two populations**, so it steps where `nodes_basis` changes. That step is a measurement change, not growth. |
| `nodes_basis` | string | `"recent"` or `"reachable"`: which of the two `nodes` is. |
| `net_good` | object | `{tor, i2p, ipv4, ipv6}`, rated good. Sums to `b2b_reachable`. Absent when the sample has none. |
| `net_recent` | object | The same, polled recently. Sums to `b2b_polled_recently`. Absent when the sample has none. |
| `storage` | object | `{archival, pruned, other}`, polled recently. Absent when the sample has none. |
| `crawler_change` | bool | `true` on a sample where `total` more than tripled since the one before, meaning the crawler was replaced or restarted empty. Do not read a rise across it as growth. Absent otherwise. |

### releases.json

An array, one row per canonical user agent ever seen, sorted by `now_pct` then `peak_pct`, both descending. A user agent that looks like an official Knots release but matches no real tag gets no row (see [Fake and unreleased versions](#fake-and-unreleased-versions)); its nodes still count in the totals the shares are taken from. Renamed forks and other software do get rows, with `knots_release` false. Two families of fields that use different populations:

- `peak_*` and `now_*` are the original fields and are kept unchanged for existing consumers. They are **shares of the rated-good set**, and only samples with at least 50 rated-good nodes count (`PEAK_FLOOR` in `tools/gen_releases.py`).
- `nodes_*` are **node counts**. Each sample is counted on the `"storage"` basis (`versions_storage`, the polled-recently set) when the sample has it, otherwise on the `"versions"` basis (`versions`, rated good). The basis is recorded per row because the storage basis includes pruned nodes, so counts step up at the sample where `versions_storage` first appears. That step is a measurement change, not adoption.

| Field | Type | Meaning |
|---|---|---|
| `ua` | string | Canonical user agent. |
| `first_ts` | int | First sample in which this release had at least one node (either basis). |
| `last_ts` | int | Last such sample. |
| `peak_pct` | float or null | Highest share (0-100) of rated-good nodes, over samples with at least 50 rated-good nodes. `null` if the release never appeared in such a sample. |
| `peak_count` | int or null | Rated-good node count in that peak-share sample. |
| `peak_ts` | int or null | Time of that sample. |
| `now_pct` | float | Share (0-100) of rated-good nodes in the latest sample with at least 50 rated-good nodes. |
| `now_count` | int | Rated-good node count in that sample. |
| `nodes_peak` | int | Highest node count ever reached (no floor). If reached more than once, the first time. Can be `null` in the edge case where a release appears only in samples rejected for the `nodes_*` count (`tools/gen_releases.py:164`); none do today. Same for `nodes_peak_ts` and `nodes_peak_basis`. |
| `nodes_peak_ts` | int | Time of that sample. |
| `nodes_peak_pct` | float or null | Share (0-100) in that sample, on its basis; `null` if that sample's population was under 50. |
| `nodes_peak_basis` | string | `"storage"` or `"versions"`: the population `nodes_peak` was counted on. |
| `nodes_now` | int | Node count in the latest sample whose population is at least 50. |
| `nodes_now_pct` | float | Share (0-100) in that sample. On the storage basis the denominator is the sum of `versions_storage` (equal to `b2b_polled_recently`). |
| `nodes_now_basis` | string | `"storage"` or `"versions"`. |
| `knots_release` | bool | `true` if the user agent starts with an official Knots string that matches a real tag. Includes release candidates and builds that add their own segment after it, such as Plumb. |
| `days_to_25`, `days_to_50`, `days_to_75` | float or null | Days from `first_ts` to the first sample where the release held that share of nodes. `null` if it never has. Samples of under 50 nodes do not count. |
| `days_to_basis` | string or null | Population those were measured on: `"storage"`, `"versions"` or `"mixed"`. |

A sample is dropped (not counted on either basis) if its per-version counts do not add up to its totals; see `_storage_counts()` and `_version_counts()` in `tools/gen_releases.py`.

### policy-history.json

An array, oldest first, built from the full sample series: one object per sample for the last 90 days, one per UTC day before that.

| Field | Type | Meaning |
|---|---|---|
| `ts` | int | Sample time. |
| `b2b_reachable` | int | Rated-good BLAKE2b nodes. |
| `buckets` | object | `{"pre": n, "<policy id>": n, ...}`. Each rated-good node is counted once, under the newest policy its software enforces, else `"pre"`. Every policy id in `policies.json` is present, zero-filled. Buckets sum to `b2b_reachable`. |
| `buckets_recent` | object | The same buckets over the polled-recently nodes. Absent when the sample has no usable `versions_storage`. |
| `total_recent` | int | What `buckets_recent` sums to. Absent with it. |
| `basis` | string | `"storage"` when `buckets_recent` is present, else `"versions"`. |

Samples whose `versions` counts do not sum to `b2b_reachable` are skipped (`tools/gen_policy_history.py`), so this file can have fewer points than `history.json` over the same period.

### spam-share.json

Everything the "Spam by kind, release by release" panel draws: the daily spam share of block weight split by kind, the version shares of the census's nodes on the same UTC-day axis, the days final Knots releases were first seen, and the average spam share of each era between them. Built hourly by `tools/gen_spam_share.py`; the daily and per-release figures are worked out there; the page only adds them up (running total, weekly bars, averages per kind). The file may be absent or stale if the block-data fetch failed; the previous copy is kept in that case.

**Credit and licence.** The block figures (`days[].w`, `days[].m`, `days[].n`, `days[].b`, `days[].z`, `days[].h`, `days[].t`, `days[].tv`, `days[].rb`, `days[].rt`, `days[].f`, `days[].sf`, `types`, `new_kinds`, `half`, `pools`, `eras`, `last24h`, `latest_block`, `grader_version`) come from [cesspool.lol](https://cesspool.lol/), whose code is MIT-licensed ([github.com/jasonsopko/cesspool](https://github.com/jasonsopko/cesspool)) and whose site asks for credit with a link; credit it if you use them. The block grades are not covered by this repository's CC BY 4.0 data claim, which covers only what this census measures itself (`days[].s`, `days[].c`, `days[].s2`, `days[].c2`, `releases`). Per-block pages are at `https://cesspool.lol/block/<height>/`.

| Field | Type | Meaning |
|---|---|---|
| `source` | object | `{name, url}`: where the block grades come from (`cesspool.lol`, `https://cesspool.lol/`). |
| `grader_version` | string or null | Grader version reported by cesspool.lol; null if unknown. |
| `latest_block` | object or null | `{height, time}` of the newest graded block. |
| `last24h` | object or null | `{blocks, share, t, tv}`: rolling last 24 hours, `share` 0..1, `t` and `tv` as in `days`. Separate from `days`, which holds complete UTC days only. |
| `first_partial` | boolean | True when the first entry of `days` is a partial day (the block data starts after 01:00 UTC of it). |
| `small_below` | number | Census days with fewer rated-good nodes than this, from the start of the census, are drawn fainter as a small sample. |
| `groups` | array | Version bands in stacking order: up to five official versions (`"29.4.1"`, oldest first; a final release or one that reached 2 % of a day's nodes, newest five kept), then `"Plumb"` (user agent contains "plumb", case-insensitive, tested first) and `"other"` (everything else, including older versions, renamed forks and versions with no real Knots tag). **The entries and their positions change over time**, so look up each label here and never hardcode a position. Release candidates count under their version. Empty when no block data is cached. |
| `types` | array | Names of the spam kinds in `t` and `tv`, as cesspool.lol labels them: up to six by peak daily share, with the rest folded into a last entry `"other"`. Positions change over time, as in `groups`. Empty when the block data has no kinds. |
| `new_kinds` | array | Spam kinds that turned up recently: `{kind, first, share}`, oldest first. A kind is listed when one of the last 14 complete UTC days had it at 0.5 % of that day's block weight or more, and no day before the first such day (`first`, `YYYY-MM-DD`) had it above 0.05 %. `share` is its highest daily percent since, one decimal. Every kind is checked, `"unknown"` and the ones folded into `"other"` included, so `kind` need not be in `types`. A kind drops off the list again after 14 days. Nothing is listed until there are 8 earlier days with a kind split. `[]` when nothing is new; absent in older files and when the block data has no kinds. |
| `half` | object | `{blocks, of}`: `blocks` is the fewest blocks that together hold at least half of all spam bytes, `of` the number of blocks in `days`. Absent unless every block has sizes, and in older files. |
| `pools` | object | Spam by pool over the last 30 complete UTC days, `start` to `end`: `{start, end, list, rest}`. `list` has `{name, own, via}` per pool, most spam first, and `rest` has the same `own` and `via` for everyone else. `own` and `via` are `[blocks, bytes on disk, spam bytes on disk]`: `own` for blocks the pool built itself, `via` for blocks its miners built with their own DATUM gateways. **A pool's name doesn't mean it chose the contents:** in `via` blocks the miner's own node normally did. cesspool.lol works out which is which, and can revise it for old blocks. Names are tags miners choose for themselves, so treat them as untrusted text; only those with at least 40 blocks and 1 % of the window are listed, and solo miners are always in `rest`. `"DATUM miners"` means DATUM blocks whose pool is unknown. Absent unless every block in the window has the data, and in older files. |
| `days` | array | One object per UTC day, oldest first, no gaps in the dates: `{d, w, m, n, b, z, h, t, tv, rb, rt, f, sf, s, c, s2, c2}`. `d` is `YYYY-MM-DD`. `w` is the sewage share of block weight in percent, one decimal, weighted by block weight (`sum(sewage_share * weight) / sum(weight)`); `m` the plain per-block mean in percent; `n` the number of graded blocks (not a fixed ~144). `b` is the total size of that day's blocks in virtual bytes (their summed weight / 4, an integer rounded half up) and `z` the number of them with no spam at all (a sewage share of exactly 0). `h` is the number of them that are more than half spam (a sewage share above 0.5). `w`, `m`, `b`, `z` and `h` are absent when `n` is 0. Older files have no `b`, `z` or `h`. `s` is the share of that day's rated-good nodes in each of `groups` (same order, percent, one decimal, sums to 100.0) from the day's last valid census sample; `c` is that sample's rated-good node count. `s` and `c` are absent for days without a census sample (samples whose `versions` counts do not sum to the rated-good total are skipped). `s2` and `c2` are the same two over the polled-recently nodes, absent where the sample has no usable `versions_storage`. `t` is each spam kind's share of that day's block weight in percent, in the order of `types`; absent unless every block that day has kinds. `tv` sits next to every `t`, in the same order and under the same rule: each spam kind's amount that day in virtual bytes (its summed sewage weight / 4, an integer rounded half up), i.e. the block space it used; the bytes on disk can be up to 4x higher for witness data. Older files have no `tv`. `rb` and `rt` are real bytes, as stored on a full node's disk: `rb` the summed size of that day's blocks, `rt` each spam kind's part of it, in the order of `types`, so the sum of `rt` is the day's spam on disk. Both are absent unless every block that day has sizes, and in files from before 2026-12-31. Don't mix them with `b` and `tv`, which are weight / 4. `f` is what the day's transactions paid in fees, in sats and without the block reward, and `sf` the part paid by spam; both are absent unless every block that day has them, and in older files. The UTC day of the newest block is partial and never listed. |
| `releases` | array | `{v, d}`: the UTC day `d` a final official Knots build of version `v` (`/Satoshi:X.Y.Z/Knots:DATE/`, matching a real tag) was first seen by the census, from `releases.json`, oldest first. Release candidates, Plumb and renamed builds are not included, and neither are builds already running when the census began. Only days inside `days`. |
| `eras` | array | One object per stretch of `days` that starts on a `releases` day (plus the stretch before the first one): `{name, start, end, w, m, n}` with `name` `"before 29.4.2"` or the version, `start`/`end` inclusive dates, `w` the block-weight-weighted spam share in percent over every block of the era, `m` the plain per-block mean, `n` the blocks. |

The spam share and the node versions are not linked: the versions are those of all rated-good nodes, not of the miners' nodes, so this file says nothing about cause and effect. Treat every value as untrusted input when consuming it.

### switched-nodes.json

Addresses the crawler first reached on one chain and later found on the other, between SHA256 and BLAKE2b. Counts only, no addresses. Built once a day from daily records that start on 2026-10-29 (`tools/gen_switched_nodes.py`). The file may be absent.

These are addresses, not people. A node that changed address when it switched is missed, a home IP handed to someone else can look like a switch, and a node with several addresses counts once for each. Tor and I2P addresses normally stay with their owner, so they are the stronger evidence.

| Field | Type | Meaning |
|---|---|---|
| `as_of` | int | Newest handshake read. |
| `first_day`, `last_day` | string | First and last daily record used, `YYYY-MM-DD`. |
| `days_read`, `days_missing` | int | Records used, and days in that span without a readable one. |
| `confirm_checks` | int | Fresh daily answers in a row needed on the new chain before a switch counts. Addresses that keep changing need more. |
| `to_blake2b`, `to_sha256` | object | Confirmed switches in each direction: `{count, answering_1d, networks}`. `answering_1d` is those with a handshake in the 24 hours before `as_of`; `networks` is `{tor, i2p, ipv4, ipv6}` and sums to `count`. |
| `net_to_blake2b` | int | `to_blake2b.count - to_sha256.count`. Can be negative. |
| `unconfirmed` | object | `{to_blake2b, to_sha256}`: addresses that changed chain but have too few answers since. Not in `count`. |
| `back_and_forth` | int | Addresses that answered on both chains and are in none of the above. |
| `first_seen_on` | object | `{blake2b, sha256}`: every address that has answered, by the chain of its first check. |
| `series` | array | `{day, to_blake2b, to_sha256}` per day: running totals, each switch on the day it was first seen on the new chain. Rewritten daily, so recent days can still rise. |

### rejected-blocks.json

Blocks that nodes enforcing the rules rejected. Checked hourly (`tools/rejected-fetch.py`); it was updated by hand until 2026-12-20. The file may be absent. The list of rejected blocks and the blocks themselves come from [mempool.kilombino.com](https://mempool.kilombino.com/), and from mempool.guide until 2026-12-27 (paused since then); the reasons and rewards are worked out by this census.

This is a minimum count: a node only records the rejected blocks that reach it, so the real number can be higher. Blocks are never removed, and only a block with reason `unknown` can change later.

| Field | Type | Meaning |
|---|---|---|
| `checked_ts`, `checked_height` | int | When the list was last checked, and the block height at that time: the chain tip of an explorer that answered, the lower one if both did. They only move on when a check worked. |
| `since_height` | int | First block height covered. |
| `source` | string | How the blocks were found. |
| `reasons` | object | `{id: {label, text}}`: why a block was rejected, as a short name and a phrase. A rule that is in `policies.json` uses the same `id`. New ids can be added. `unknown` means the reason is not known yet; it is only listed once a block needed it. |
| `marks` | array | `{height, ts, label}`: events drawn as dashed lines on the chart. |
| `blocks` | array | `{height, hash, ts, reason, reward_sats}` per rejected block. `ts` is the time in the block header, `reason` a key of `reasons`, and `reward_sats` the reward and fees the miner would have had. **`reward_sats` is left out while the reward is not known**: do not read that as 0. |
| `blocks[].early_txids` | array of strings | Optional, added 2026-12-26. Only on blocks whose `reason` is a maturity rule (`maturity45`, `maturity180`): the txids (64 lower-case hex) of the block's transactions found spending a mining reward that breaks that rule, in block order, at most 100 (the first 100 in block order of those found). **It lists the early spends found, at least one, possibly not all**: see `early_txids_complete`. Absent for other reasons and on blocks not checked yet. The list can grow while the block is being checked. A txid is only removed from a full list of 100, to make room for one earlier in the block. |
| `blocks[].early_txids_complete` | bool | Optional, added 2026-12-26, only next to `early_txids`. `true`: the funding transaction of **every transaction's first input** was looked up, so every early spend whose first input is a mining reward is listed (an early reward spent only in a later input can still be missing). `false`: that check has not finished (it is spread over hourly runs, and can stop for good if an explorer never answers), so more may be added. Only ever goes from `false` to `true`. |

### knots-releases.json

The Knots release tags the census checks version strings against. The file may be absent.

| Field | Type | Meaning |
|---|---|---|
| `source` | object | `{name, url}`, a one-line credit. |
| `sources` | array | `{name, url}` of each repository the tags come from: bitcoinknots/bitcoin and knots-dev/bitcoin (for some release candidates). |
| `generated` | int | When the file was written. |
| `tags` | array of string | Tag names, for example `v29.5.1.knots20260508`. |
| `first_seen` | object | `{tag: unix seconds}`: when the census first saw the tag. A version string counts as that release only in samples from then on. `0` means trusted for the whole history. |

### stable-nodes.json

Rated-good BLAKE2b nodes with their uptime figures, meant as evidence for someone curating a fixed seed list, not as a list to serve unexamined. Software versions are deliberately not paired with addresses (`tools/seed-stable.py`).

| Field | Type | Meaning |
|---|---|---|
| `generated` | int | When the file was written. |
| `crawler_started` | int | When the current crawler started collecting (set on the seed host). |
| `crawler_age_days` | float | Days since `crawler_started`. |
| `criterion` | object | `{window, threshold_pct, explanation}`. A node qualifies if its uptime over `window` is at least `threshold_pct` (90). `window` is the longest of 30d/7d/1d/8h/2h for which the crawler has run at least three times that length (the figures start at zero and need time to converge), so it lengthens on its own. |
| `qualifying_count` | int | Length of `nodes`. |
| `observed_count` | int | Length of `all_reachable`. |
| `nodes` | array | The qualifying entries. |
| `all_reachable` | array | Every rated-good BLAKE2b node, qualifying or not, sorted by uptime in `window` descending. |

Each entry in `nodes` / `all_reachable`:

| Field | Type | Meaning |
|---|---|---|
| `address` | string | `host:port`; IPv6 in brackets, `.onion` or `.b32.i2p` for Tor and I2P. |
| `uptime` | object | `{"2h", "8h", "1d", "7d", "30d"}`, percent, as in the dump. |
| `height` | int | Height reported at the last handshake. |
| `services` | string | Service bits, 8 hex digits. |
| `qualifies` | bool | Meets `criterion`. |

### seeds.txt

The BLAKE2b rows of the seeder's dump, in the `dnsseed.dump` text format that Knots' `contrib/seeds/makeseeds.py` reads. Line 1 is a `#` header; then one row per **known** BLAKE2b node (good or not), whitespace-separated, good rows first, then by the seeder's internal 30-day reliability. That ordering uses the figure before the scaling described under `%(30d)` below, so the printed column can look out of order.

| Column | Meaning |
|---|---|
| address | `host:port`. IPv6 in brackets; Tor `.onion`; I2P `.b32.i2p` with port 0. |
| good | `1` if rated good at dump time, else `0`. |
| lastSuccess | Unix time of the last successful handshake. |
| %(2h) %(8h) %(1d) %(7d) %(30d) | Exponentially weighted success rate over each window, as a percentage. LionSeed scales each figure by how much of the window has passed since it first saw the node, so time before discovery counts as downtime (LionSeed `src/dump.rs`). |
| blocks | Block height reported at the last handshake. |
| svcs | Service bits from the last handshake, 8 hex digits. First digit odd = bit 28 (BLAKE2b). |
| version | Protocol version. |
| user agent | The rest of the line, in double quotes (quotes and control characters removed from the string itself). |

### policies.json

The consensus-policy epochs, in increasing activation order. Hand-edited data, not generated.

| Field | Type | Meaning |
|---|---|---|
| `id` | string | Unique key, used in `policy-history.json` buckets. `"pre"` is reserved. |
| `name` | string | Display name. |
| `short` | string | Short display name. |
| `activation` | int | Block height at which the rule takes effect. |
| `end` | int | Block height at which the epoch ends (exclusive: an epoch is in force for `activation <= height < end`). |
| `end_time` | int, optional | For a rule that ends by time instead (for example at RDTS expiry): unix seconds, compared against median time past. `end` is then an upper height bound used only for bucketing. |
| `enforcing_min_version` | string | Oldest Knots release (`X.Y.Z`) that enforces the rule. |

Validation rules (strictly increasing activation and minimum version, no overlap) are in `tools/policy_model.py`, `parse_policies()`.

## Privacy

The JSON files carry only aggregates, except `stable-nodes.json`, which lists addresses with uptime but no software version. `seeds.txt` lists the addresses of BLAKE2b nodes that accept incoming connections: addresses any crawler can find, with the details each node reports about itself in its handshake. It goes further than a DNS seed's answers in three ways: it includes per-node uptime figures, it includes nodes that are not currently rated good, and git history keeps every hourly version. Addresses of non-BLAKE2b nodes are not published.

## Support

The seed and census run on a VPS paid out of pocket. If you find the data useful, donations are welcome:

**XBT (not BTC):** `bc1q7ar68gl3vhpj6h6n8a3zlnqgjcm2qeatenrgm5`

## License and credit

The data and everything else in this repository are licensed under [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/); full text in [LICENSE](LICENSE). You may copy, redistribute, adapt and build on it, commercially or not, as long as you give credit. Please credit "Bitcoin Node Census" and link this repository.

## Pipeline

`policies.json` is the editable list of consensus-policy epochs (activation height, window end, oldest enforcing release). It drives the activation countdown, the enforcement split and the policy-adoption chart from one place. Edit it to record a new rule; see `tools/` for the generators and self-tests (`seed-publish --self-test`).

The pipeline that produces these files lives in `tools/`: `seed-census` (hourly sample from the seeder's dump), `seed-publish` (builds and pushes the JSON), `seed-stable.py`, the generators and `systemd/` units. These are installed on the seed host by hand and are never run out of this clone, so a push here cannot change what executes there. `seed-census` reads the `dnsseed.dump` format written by the seeder. Details and install steps: [tools/README.md](tools/README.md).
