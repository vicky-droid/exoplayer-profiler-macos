# ExoPlayer Profiler (macOS) — Analysis and Feature Plan

Status: **proposal** · Author: MiniMax M3.1 · Date: 2026-12-08
Repo: `v4-fixes` (`exoplayer-profiler-macos`) · Version today: `1.0.6`

This document is the written artifact of the feature-ideation session on 2026-12-08. It
records what the macOS profiler does today, what it cannot do, and a sequenced plan to
close those gaps.

Nothing in this document is approved for implementation. Each phase below needs its own
design review before code is written.

---

## 1. Summary

The macOS profiler is a strong **single-session forensic viewer** and a weak
**fleet-level analyser**. It can tell you precisely what happened inside one playback
session — startup stages, bitrate ladder, buffer depth, network waterfall, stall causes,
ad breaks — and it has a pass/fail rules engine, a chunk query API and a VMAP/VAST
checker sitting on the bridge that the dashboard never calls.

Four structural problems limit how useful it is in day-to-day streaming work:

1. **Server capability is unreachable from the UI.** The rules engine and chunk API are
   implemented, tested and served; no code in the dashboard requests them.
2. **Captured data is unconsumed.** The library records live/DVR facts
   (`isLive`, `liveWindowStartMs`, `liveWindowEndMs`, `timeShiftBufferDepthMs`,
   `minimumUpdatePeriodMs`) in `MANIFEST/Refresh`, and ad-structure facts
   (`adGroupCount`, `adCount`, `adPositions`, `adStates`) in `ADS/Snapshot`. All of
   it reaches the session file. The dashboard reads the DVR window bounds and the
   period-transition markers and ignores the rest — including `isLive`, which is
   why it guesses live-vs-VOD from the session **id** (`live-` prefix), the package
   name (`live-adb`) or a `?live=1` URL parameter rather than from the fact it was
   given. The ad-structure snapshot is not read at all. And `isLive` itself is not
   yet trustworthy: a measured VOD session reports live, because the refresh is
   emitted before the manifest is parsed and reads the ad placeholder's liveness
   (§3.21, D9).
3. **No session index and no cross-session comparison.** Sessions are filenames. The
   dashboard can show one at a time and never two. So the tool cannot answer "which
   session?", "is this worse than last release?", or "how many of my 200 sessions fail
   this way?".
4. **No headless mode.** Every workflow ends in a browser, so the tool cannot gate a
   build or feed a pipeline.

Two cross-repo defects surfaced during the analysis and are listed in §4.6 — most
notably a dead `liveStreamUrl` knob in the FL SDK that the sample app sets and that
silently does nothing.

**A third defect outranks both of them, and was found on the second pass.** The `ADS`
capture fix was lost when agent A's branches were squash-merged into `develop`: the
library's capture filter no longer keeps ad events at the `STARTUP_ONLY` and `ERROR`
capture levels, and the test suite asserts the regression. That is silent ad-data loss
with a known-good commit already written (§3.15, D0). It is the first thing in this
document to fix.

**A fourth defect, found on the third pass, was a second lost fix of the same kind.**
The ad-tag capture that reads the tag from the ad playback state — the path that made
the FL sample app's IMA ads produce an `ADS/TagRequested` event on 2026-12-05 — was
lost in the same squash-merge. Restoring it (with D0) brought the Ads card back to
life: the 2026-12-08 verification run produced `source: ad_period` with the real VMAP
tag, and the VMAP check answered 200 with 50 ad breaks parsed (§3.22).

**The same pass found that the library had no raw sink at all**, so no uploaded
session could ever be checked by the ad checker — the feature was alive in the
dashboard and dead on the path that mattered. Fixed in `7ce2d8c` (§3.22, D10).

### Headline recommendations

| Rank | Feature | Value | Effort | Repo |
|---|---|---|---|---|
| 0 | **Restore the lost `ADS` capture fix (D0)** — silent ad-data loss | **Critical** | **XS** | `library-agent-a` |
| 1 | Surface rules + chunks in the UI ("Verdict" strip, ruleset editor) | High | S | `v4-fixes` |
| 2 | CLI `check` command with exit codes for CI | High | S | `v4-fixes` |
| 3 | Dependency manifest + CI for the Python suite (D8) | High | S | `v4-fixes` |
| 4 | Session index + cohort table (device × app version × KPIs) | High | M | `v4-fixes` |
| 5 | A/B cross-session diff | High | M | `v4-fixes` |
| 6 | Buffer Health lane + library buffer sampler | High | M | `v4-fixes` + `library-agent-a` |
| 7 | Shareable one-page HTML report | Med-High | S | `v4-fixes` |
| 8 | Read the captured manifest fields; label live/VOD from `isLive` | Med-High | S | `v4-fixes` |
| 9 | DVR window + manifest refresh cadence in the timeline | Med-High | S | `v4-fixes` |
| 10 | Manifest card with on-demand Fetch (VOD: one card; live: a list) | Med-High | S/M | `v4-fixes` |
| 11 | Bridge manifest fetch + validation, on request only | Med-High | M | `v4-fixes` |
| 12 | DASH period-gap / period-transition analysis + profiler option | Med-High | M | `v4-fixes` |
| 13 | Device control API (launch / play / seek / screenshot) | Med | M | `v4-fixes` |
| 14 | Ad-check sweep per session + FL-path tag emission | Med | M | `v4-fixes` + `fl-android-sdk` |
| 15 | Ad delivery verification (fill rate, pod, creative, duration) | Med | M | `v4-fixes` + `library-agent-a` |
| 16 | Redaction preview + failure-signature clustering | Med | S/M | `v4-fixes` |

**Sequencing:** D0 first — it is a one-line restoration of a lost fix and it is silent
data loss. Then #1 and #2, which turn code that already exists into something usable.
Then #3, because nothing else in this plan can be trusted automatically until the suite
runs on every commit. Then #4 and #5 together — they are what convert "one session at a
time" into "a fleet I can compare". Then #6, which is the only item that makes stall
causality provable rather than inferred.

#8–#11 are one piece of work seen from four angles, and they are sequenced by the
order in which the data becomes available. The library already records `isLive` and the
DVR window bounds, so the dashboard's live detection stops being a guess (#8). The
window bounds and the refresh cadence can then be drawn against what the manifest
declares (#9). The Manifest card gives the operator somewhere to act on that (#10) —
one card for VOD, a list of manifest items for live, each with a **Fetch** button. The
bridge only ever fetches a manifest because somebody pressed that button, and it
reuses the ad check's SSRF guard (#11). #12 is the payoff: with a manifest in hand,
period continuity can be checked for gaps and transitions, and the profiler can be
asked to find such issues on demand.

---

## 2. Current state — what already works

Recording this so no proposal duplicates existing work.

### 2.1 Bridge (`bridge/bridge.py`, 1718 lines)

| Capability | Location | Notes |
|---|---|---|
| HTTP server on `port + 1` | `bridge.py:1625` | Default 9090/9091 |
| WebSocket server on `port` | `bridge.py:1643` | Live tail + ingest |
| Session upload `POST /api/v3/sessions` | `bridge.py:673` | Idempotency via `X-Profiler-Session` |
| Session query / delete | `bridge.py:783`, `bridge.py:893` | |
| Chunks API `GET/POST /api/v3/sessions/<id>/chunks` | `bridge.py:670`, `bridge.py:1017` | Filters: track, outcome, errorsOnly, gapsOnly, slow, kind, q. CSV export. **Not called by the dashboard.** |
| Analysis API `POST /api/v3/sessions/<id>/analysis` | `bridge.py:670`, `bridge.py:829` | Evaluates rules → pass / fail / n-a. **Not called by the dashboard.** |
| ffprobe endpoint `POST /api/ffprobe` | `bridge.py:664`, `bridge.py:835` | Used by the dashboard. |
| Ad check `POST /api/ad-check` | `bridge.py:667`, `bridge.py:857` | VMAP by default, per-ad VAST fetch, SSRF-guarded. Used by the dashboard. |
| Live ingest protocol (`hello`/`batch`/`bye`) | `bridge.py:1530` | Documented in `docs/LIVE_INGEST_PROTOCOL.md`. |
| ADB logcat tailing + device selection | `bridge.py:1138`, `bridge.py:1024` | Tails `adb logcat`, broadcasts over WS. |
| Upload token auth | `bridge.py:598` | `EXOPROFILER_UPLOAD_TOKEN` → Bearer. |
| File listing `GET /uploaded-files` | `bridge.py:1020` | **Bare filename set only.** |
| `GET /api/v3/sessions` | `bridge.py:1066` | **Live sessions only — not uploaded files.** |

### 2.2 Analysis engine (`bridge/analysis.py`, 340 lines)

- `DEFAULT_RULES` — 5 rules: `max_chunk_gap_ms` (2000), `max_startup_ms` (3000),
  `max_dropped_frames` (30), `max_error_count` (0), `ad_format_match` (`bridge/analysis.py:9`).
- `KNOWN_RULE_TYPES` — `bridge/analysis.py:22`.
- `validate_rules` / `load_rules` / `evaluate_rules` — `bridge/analysis.py:83`–`166`.
  Deterministic, no I/O, "so the SDK team can reuse them" (module docstring).
- `formats_view` — content vs ad format comparison.
- `detect_segment_gaps_and_overlaps` — `bridge/analysis.py:176`.
- `correlate_findings_with_events` — `bridge/analysis.py:290`.

### 2.3 Dashboard (`dashboard/exoplayer_profiler_v4.html`, 6266 lines)

11 canvas lanes, all present and working:

`TIME` · `TIMELINE` · `STATE` · `BRAIN` · `STARTUP` · `QUALITY` · `BUFFER` ·
`BANDWIDTH` · `NETWORK` · `OPERATIONS` · `EVENTS`

Plus: KPI cards with popovers (VST, quality, errors, tracks, ads), session diagnosis
panel, findings strip, minimap, device report, forensic zoom, events table, CSV export,
live tail toggle, replay, session switcher (`exoplayer_profiler_v4.html:4152`),
rebuffer ratio computed per 60 s window (`exoplayer_profiler_v4.html:3442`).

`dashboard/index.html` (1033 lines) — session list, live event tail, ADB device picker,
drag-and-drop `session.json`.

### 2.4 Supporting modules

| Module | Lines | Role |
|---|---|---|
| `bridge/schema.py` | 513 | Normalises v2 / v3 / rich / logcat / unknown into one shape. |
| `bridge/adcheck.py` | 380 | VMAP/VAST fetch, wrapper-chain unwrapping, SSRF guard. |
| `bridge/ffprobe.py` | 325 | Track details via ffprobe. |
| `bridge/chunks.py` | 107 | Chunk row extraction, filtering, CSV. |
| `app.py` | 129 | pywebview desktop shell, single-instance lock, browser fallback. |

### 2.5 Verification baseline (re-run 2026-12-07, refreshed 2026-12-13)

| Suite | Result |
|---|---|
| `library-agent-a` `:profiler:testDebugUnitTest` | **94 pass**, 0 fail, 0 skipped (2026-12-07) — **130 pass** on `feature/profiler-chunk-details` (2026-12-13) |
| `fl-android-sdk` `:fl-analytics:testDebugUnitTest` | **20 pass**, 0 fail, 0 skipped (2026-12-07) |
| `v4-fixes` `python3 -m unittest discover -s tests` | **174 pass**, OK (2026-12-07) — **191 pass**, OK (2026-12-13) |
| `v4-fixes` `node tests/dashboard_manifest.test.js` | **38 checks pass** (2026-12-13) |

### 2.6 Library events the macOS tool captures but does not use

These are not proposals — they are already recorded by the library and already reach the
bridge as part of the session JSON. The dashboard simply never reads them.

| Library event | Fields captured | Location | Used by the dashboard? |
|---|---|---|---|
| `MANIFEST/Refresh` | `periodCount`, `liveWindowStartMs`, `liveWindowEndMs`, `minimumUpdatePeriodMs`, `timeShiftBufferDepthMs`, `isLive`, `manifestType` | `library-agent-a/.../internal/model/SchemaV3Event.kt:507`–`522` | **Partially.** `periodCount` (`:2480`, `:3337`), the DVR window bounds (`:3703`) and the period-transition markers (`:3716`) are read. `isLive`, `timeShiftBufferDepthMs`, `minimumUpdatePeriodMs` and refresh-level `manifestType` are ignored. |
| `ADS/Snapshot` | `adGroupCount`, `adCount`, `adPositions`, `adStates` | `library-agent-a/.../internal/model/SchemaV3Event.kt:465`–`477` | **No.** Search for `adStates`, `adPositions`, `adGroupCount` in the dashboard returns zero matches. |
| `ADS/TagRequested` | `tagKind`, `source`, `uriRedacted`, `uriHash`, `uriRaw`, `adsId` | `library-agent-a/.../internal/model/SchemaV3Event.kt:480`–`504` | Yes, via the Ads card. But the FL SDK's IMA path never produces it (§3.11). |
| AD-tagged chunk records | `dataType = "AD"`, `contentKind = "AD"` | `library-agent-a/.../internal/model/ChunkRecord.kt:37`, `:50` | Partially — visible in the waterfall, but not reconciled against ad-delivery facts. |

The practical consequence: the tool has the raw material for live/DVR analysis and ad
structure, and is not using it.

---

## 3. Findings — the gaps

Each finding states the observed fact, the evidence, and the consequence for streaming
work.

### 3.1 Server capability the UI cannot reach

**Fact.** The bridge serves a rules-evaluation endpoint and a chunk-query endpoint. The
dashboard requests neither.

**Evidence.** `bridge/analysis.py:9` defines `DEFAULT_RULES`;
`bridge/bridge.py:670` routes `/api/v3/sessions/<id>/analysis`; `bridge.py:829` returns
`{"rules": analysis.evaluate_rules(...)}`. Literal search for `/analysis` and `/chunks`
inside `dashboard/exoplayer_profiler_v4.html` returns **zero matches**.

**Consequence.** The pass/fail verdict the rules engine was written to produce is
unreachable. An operator who wants "did this session meet our bar" must `curl` the
bridge by hand and read JSON.

### 3.2 No session index — sessions are filenames

**Fact.** `GET /uploaded-files` returns `{"files": [...]}` where the set is populated by
`scan_uploaded_files()` (`bridge.py:1662`, `bridge.py:1020`). `GET /api/v3/sessions`
returns **live** sessions only (`bridge.py:1066`–`1073`).

**Evidence.** `self.uploaded_files = set()` at `bridge.py:1138`; reassigned from a
directory scan at `bridge.py:1670`.

**Consequence.** Nothing persists device, app version, content id, duration, VST,
rebuffer ratio or error count per session. With 200 sessions you grep filenames to find
the one worth opening, and you cannot group by build, device or tenant.

### 3.3 No cross-session comparison

**Fact.** The v4 dashboard can switch between sessions but never displays two.

**Evidence.** `exoplayer_profiler_v4.html:4152` renders `Switch Session: <select
id="sessionPicker">`. No diff, overlay or delta logic exists anywhere in the dashboard
(search for `compare`, `baseline`, `diff`, `trend` returns only CSS hits).

**Consequence.** The core streaming question — "is this worse than the last release, the
baseline build, or device B?" — cannot be answered inside the tool.

### 3.4 No headless or CI mode

**Fact.** The only entry point is `main()` at `bridge.py:1703`, taking an optional tag
filter and an optional port. There is no `check`, `analyse` or `report` subcommand.

**Evidence.** `bridge.py:1704`–`1705` are the only `sys.argv` reads in the repo. There is
also no CI configuration at all (§3.16), so the rules engine has no automated consumer
of any kind.

**Consequence.** The profiler cannot gate a build, post to a pipeline, or run
unattended. The rules engine was designed for reuse by "the SDK team"
(`bridge/analysis.py` docstring) but has no non-browser consumer — and nothing runs its
tests automatically either.

### 3.5 The manifest facts reach the session file and are then mostly ignored

**Fact.** The library writes every manifest refresh to the session JSON with the full
live/DVR field set. The dashboard consumes part of it and silently drops the rest.

**Evidence.** The library records each manifest refresh with `isLive`,
`timeShiftBufferDepthMs`, `minimumUpdatePeriodMs`, `liveWindowStartMs`,
`liveWindowEndMs` and `manifestType`
(`library-agent-a/.../internal/model/SchemaV3Event.kt:507`–`522`). Those values reach
the session file. A case-insensitive search across `v4-fixes` for `manifestRefresh`,
`timeShift` and `minimumUpdate` returns **zero matches** in code — no module, no
dashboard function, no normaliser looks for those names. What the dashboard does read:

| Field | Read by the dashboard | Where |
|---|---|---|
| `periodCount` | Yes | `:2480`, `:3337` |
| `liveWindowStartMs` / `liveWindowEndMs` | Yes — live-window band, `win <dur>` label | `:3703`–`:3709` |
| `periodId` / `periodIndex` | Yes — `P<n>` transition markers | `:3716`–`:3719` |
| `isLive` | **No** | — |
| `timeShiftBufferDepthMs` | **No** | — |
| `minimumUpdatePeriodMs` | **No** | — |
| `manifestType` (refresh level) | **No** | only a load dataType label at `:831` |

The live-window rendering lives inside the TIMELINE lane's draw function (`tlDraw`,
`:3417`), not as a lane of its own.

**Consequence.** The data reaches the file and then nothing uses it. The DVR window
*duration* is displayed but never compared against the declared
`timeShiftBufferDepthMs`, so a window that is shorter than the stream claims goes
unremarked. Manifest refresh *intervals* are visible as band edges but never compared
against `minimumUpdatePeriodMs`, so a packager that stops honouring its update period
is invisible. And `manifestType` — DASH or HLS — is not read at refresh level, so the
tool cannot choose the right validation rules for the stream it is looking at.

#### Live-vs-VOD is decided by the session id, never by the manifest

**Fact.** The dashboard classifies a session as live from the session id, the package
name, or a URL parameter. The manifest is never consulted.

**Evidence.** `exoplayer_profiler_v4.html:6237`:

```js
const isLiveSession=(S.raw?.session?.id||'').startsWith('live-')||(S.raw?.session?.packageName==='live-adb');
if(params.get('live')==='1'||isLiveSession){setLive(true);}
```

Three conditions, none of them about the content: the session id starts with `live-`;
the package name is `live-adb`; or the URL carries `?live=1`.

**Consequence.** The library recorded `isLive` on every manifest refresh and the
dashboard asks the session id instead. A live session uploaded from a real application
— with an ordinary id and a real package name — is classified as VOD, so the live
window band, the period-transition markers and the live-specific views never appear
for it. The three conditions only happen to be right for sessions the bridge itself
manufactured from its own logcat tail (`bridge.py:1234` labels those `live-adb`), which
is exactly the case they were written for.

**Fix, in order of value.**

1. **Read the recorded manifest fields in the dashboard, and label live-vs-VOD from
   them** rather than from the id. `isLive` is the authority; the id, package name and
   URL parameter become fallbacks for sessions with no manifest event (older schema
   variants, logcat-derived sessions). → **F8 Part 1.**
2. **Show the DVR window and the manifest refresh cadence in the timeline**, and add a
   Manifest card — one card for VOD, a list with a per-item **Fetch** button for live,
   where each entry is a manifest the session followed. → **F8 Parts 2–3, F9 Part 1.**
3. **Have the bridge fetch and validate the manifest only when asked** — on demand, not
   automatically — reusing the same SSRF guard as the ad check (§3.6). →
   **F9 Parts 2–3.**
4. **Detect period and continuity gaps in live streams**, and make the macOS profiler
   able to find them on demand. → **F10.**

### 3.6 The bridge never fetches or validates the manifest

**Fact.** The bridge's only outbound request is the ad check. It never fetches an HLS or
DASH manifest, so the manifest facts it receives are never checked against the stream.

**Evidence.** The only network fetches the bridge performs are the VMAP/VAST fetch in
`bridge/adcheck.py` and the media download that `bridge/ffprobe.py` performs before
probing it. A case-insensitive search across `bridge/` for `mpd`, `m3u8`, `manifest_url`
and `fetch_manifest` returns **zero matches**. The word `manifest` appears in the
dashboard only as a *load data type* label (`exoplayer_profiler_v4.html:831`, `:1128`)
and a startup stage (`:2502`) — never as a document to be parsed. And because nothing
checks the manifest against the stream, the `isLive`, `timeShiftBufferDepthMs` and
`minimumUpdatePeriodMs` values it records cannot be validated: the library reports what
the manifest claimed, and no one checks whether the claim held.

**Consequence.** The tool is structurally incapable of answering manifest-side
questions, which are a large and well-understood class of OTT faults:

- **DASH period continuity** — overlapping periods, out-of-order periods, negative
  period duration, a period whose `startTime` goes backwards.
- **HLS continuity** — missing `EXT-X-DISCONTINUITY` where the media actually
  discontinues, unmatched discontinuity sequence numbers, media-sequence jumps.
- **Ad-marker mapping** — `CUE-OUT` without a matching `CUE-IN`, `EXT-X-DATERANGE` with
  no SCTE-35 payload, mismatched durations.
- **DVR window bounds** — a declared `EXT-X-ENDLIST` or DASH `timeShiftBufferDepth` that
  does not match the available media.
- **Live-edge drift** — refresh intervals diverging from `minimumUpdatePeriod`, and
  period transitions landing at unexpected points.

This is the most conspicuous *streaming* gap in the tool, and it is cheap to close
because the domain logic already exists in this workspace as the `dash-inspector` and
`hls-inspector` skills — period continuity, `SegmentTemplate` timing math, DVR
behaviour, SCTE-35 `EventStream` signalling, ad-marker mapping and Apple playback
compatibility. Those rule sets can be embedded behind a bridge endpoint rather than
re-derived.

**The gap the user cares about most: period gaps in live.** For a live DASH stream the
periods are the addressable units of the timeline. A gap between them — a period that
never arrives, a discontinuity in `periodId` ordering, a period whose start time does
not line up with the previous period's end — is a structural defect in the stream that
shows up in the player as a stall, a seek failure, or a jump. Today the dashboard can
show that a period transition happened (`P<n>` markers at `:3716`) but it cannot say
whether the period was *correct* or whether a period is *missing*. The macOS profiler
should be able to answer that on demand.

### 3.7 What is worth extracting from the manifest fields already captured

The library's recorded fields are richer than the dashboard uses. This is the full
inventory of what can be derived **today, with no library change and no network
access**, given one `MANIFEST/Refresh` event:

| Field | What can be derived | Why it matters |
|---|---|---|
| `isLive` | Live-versus-VOD classification, authoritatively | Replaces the session-id guess (§3.5). Gates which views, rules and defaults apply. |
| `manifestType` | DASH or HLS | Selects which validation rules apply, and which manifest parser to use on fetch. |
| `minimumUpdatePeriodMs` | Expected refresh cadence | Compare against observed inter-refresh intervals → detect a packager that stopped honouring its update period. |
| `timeShiftBufferDepthMs` | Declared DVR depth | Compare against the observed window length (`liveWindowEndMs - liveWindowStartMs`) → the window is shorter than the stream claims. |
| `liveWindowStartMs` / `liveWindowEndMs` | Live-window bounds, and their length | Already rendered as a band; the *comparison* against declared depth is new. |
| `periodCount` | Number of periods in the manifest at refresh time | Detect a period count that goes backwards between refreshes, or stalls at a value. |
| Refresh timestamps (from `tMs`) | Observed inter-refresh interval distribution | The empirical cadence, directly comparable with `minimumUpdatePeriodMs`. |
| `periodId` / `periodIndex` on transitions | Period ordering and continuity | Detect a gap in the period sequence, or a repeat — the live-stream "period gap" question. |
| `periodCount` delta between refreshes | How many periods were added per refresh | A stable count across refreshes on a live stream can indicate a stalled manifest. |

None of this requires a network fetch. It is all already in the session file.

**With a manifest fetch (on demand), additionally:**

| Derivable | Source |
|---|---|
| Period list with start times, durations and overlap | Fetched DASH MPD |
| Actual vs declared `timeShiftBufferDepth` | Fetched MPD vs captured field |
| `SegmentTemplate` timing math — `timescale`, `duration`, `startNumber` | Fetched MPD |
| Segment availability against the observed requests | Fetched MPD vs the session's chunk records |
| HLS media-sequence continuity and discontinuity markers | Fetched playlist |
| `CUE-OUT` / `CUE-IN` pairing and durations | Fetched playlist |
| SCTE-35 `EventStream` payload presence | Fetched manifest / playlist |
| Per-segment `EXT-X-BYTERANGE` coverage | Fetched playlist vs the session's byte ranges |
| Live-edge position relative to the DVR window | Fetched playlist plus the captured window bounds |

### 3.8 Ad delivery is unverified, and the ad-structure snapshot is ignored

**Fact.** `ad-check` answers "is this tag well-formed?". Nothing answers "did the ad
actually play, for how long, and did it match what the VMAP promised?"

**Evidence.** `bridge/adcheck.py` fetches the VMAP, unwraps the chain, and reports each
ad's status; the dashboard aggregates it per ad break
(`exoplayer_profiler_v4.html:1389`–`1446`). Beyond that:

- Search the dashboard for `fillRate`, `fill rate`, `creative`, `pod`, `companion` and
  `adDuration` — **zero matches** (the only `loadDurationMs` hits are chunk load
  timings, unrelated to ad duration).
- The library captures ad structure in `ADS/Snapshot` — `adGroupCount`, `adCount`,
  `adPositions`, `adStates` (`SchemaV3Event.kt:465`–`477`) — and the dashboard never
  reads it.
- There is no opportunity counting anywhere, so fill rate cannot be computed even in
  principle.

**Consequence.** The ad surface can tell you the creative server answered 200 and the
VMAP listed three ads. It cannot tell you whether two of them were requested and played
or whether the pod matched the expected structure. For CSAI, "the ad tag was fine but
the pod was short" is exactly the kind of finding an operator needs, and it is invisible
today. Note that some of it is derivable from what already exists — AD-tagged chunks
carry `contentKind = "AD"` (`ChunkRecord.kt:50`) and the FL SDK emits `ad_start` /
`ad_break_end` custom events, so *duration* is computable on the FL path even though it
is not computed. Creative identity, fill rate and companion ads are not derivable at all
and need new library-side capture.

### 3.9 Buffer health is not sampled — stall causality is inferred, not proven

**Fact.** The library records buffer depth only as a by-product of load callbacks. There
is no periodic buffer sampler.

**Evidence.** `library-agent-a/.../internal/PlaybackProfilerEngine.kt:559` and `:980`
read `eventTime.totalBufferedDurationMs` from load-event context;
`internal/model/SchemaV3Event.kt:340` carries `bufferMs`; no `BufferObserver` usage
exists anywhere in `library-agent-a/profiler/src/main/java/com/exoplayerprofiler`.

**Consequence.** A session can contain a multi-second stall and report "no buffer
samples in this session". The dashboard therefore cannot distinguish *buffer depletion*
from *network stall* from *decode stall* for that gap. This is the open question from
the 2026-12-05 playback test — whether a 9 s stall was caused by buffer depletion and
specifically by AFC skip — and it stays open on data grounds, not analysis grounds.

### 3.10 Dead configuration in the FL SDK

**Fact.** `PlaybackProfilerConfiguration.liveStreamUrl` is declared but nothing reads it.

**Evidence.** `fl-android-sdk/.../profiler/PlaybackProfilerConfiguration.kt:29` declares
`val liveStreamUrl: String? = null`. `LiveSink.kt` (259 lines) was **deleted** in commit
`44288eec8` ("PROF-100 wire profiler library into FL analytics module"). The
`toStandalone()` mapper (`PlaybackProfilerAnalyticsReporter.kt:309`–`322`) does not carry
`liveStreamUrl` across, and `registerFlSinks` (`:284`–`295`) only registers `UploadSink`.
The FL sample app sets `liveStreamUrl = "ws://localhost:9090/ingest"`
(`fl-android-sample-app/.../MainActivity.kt:106`).

**Consequence.** The sample app is configured for live streaming that does not exist. Any
operator watching for live events on port 9090 sees only the bridge's ADB logcat tail,
not app-originated ingest, and has no signal that the app's live path is inert.

### 3.11 Ad-check is manual, and its input never arrives on the FL path

**Fact.** The VMAP/VAST check runs one tag at a time on button press, and the event that
feeds it is not emitted by the FL SDK's IMA pipeline.

**Evidence.** The dashboard issues one `POST /api/ad-check` per click
(`exoplayer_profiler_v4.html:5782`). The library reads the tag from
`MediaItem.adsConfiguration` / `MediaItem.adsId`; the FL SDK's IMA CSAI pipeline sets
neither, so `ADS/TagRequested` is never emitted on that path. The Ads card and the
ad-break grouping exist (`exoplayer_profiler_v4.html:1389`–`1446`) but have no input.

**Consequence.** The ad feature is demonstrably working in the dashboard and
indistinguishable from dead code in the app that matters.

### 3.12 The Mac app cannot drive the device

**Fact.** The bridge can list ADB devices, select a target device and tail logcat. It
cannot launch an app, start playback, seek, or capture a screen.

**Evidence.** `bridge.py:1035` (`/adb-devices`), `bridge.py:1024` (`/select-device`).
No route performs an `adb shell am start`, an `input tap`, or a `screencap`.

**Consequence.** Every session in the 2026-12-07 test session was reached by manually
issuing `adb shell input tap 295 2219` to navigate the sample app's Built In Content
tab. That is fragile, non-reproducible, and burned real time.

### 3.13 No shareable artefact

**Fact.** The only export is a CSV of raw events.

**Evidence.** `exportCsv()` at `exoplayer_profiler_v4.html:5797`; no HTML, PDF or
Markdown export path exists.

**Consequence.** Sharing a finding means pasting screenshots or a CSV into a ticket. The
context that makes a diagnosis credible — verdicts, findings, device, timeline,
ad-check results — has to be reassembled by hand.

### 3.14 Redaction is invisible at review time

**Fact.** The SDK and library decide whether raw URIs survive redaction
(`captureRawLocal`, `liveRedaction = RAW`, `Redactor.redactUri`). The dashboard offers
no way to see both forms side by side.

**Evidence.** `library-agent-a/.../internal/redact/Redactor.kt:165` keeps an allow-list
of headers (`X-Cache`, `Age`, `CF-Cache-Status`, `Content-Type`, `Content-Length`,
`Accept-Ranges`); `Redactor.kt:168` applies it. No dashboard code reads both a raw and
a redacted variant of the same session.

**Consequence.** Before sending a session to a colleague or a customer you cannot
confirm what the recipient will actually see — and `uriRaw` alongside `uriRedacted` in
ad events is a real exposure.

### 3.15 A merged fix was lost — ad events are dropped at `STARTUP_ONLY` and `ERROR`

**Fact.** The library's capture filter does not keep the `ADS` category at the two
restrictive capture levels, even though that fix was written, reviewed and committed on
2026-12-05. The fix is **not present in `develop`**.

**Evidence.** The fix exists as commit `951e399` — *"feat(profiler): keep ADS category at
STARTUP_ONLY and ERROR capture levels"* — and today lives only on
`remotes/origin/agent-a/ads-capture-filter-always`. It is not an ancestor of `develop`
(`790a59e`), and the content is genuinely absent, not merely re-committed under a
different SHA:

```diff
# git diff develop 951e399 -- profiler/src/main/java/com/exoplayerprofiler/internal/CaptureFilter.kt
-    private val ALWAYS = setOf("SESSION", "ERROR", "DRM", "NETWORK", "MANIFEST", "TIMELINE")
+    private val ALWAYS = setOf("SESSION", "ERROR", "DRM", "NETWORK", "MANIFEST", "TIMELINE", "ADS")
```

`develop`'s `CaptureFilterTest` also asserts the *old* behaviour — `ADS` is absent from
`everyCategory` and from the `kept` set for both restrictive levels — so the test suite
currently locks in the regression rather than catching it.

**Consequence.** At `CaptureLevel.STARTUP_ONLY` or `CaptureLevel.ERROR`, every
`ADS/TagRequested` and `ADS/Snapshot` event is filtered out before it reaches the
session file. The Ads card and the ad-break grouping then have no input, and the
operator sees an empty card with no explanation. The FL sample app currently uses
`captureLevel = FULL` and therefore works by configuration luck; any consumer who
selects `STARTUP_ONLY` or `ERROR` — both of which `PlaybackProfilerConfiguration`
exposes — silently loses all ad data.

This is the same symptom family as §3.11 (empty Ads card on the FL path), but a
different cause and a different fix: §3.11 needs new capture, this needs a lost commit
restored.

**Note on the same merge.** The sibling T1/T3 fix (emit `ADS/TagRequested` with
`source = ad_load_error` only from `onLoadError`) *did* survive the squash —
`library-agent-a/.../internal/PlaybackProfilerEngine.kt:879`–`890` emits it from
`onLoadError`, and the `media_item` source is emitted from the timeline path at `:163`–
`183`. It is covered by `profiler/src/test/.../LoadEventMapperTest.kt`. So one fix was
lost and its neighbour was not — which is why this needs a content check rather than an
ancestry check.

---

### 3.16 The macOS app declares no dependencies and runs no tests automatically

**Fact.** `v4-fixes` has no dependency manifest and no CI configuration, while its
README tells the operator to install one dependency by hand.

**Evidence.** The repository root contains no `requirements.txt`, no `pyproject.toml`,
no `setup.py` and no `Pipfile`. There is no `.github/` directory, so the 174 Python
tests are only ever run by hand. `README.md:33` says `pip3 install websockets`, but the
app also needs `pywebview` for the desktop shell (`app.py:30`–`35`, with a browser
fallback when it is absent) and `ffprobe` on the machine. `bridge/ffprobe.py:32` hard-codes
`COMMON_FFPROBE_PATHS = ("/opt/homebrew/bin/ffprobe", "/usr/local/bin/ffprobe")` and
`find_ffprobe` (`:43`) resolves `FFPROBE` → `PATH` → those paths, with no install step.

**Consequence.** Three separate install requirements, one of them a system binary, and
none of them declared or version-pinned. On a machine without `ffprobe`, the ffprobe
feature fails at runtime rather than at install time. And the suite that guards all of
this never runs unless a human remembers to run it — which is a strange position for a
tool whose headline proposal (F2) is a CI gate.

---

### 3.17 Debug mode is on by default in the desktop app

**Fact.** The packaged macOS app enables pywebview's debug mode unless an environment
variable explicitly turns it off.

**Evidence.** `app.py:116`:

```python
debug = os.environ.get("EXOPROFILER_DEBUG", "1") == "1"
```

**Consequence.** The default is `"1"`, so debug is **on**. That enables the inspector and
verbose logging inside the app window for every user of the shipped application, and it
inverts the usual convention — the variable reads as "set it to disable", which no one
will guess. The default should be off, with `EXOPROFILER_DEBUG=1` as the opt-in.

---

### 3.18 The FL SDK's AFC-skip change is committed without a test

**Fact.** The FL SDK commit `44288eec8` includes an AFC-skip reporting path that has no
test coverage.

**Evidence.** `fl-android-sdk/.../profiler/internal/PlaybackProfilerAnalyticsReporter.kt:195`–`:210`
handles `AdTrackingEvent.AD_SKIPPED_AFC_POLICY` and calls `reportAfcSkip`, emitting
`ad_skipped_afc_policy`. A search of
`fl-android-sdk/library/fl-android-analytics/src/test/` for `AD_SKIPPED_AFC_POLICY` or
`ad_skipped_afc` returns **zero matches**.

**Consequence.** The AFC-skip path was carried into a commit while the standing
instruction for this work was not to commit it without verification. The library side
does have an AFC marker — the dashboard computes an AFC count from the ad-break list
(`exoplayer_profiler_v4.html:1390`) — but the FL SDK's own reporting of it is unverified
and untested, and it is the piece that would let the tool distinguish an AFC skip from
an ad break with certainty.

---

### 3.19 Two files named `bridge.py` sit at different levels of the same repo

**Fact.** The repository has both `bridge.py` (root) and `bridge/bridge.py` (package).

**Evidence.** The root file is a 20-line shim (`bridge.py:1` — *"Compatibility shim so
running `python3 bridge.py` works seamlessly"*) that re-exports `main` from
`bridge.bridge`. The real module is `bridge/bridge.py` (1718 lines).

**Consequence.** Minor but a real footgun: `python3 bridge.py` and
`python3 -m bridge.bridge` are different entry points, an import of `bridge` resolves
to the package while `import bridge` from the repo root resolves to the shim module,
and a reader looking for "the bridge" finds two candidates. It also interacts with F2:
a new `bridge/cli.py` sits next to a root-level `bridge.py`, which is exactly the
ambiguity the CLI would inherit.

---

### 3.20 No failure clustering

**Fact.** Every session is analysed in isolation. Nothing groups sessions that failed the
same way.

**Consequence.** Fifty sessions where thirty fail identically produce thirty separate
investigations. There is no signature concept and no "30 of 50 share signature X" view.

---

### 3.21 The captured `isLive` is not yet a usable authority

**Fact.** The library records `isLive` on every manifest refresh, and the dashboard is
invited to trust it (§3.5). A real session shows that the recorded value is **wrong for
VOD** and that the refresh carrying the content manifest's facts is often never emitted.

**Evidence.** Two runs of the same FL sample-app asset (built-in content "Google IMA CSAI
Pre - Mid-roll - DASH VOD", 2026-12-08, 65 s) were captured, and **both** contain exactly
two `MANIFEST/Refresh` events. Run 1 is the redacted session `fdea5f87-2e07-4030-9356-
1253941b1d9a`; run 2 is the raw session `152ff34d-3aff-45a9-8ebb-a07825935126`:

| Session | tMs | contentKind | `isLive` | `manifestType` | periodCount |
|---|---|---|---|---|---|
| `fdea5f87` (run 1) | 27 | CONTENT | **true** | **null** | 1 |
| `fdea5f87` (run 1) | 454 | AD | false | DASH | 1 |
| `152ff34d` (run 2) | 51 | CONTENT | **true** | **null** | 1 |
| `152ff34d` (run 2) | 618 | AD | false | DASH | 1 |

The content is a DASH **VOD** (`tears.mpd`, requested at tMs 343 in run 1 and tMs 531 in
run 2). Three separate defects sit in one function
(`PlaybackProfilerEngine.kt:223`–`296`):

1. **`isLive` is computed from the window that happens to be current**
   (`:233`, `window.isLive() || window.isDynamic`). At the content refresh the current
   window was the IMA ad placeholder, whose timeline is dynamic — so a VOD session
   reports live.
2. **The refresh fires before the manifest is parsed.** The content manifest request
   starts 316 ms *after* the refresh in run 1 (343 vs 27) and 480 ms after it in run 2
   (531 vs 51); `attachedPlayer?.currentManifest` was still null, so `manifestType`,
   `minimumUpdatePeriodMs` and `timeShiftBufferDepthMs` are all null.
3. **The one-VOD-refresh-per-session guard is global, not per content kind**
   (`hasEmittedVodManifestRefresh`, `:159`, `:241`–`:243`). The **ad** manifest's refresh
   (`isLive: false`) consumed the session's single VOD refresh slot, so the content's own
   refresh — the one that would have carried the content manifest's facts — was never
   emitted.

The consequence is visible in the session's own timeline: **19 manifest load requests**
— the one content DASH manifest plus the ad's HLS playlists, three per ad break across
six ad breaks (18 in total) — produce **2 refresh events**, neither of which describes the
content manifest. The 5–6 `TIMELINE/PeriodTransition` events in the same sessions are all
`contentKind: AD` with `periodId: null`, `periodStartMs: 0` and
`previousPeriodEndMs: null`, so the dashboard's existing period-join rule (§3.7, F10)
has nothing to compare and reports nothing.

**Consequence.** A dashboard that classifies live-vs-VOD from "any refresh says live"
mislabels this VOD as live. One that takes "the last refresh wins" gets the right answer
for the wrong reason — it is reading the **ad** manifest. And the DVR window and refresh
cadence that F8 wants to draw have no content-side data to draw: the only content refresh
in this session carries nulls.

**This changes F8 Part 1.** `isLive` can only become the authority once the library
records it correctly (**D9**). Until then the dashboard must prefer a refresh that
carries a parsed manifest, ignore ad refreshes, and fall back to the session-id
heuristics otherwise.

---

### 3.22 The VMAP/VAST check was unreachable for every uploaded session

**Fact.** The dashboard's ad check works and the bridge's endpoint answers correctly, but
no session uploaded from an app could ever be checked. The session JSON never carried
the raw tag URL, and the bridge refuses to fetch a redacted tag.

**Evidence.** The bridge's ad check looks the tag up by `uriHash` and needs `uriRaw`:

```python
# bridge/adcheck.py — the check is refused without the raw URL
"Raw URLs are removed from redacted sessions. Capture the session on a debug device with raw live streaming."
```

The library had **no raw sink**. `FileSink.onEvent` serialised every event with
`EventJsonWriter.eventToJson(event)`, whose `includeRaw` parameter defaults to `false`
(`EventJsonWriter.kt:86`), and the engine created only the redacted sink
(`PlaybackProfilerEngine.kt:1199`). The raw sink that `FileSink`'s own docstring
describes — *"Raw variants only exist for debug builds"* — was never instantiated, and
even a `redacted = false` sink ignored the flag when serialising.

The 2026-12-05 VMAP check worked because that session arrived through a different path:
its file was named `session_live_20261205_101934.json`, and the bridge derives
`redacted = not raw_seen` for live-ingest sessions (`bridge.py:1247`–`:1259`). That path
no longer exists — the FL SDK's `LiveSink.kt` was deleted in `44288eec8` and the
`liveStreamUrl` knob is inert (**D1**) — so the HTTP upload is now the only path, and it
has never carried raw URIs.

**Consequence.** The ad feature looked alive in the dashboard and was dead on the path
that matters: every uploaded session was refused by its own checker. The Ads card showed
the redacted URL and a **check VMAP** button that could only ever answer *"Raw URLs are
removed from redacted sessions."*

**Status: fixed (2026-12-08), library `7ce2d8c`.** The library now has a real raw sink:
`FileSink` serialises with `includeRaw = !redacted`, the engine creates a raw sink only
for a debuggable build with `captureRawLocal` on and a **loopback** `uploadUrl`, and the
public sinks receive exactly one session JSON — the raw one in that case, the redacted
one otherwise. The redacted file is still written and still owns the journal, so a
session is recovered once and a token never leaves the device.

**What this changes in the plan.** Any feature that has to fetch something from a URL
recorded in the session — the existing ad check, and F9's manifest fetch — depends on
this raw delivery. The rule to carry forward: *a bridge-side fetch is only possible for a
session captured in a debuggable build with a loopback upload endpoint.* A session
uploaded from a colleague's machine, or from a release build, cannot be fetched on
request at all.

---

### 3.23 The media format of each chunk was never captured

**Fact.** The session file records *that* a chunk was loaded, how long it took and how many
bytes it carried — but never **what it contained**. There is no codec, no resolution, no
frame rate and no bitrate on any chunk. The dashboard's Quality card can only show the
rendition the player *selected* (`TRACKS/Changed`), and the Manifest card can only show
what the manifest *declared*. Neither is the format the chunk was actually delivered in.

**Evidence.** The engine built its chunk record from `MediaLoadData` only:

```kotlin
// PlaybackProfilerEngine.kt — before the fix
val codec = mediaLoadData.trackFormat?.sampleMimeType
val width = mediaLoadData.trackFormat?.width
val height = mediaLoadData.trackFormat?.height
val frameRate = mediaLoadData.trackFormat?.frameRate
val bitrate = mediaLoadData.trackFormat?.bitrate
```

Media3 does not populate `MediaLoadData.trackFormat` for the sources that matter here.
On a device run against the FL sample app's **Built In Content** tab (progressive MP4 with
Google IMA CSAI HLS ads) every media load reported a **null** `trackFormat`, so all five
fields were null on every chunk. A second, subtler problem: when a load *does* carry a
format, that format can be a **rendition** format — it names the sample mime type but has
no resolution, frame rate or bitrate, so it cannot describe the media on its own.

A third problem compounded both: Media3 reports `C.TRACK_TYPE_UNKNOWN` as **-1** and
`C.TRACK_TYPE_DEFAULT` as **0**, and the old code compared only against `UNKNOWN`, so a
load with track type `0` was treated as a *known* track type and the chunk's track type
was left as `UNKNOWN` instead of being derived from the mime type.

**Consequence.** An ad-versus-content format mismatch — the 640x360@30 ad in a
1920x1080@60 stream — was invisible. It is exactly the kind of finding an operator
wants when a picture-quality complaint is about the ad and not the content, and no
amount of reading the manifest or the track selection would have revealed it, because
neither is what the decoder was handed.

**Status: fixed (2026-12-13), library `93e4959`.** See F14.

---

## 4. The plan

### 4.0 Conventions

- Effort scale: **XS** ≤ 0.5 d · **S** ≤ 1 d · **M** ≤ 3 d · **L** ≤ 1 w.
- Every feature adds tests in the same commit as its code. The v4-fixes baseline is
  **174 Python tests**; the library baseline is **94**; the FL SDK baseline is **20**.
- No FL repo (`fl-android-sdk`, `fl-android-sample-app`) is pushed without explicit,
  per-repo, per-push approval from the user. Commits to those repos are local only
  unless the user says otherwise.
- Each phase below is a separate design → implementation cycle. This document is the
  roadmap, not the approval.

---

### 4.1 Phase 0 — Repair the pipeline and make existing capability reachable (D0, D8, F1, F2)

**Why first.** D0 is silent data loss with a known-good commit waiting to be restored.
F1 and F2 are small and both monetise code that already exists and is already tested.
D8 ensures the suite that guards all of this runs automatically. No new architecture is
introduced, so the risk is low and the payoff is immediate: ad data back, a verdict, and
a CI gate.

#### D0 — Restore the lost `ADS` capture fix

**What.** Re-apply commit `951e399` (`origin/agent-a/ads-capture-filter-always`) onto
`develop`, or make the equivalent change directly:

- `profiler/src/main/java/com/exoplayerprofiler/internal/CaptureFilter.kt` — add
  `"ADS"` to `ALWAYS`.
- `profiler/src/test/java/com/exoplayerprofiler/internal/CaptureFilterTest.kt` — add
  `"ADS"` to `everyCategory` and to the `kept` set for both restrictive levels.

**Acceptance.**
- `CaptureFilter.allows(CaptureLevel.STARTUP_ONLY, "ADS", afterFirstFrame = true)` is
  `true`.
- `CaptureFilter.allows(CaptureLevel.ERROR, "ADS", afterFirstFrame = false)` is `true`.
- A session captured at `STARTUP_ONLY` contains its `ADS/TagRequested` event.

**Tests.** The existing `CaptureFilterTest` changes from asserting the regression to
asserting the intended behaviour. Run the full library suite: the baseline is **94
tests**, and the count should not change — these are modified expectations, not new
tests.

**Effort.** XS.

**Push policy.** `library-agent-a` is the team's own repo and `develop` is the
integration branch. Per `REPOS.md` §3 the normal path is branch → push → PR → squash.
Restoring a lost fix by direct fast-forward to `develop` has precedent (2026-12-06),
but a PR is cleaner because it makes the loss visible in history.

---

#### D8 — Dependency manifest and CI for the Python suite

**What.** Declare the runtime dependencies and run the test suite on every commit.

*Dependencies.* Add a `requirements.txt` (or `pyproject.toml`) declaring `websockets`
(pinned) and `pywebview` (pinned, marked optional for the browser fallback), and
document the `ffprobe` system-binary requirement — including how to install it and
that the ffprobe feature degrades without it. Consider a `requirements-dev.txt` for the
test-only dependencies.

*CI.* Add `.github/workflows/tests.yml` running `python3 -m unittest discover -s tests
-p 'test_*.py'` on the supported Python versions, plus a step that installs `ffprobe`
if the ffprobe tests need it. The suite is 174 tests and takes ~19 s, so this is cheap.

**Acceptance.**
- A clean checkout plus `pip install -r requirements.txt` plus `python3 -m unittest
  discover -s tests` passes.
- The README's install section matches the manifest.
- A deliberately failing test turns the CI check red.

**Tests.** The suite is the test. Add a check that the manifest covers every third-party
import the bridge makes, so the next dependency cannot be forgotten.

**Effort.** S.

---

#### F1 — Verdict strip, ruleset editor, chunks table

**What.**
A "Verdict" strip under the KPI cards showing each rule's `pass` / `fail` / `n/a`,
its threshold and the measured value, with a link into the events that caused a failure.
A ruleset editor (JSON textarea, validated against `analysis.validate_rules`, saved to
named rulesets). A chunks table backed by the existing `/chunks` endpoint with its
existing filters and CSV export.

**Where.**
`dashboard/exoplayer_profiler_v4.html` — new `renderVerdictStrip()` alongside
`renderFindingsStrip()` (`:4310`), new `renderChunksTable()`, fetch calls to
`/api/v3/sessions/<id>/analysis` and `/api/v3/sessions/<id>/chunks`.
`bridge/bridge.py` — add a ruleset read/write route (e.g.
`GET/POST /api/v3/rulesets`) so saved rulesets persist rather than living in
`localStorage`.

**Depends on.** Nothing. Both endpoints exist.

**Acceptance.**
- A session with a 3.2 s startup and a failing rule shows `FAIL` with the measured value
  and the threshold.
- A ruleset saved in the UI survives a page reload and applies to the next session
  opened.
- The chunks table filters by `errorsOnly`, `gapsOnly`, `slow`, `track`, `outcome`,
  `kind` and free-text, and its CSV matches the endpoint's CSV byte for byte.

**Tests.** Python: ruleset round-trip and authorisation on the new route. Dashboard:
assert the strip renders `n/a` (not `fail`) for a rule whose inputs are absent — the
distinction already exists in `analysis.evaluate_rules` and must not be flattened.

**Effort.** S.

---

#### F2 — CLI `check` with exit codes

**What.**
A headless entry point that evaluates a session file against a ruleset and exits
non-zero on failure:

```
python3 -m bridge.cli check session.json --rules rules.json --fail-on error
python3 -m bridge.cli check session.json --format json
```

**Where.**
`bridge/analysis.py` — no change; the rules engine is already pure.
New `bridge/cli.py` with `check` (and later `report`, `compare`) subcommands, reusing
`bridge/analysis.py` unchanged — it is already pure and deterministic, which is exactly
why it was written that way. Add `bridge/__main__.py` so `python3 -m bridge` works.

**Acceptance.**
- `check` on a session with no errors exits `0`; with one error and
  `--fail-on error` exits `1`.
- `--format json` emits machine-readable output suitable for a CI artefact.
- A malformed ruleset exits `2` with the same message `analysis.validate_rules`
  produces — one source of truth for validation.
- The CLI is reachable as `python3 -m bridge check …` and does not collide with the
  root-level `bridge.py` shim (§3.19).

**Tests.** Python: table-driven cases over `bridge/tests/`, one per rule type, plus
exit-code and malformed-input cases.

**Effort.** S.

---

### 4.2 Phase 1 — Fleet view (F3, F4)

**Why.** These two together are what make the tool usable across a release rather than
within one session. F4 without F3 has nothing to compare; F3 without F4 is a nicer file
browser.

#### F3 — Session index and cohort table

**What.**
A persistent index of every session the bridge has seen, with the metadata that makes
sessions comparable and groupable: session id, device (manufacturer/model/API), package
name, app version, content id, started-at, duration, event count, VST, rebuffer ratio,
error count, ad-break count, and the computed verdict. A cohort table in
`dashboard/index.html` sortable and filterable by any of those columns, with a KPI
roll-up (VST p50/p95, rebuffer ratio mean, error rate) over the filtered set.

**Where.**
`bridge/bridge.py` — a sidecar index file (JSON Lines or SQLite) beside the upload
directory, written in the same place sessions are saved, keyed by session id and
idempotent on re-upload.
New `bridge/index_store.py` for read/write, so `bridge.py` does not grow further.
`bridge/bridge.py:1020` — extend `/uploaded-files` to return index rows, or add
`GET /api/v3/sessions/index`.
`dashboard/index.html` — replace the filename list with the cohort table
(`renderUnifiedSessions()` at `:797` is the insertion point).

**Acceptance.**
- A session uploaded twice appears once in the index.
- The cohort table filters to "device = X, app version = Y" and shows p50/p95 VST over
  that set.
- Index rows survive a bridge restart.

**Tests.** Python: index write/read/idempotency/restart, aggregation correctness
(p50/p95 on a known set), and an empty-set case.

**Effort.** M.

---

#### F4 — A/B cross-session diff

**What.**
Select two sessions and compare them: a KPI delta table (VST, rebuffer ratio, error
count, dropped frames, chunk count, ad breaks), overlaid timeline lanes where both
sessions share a time axis, and a list of event categories present in one and absent in
the other. Given a baseline session, a one-click "compare against baseline" action.

**Where.**
`dashboard/exoplayer_profiler_v4.html` — a diff mode alongside the existing session
switcher (`:4152`), reusing the existing lane renderers by drawing a second series into
the same canvas rather than duplicating lane code.
`dashboard/index.html` — "compare with…" action on a cohort row, carrying the baseline
session id into the profiler view.

**Depends on.** F3 (the index must expose which sessions are comparable and their
stored baselines).

**Acceptance.**
- Two sessions of the same content show a VST delta and a rebuffer-ratio delta.
- Lanes render both series with a legend and do not double the DOM cost.
- A category present only in session B is listed in the diff.

**Tests.** Dashboard: the diff view against a fixture pair of sessions with known
deltas, asserted against values computed independently from the fixture.

**Effort.** M.

---

### 4.3 Phase 2 — Provable causality (F5)

#### F5 — Buffer Health lane and library buffer sampler

**What.**
The single most valuable feature for streaming diagnosis, because it turns stall causes
from inference into proof.

*Library side (`library-agent-a`):* a `BufferObserver` attached to the player, emitting a
periodic buffer-health event — buffered duration (ms), buffered percentage, target
buffer size, download rate vs render rate — at a bounded cadence (recommended 500 ms)
and only while the session is active. This must respect `maxEventsPerSession` and
`CaptureFilter`, and must be redacted like any other event.

*Mac side (`v4-fixes`):* a new `BUFFER HEALTH` lane showing buffer depth over time
against target buffer, with rebuffer intervals shaded, and stall-cause attribution
upgraded from "correlated with a failed chunk" to "buffer was depleted below target at
time T, recovered at T+n".

**Where.**
`library-agent-a/profiler/src/main/java/com/exoplayerprofiler/internal/PlaybackProfilerEngine.kt`
— attach observer, emit events.
`library-agent-a/profiler/src/main/java/com/exoplayerprofiler/internal/model/SchemaV3Event.kt`
— new event fields.
`library-agent-a/profiler/src/main/java/com/exoplayerprofiler/internal/json/EventJsonWriter.kt`
— serialise (the writer is hand-rolled; keep its style).
`v4-fixes/dashboard/exoplayer_profiler_v4.html` — new lane, new stall-cause rule.
`v4-fixes/bridge/schema.py` — normalise the new event for older schema variants.

**Depends on.** Nothing on the Mac side. Library change is independent and can land
first.

**Acceptance.**
- A session with a 9 s stall now contains buffer samples covering the stall interval and
  the dashboard attributes a cause with the measured buffer depth at stall onset.
- A session with no stall does not emit buffer samples outside the active window.
- Buffer sampling respects the event cap: a 10-minute session at 500 ms cadence does not
  blow `maxEventsPerSession` — if it would, the sampler must down-sample rather than
  truncate the session.

**Tests.** Library: unit tests for the sampler (cadence, cap behaviour, no emission
when idle) and for the new writer fields. Mac: a fixture session with buffer samples
yields the expected stall cause.

**Effort.** M (split roughly M/2 each side).

**Note.** This feature is the one that would have closed the AFC-skip stall question
during the 2026-12-05 test. It is worth doing before the ad work (F11, F12) for that reason.

---

### 4.4 Phase 3 — Drive the device and share the result (F6, F7)

#### F6 — Device control API

**What.**
A control surface so the Mac app can drive playback instead of the operator issuing
`adb` commands by hand: list devices, select device, launch an application, start
playback of a URL, seek to a position, capture a screenshot, and pull a bounded logcat
window.

**Where.**
New `bridge/adb_control.py` — a thin, allow-listed wrapper over `adb`. Every action
must be constrained: package and activity names from an explicit allow-list, URLs
validated, seek positions bounded, logcat windows bounded in size and time.
`bridge/bridge.py` — `POST /api/v3/device/control` with an action enum.
`dashboard/exoplayer_profiler_v4.html` — a control strip: pick device, pick content,
play / pause / seek.

**Safety.** This bridge executes commands on a connected device. It must not be a
general-purpose command executor. Constraints: explicit action enum (no shell string
pass-through), package allow-list, no arbitrary shell, no filesystem writes on the
device, bounded output, and every invocation logged locally.

**Acceptance.**
- From the dashboard: select emulator, launch the FL sample app, navigate to Built In
  Content, play a title — with no manual `adb shell input tap`.
- A disallowed package name is refused with a clear error.
- All actions appear in the bridge log.

**Tests.** Python: action validation and allow-list refusal for each action; URL
validation; logcat window bound. Device behaviour verified in a manual emulator pass.

**Effort.** M.

---

#### F7 — Shareable one-page report

**What.**
Export the current session as a single self-contained HTML file: header (session id,
device, app, duration), KPI row, verdict strip, findings, diagnosis, a rendered timeline
image, the ad-check results, and the ruleset that was applied. Openable in any browser,
no server needed, embeddable in a ticket or an email.

**Where.**
`dashboard/exoplayer_profiler_v4.html` — a `buildReport()` that serialises the current
state plus a canvas snapshot (`toDataURL` of the timeline canvas).
`v4-fixes/reports/report_template.html` + `v4-fixes/reports/report.css` — the template.
A bridge route is unnecessary; the export can be produced client-side and downloaded.

**Acceptance.**
- The exported file renders offline with no network access and no external assets.
- It contains the verdict, the findings and the timeline image.
- Redaction state is stated explicitly in the header ("redacted" / "raw capture"), and
  raw URIs are included only when the session is not redacted.

**Tests.** A fixture session produces a report containing the expected sections; a
snapshot test on the HTML structure.

**Effort.** S.

---

### 4.5 Phase 4 — Depth (F8–F13)

**Why, and in what order.** This phase is one continuous piece of work seen from
several angles: the live/DVR story the tool does not currently tell. The order follows
the data, not the ambition.

1. **F8** — the session file already holds the manifest facts. Read them, use `isLive`
   as the authority for live-vs-VOD, and draw the DVR window and the observed refresh
   cadence. No network, no library change, and the dashboard stops guessing.
2. **F9** — give the operator a Manifest card to act on: one card for VOD, a list of
   manifest items for live, each with a **Fetch** button. The bridge fetches and
   validates **only** when that button is pressed, reusing the ad check's SSRF guard.
3. **F10** — with a manifest in hand, judge period continuity: gaps, overlaps,
   transitions, and whether a transition was crossed cleanly or badly. The profiler
   gets an option to go looking for these issues deliberately.

F11–F13 (the ad work and the redaction/clustering work) are independent of this chain
and can run in parallel with it. **F14** (the per-chunk media format facts) is
independent of the chain as well, and is implemented.

**Status (2026-12-08).** Part 1 is implemented in the dashboard: live-vs-VOD is read
from the captured manifest refresh (`sessionLiveness()`), preferring a content refresh
that carries a parsed manifest, and a new **Manifest card** shows the captured facts
(dashboard commit `0720be7`). Part 1's rule is now trustworthy because **D9 landed** in
the library (`f29e1fd`) and was **verified on a device on 2026-12-09**: session
`ea0a99b5-e04d-4a69-bf4d-e4c70786f1a9` carries a content `MANIFEST/Refresh` with
`manifestType: DASH` and `isLive: false`, and the card classifies it **VOD · captured**.
Parts 2 and 3 (DVR band labelling against the declared depth, and the refresh-cadence
flags) are not implemented yet — and the DVR fields can only be proven against a live
stream, because a VOD has no live window and a static MPD declares neither
`minimumUpdatePeriod` nor `timeShiftBufferDepth`.

#### F8 — Read the captured manifest fields, and label live/VOD from them

**What.**
The first half of this work needs no network access and no library change. The session
file already contains the manifest facts. The dashboard reads them, uses `isLive` as the
authority for live-vs-VOD, and draws the DVR window and the observed manifest-refresh
cadence in the timeline.

*Part 1 — classification (S).* Read `isLive` from the `MANIFEST/Refresh` events and use
it as the authority for live-vs-VOD. The existing heuristics — session id `live-`
prefix, package name `live-adb`, URL `?live=1` (`exoplayer_profiler_v4.html:6237`) —
survive as **fallbacks** for sessions that carry no manifest event at all (older schema
variants, and the bridge's own logcat-derived sessions, which are manufactured with
`packageName: "live-adb"` and are exactly what those heuristics were written for).
Expose the result as a session-level badge and carry it through the report header.

**The rule has to be sharper than "the last refresh wins", and that comes from §3.21.**
The recorded `isLive` is not yet trustworthy:

- consider only **content** refreshes — an ad manifest's refresh describes the ad, not
  the stream;
- prefer a refresh that carries a **parsed manifest** (`manifestType` not null), because
  a refresh emitted before the manifest was parsed has null DVR fields and a placeholder
  window's liveness;
- when no such refresh exists (the common case today, §3.21), fall back to the session-id
  heuristics and mark the session's live state as **inferred** rather than captured.

**D9 must land before `isLive` can be trusted.** It is listed in §4.6 as a defect because
it is a bug in the library, not a dashboard decision: the refresh fires before the
manifest is parsed, `isLive` is read from the current window (which during an IMA
session is the ad placeholder), and the one-VOD-refresh guard is global, so an ad refresh
consumes the content's slot. Fixing it is XS–S and unblocks the rest of F8.

*Part 2 — DVR window in the timeline (S).* The dashboard already draws a live-window
band from `liveWindowStartMs` / `liveWindowEndMs` inside the TIMELINE lane's draw
function (`tlDraw`, `:3417`–`:3720`). That work is kept and extended rather than
replaced:

- label the band with the **declared** DVR depth (`timeShiftBufferDepthMs`) next to the
  **observed** window length (`liveWindowEndMs - liveWindowStartMs`), and flag the case
  where the observed window is shorter than the stream claims;
- show the live-edge distance — how far the playhead sits from `liveWindowEndMs` — as a
  marker on the same band;
- give the band a lane of its own rather than leaving it buried in the timeline draw
  function, so it is legible in a screenshot.

*Part 3 — manifest refresh cadence (S).* The observed cadence is the interval between
consecutive `MANIFEST/Refresh` events; the declared cadence is `minimumUpdatePeriodMs`.
Compare them and flag:

- observed interval consistently longer than declared (the packager is refreshing less
  often than it promises — the usual cause of "the live edge stutters");
- observed interval shorter than declared (over-refreshing; usually harmless but a
  signal of a misconfigured packager);
- `periodCount` going **backwards** between refreshes, or staying flat across several
  refreshes on a live stream (the manifest is not advancing).

All three are computed from data already in the session file.

**Where.**
`v4-fixes/dashboard/exoplayer_profiler_v4.html` — the classification change at `:6237`,
the DVR window band at `:3703`, the refresh-cadence overlay, and the new badge.
`v4-fixes/bridge/schema.py` — normalise the `MANIFEST/Refresh` fields for schema
variants that predate them (`normalise_event`, `schema.py:449`).
No library change is required for Part 1 or Part 3. Part 2 may need one extra field if
live-edge distance cannot be derived from what is captured. D9 is a library change, but
it is a *correction* of an existing field, not a new one.

**Acceptance.**
- A live session uploaded from a real app — ordinary session id, real package name —
  is classified as live and shows the live badge, with no reliance on the id.
- A VOD session whose manifest says `isLive: false` is classified as VOD even if its
  id happens to start with `live-`.
- A VOD session whose only refresh reports `isLive: true` before the manifest was
  parsed (the §3.21 case) is **not** classified as live; the badge says the live state
  is inferred.
- The DVR band shows the observed window length against the declared depth, and a
  window shorter than the declared depth is flagged.
- A session whose manifest refresh interval drifts from `minimumUpdatePeriodMs` is
  flagged, with the measured interval.

**Tests.** Dashboard: fixture sessions — one live (captured `isLive: true`, id not
prefixed `live-`), one VOD, one pre-`MANIFEST/Refresh` legacy session, one with a
refresh cadence that drifts, and one reproducing the §3.21 case (a content refresh with
`isLive: true` and a null `manifestType`) — assert correct classification, band
labelling and cadence flagging for each.

**Effort.** S.

---

**Status (2026-12-08).** Part 1 is implemented as the **read-only** Manifest card in the
dashboard (`manifestFacts()`, `sessionLiveness()`, `renderManifestPopover()`, dashboard
commit `0720be7`): it lists every manifest refresh — kind, type, liveness, period count,
DVR window, declared update cadence and depth, observed refresh interval — and every
manifest the session requested.

**Status (2026-12-13).** Parts 2 and 3 (the DVR band labelled against the declared
depth, and the refresh-cadence flags) are **not implemented**, and they cannot be
finished against the content available here: the DVR window, `minimumUpdatePeriod` and
`timeShiftBufferDepth` are **live-only** attributes, and the only content that plays in
this environment is a VOD, which declares none of them. The Manifest card also gained the
per-chunk **media format** table and the ad-versus-content format flag (F14).

**D11 was found and fixed here (2026-12-13).** The card was classifying a **VOD** session
as **live**, because it took `isLive` from a content refresh that carried no
`manifestType` — a refresh that fired before the manifest was parsed and therefore
described the placeholder window. That is the §3.21 case the plan says must not be
classified as live. An unparsed refresh is no longer authoritative: the session-id
heuristics decide and the badge reads **VOD · inferred** for session
`d969cb7d-f019-473e-81ae-800628b5489b`, which is what the session actually is.

#### F9 — Manifest card, and a bridge that fetches only on request

**What.**
A **Manifest card** in the dashboard gives the operator the manifest the session
followed, and a **Fetch** button that asks the bridge to fetch and validate it. Nothing
is fetched automatically — the bridge makes an outbound request only when the button is
pressed.

*Part 1 — the card (S/M).* The card's shape depends on the classification from F8:

| Classification | Card shape |
|---|---|
| **VOD** | A single card for the one manifest the session followed, with one **Fetch** button. |
| **Live** | A **list** of manifest items — one per manifest the session followed, ordered by first appearance — each with its own **Fetch** button. |

Each item shows what is already known without any network access: the manifest URL
(redacted as the session recorded it), `manifestType` (DASH/HLS), `isLive`, the period
count at the last refresh, the observed refresh cadence and the declared
`minimumUpdatePeriodMs`, the DVR window bounds and the declared depth. A fetched item
then shows the validation verdict and the findings, with a link into the timeline.

The card is built in the same shape as the existing Ads card
(`exoplayer_profiler_v4.html:1389`–`1446`), so the two read the same way.

*Part 2 — the bridge endpoint (M).* `POST /api/v3/sessions/<id>/manifest-check`, with
the body naming the manifest item to fetch (by URL or by index):

1. resolve the manifest URL from the session's chunk records or its
   `MANIFEST/Refresh` events;
2. **reuse the SSRF guard from `bridge/adcheck.py`** — the same resolution, the same
   private-address refusal, the same scheme allow-list;
3. fetch with a bounded timeout and a bounded response size;
4. validate the document with the rule sets that already exist in this workspace as the
   `dash-inspector` and `hls-inspector` skills;
5. cache the result per (session, manifest URL) and return it.

*Part 3 — validation rule sets (M).* Port the rule sets rather than re-derive them;
that is the entire reason to do this now. DASH: period continuity (overlap,
out-of-order, negative duration, `startTime` going backwards), `SegmentTemplate` timing
math (`timescale`, `duration`, `startNumber`), DVR window bounds, `EventStream`
SCTE-35 signalling. HLS: ad-marker defects (`CUE-OUT` without `CUE-IN`,
`EXT-X-DATERANGE` mapping), media-sequence and discontinuity-sequence continuity,
DVR window bounds. Write them as data so they can be shared with the SDK team the same
way `bridge/analysis.py` rules are.

**Where.**
`v4-fixes/dashboard/exoplayer_profiler_v4.html` — the Manifest card, the Fetch button,
the per-item result rendering.
New `v4-fixes/bridge/manifest.py` — resolve, fetch (SSRF-guarded, same posture as
`bridge/adcheck.py`), parse, evaluate.
New `v4-fixes/bridge/manifest_rules.py` — the embedded DASH/HLS rule sets, ported from
the `dash-inspector` / `hls-inspector` skills.
`v4-fixes/bridge/bridge.py` — the new route, reusing the existing session-lookup helper
(`bridge.py:783`) and the chunk-row extractor (`bridge/chunks.py`).

**Safety.** The bridge fetches a URL derived from session data, so it must reuse the
existing SSRF guard rather than introducing a second one, and it must not fetch
`ssai://` or non-HTTP schemes. The fetch happens only on an explicit request; there is
no automatic or background fetching. Responses are size- and time-bounded and the
result is cached, so a repeated button press does not re-fetch.

**Acceptance.**
- Given a session whose manifest has overlapping DASH periods, pressing **Fetch** on
  the Manifest card reports the overlap and marks the corresponding timeline region.
- Given a session whose HLS playlist has a `CUE-OUT` without a matching `CUE-IN`, the
  card reports the unmatched marker.
- A VOD session shows exactly one manifest card with one Fetch button; a live session
  shows a list, and each item fetches independently.
- A manifest URL pointing at a private address is refused, consistent with `adcheck.py`
  and the `ffprobe` endpoint.
- Opening a session issues **no** outbound request from the bridge.

**Tests.** Python: rule-set unit tests over fixture manifests (one per defect class),
plus SSRF refusal cases and a cache-hit case. Dashboard: fixture sessions asserting
the VOD-single-card and live-list shapes, and that the Fetch button is the only
trigger.

**Effort.** S/M (card) + M (bridge endpoint and rule sets).

---

**Status (2026-12-13).** Part 1 is implemented and the bridge endpoint is in place.

- The Manifest card lists every manifest the session requested, each with its own
  **Fetch & validate** button on the **left** of the row, and the fetch is on request
  only — the bridge makes **no** outbound request other than the VMAP/VAST ad check
  until a button is pressed.
- The endpoint is `POST /api/manifest-check` (`{sessionId, manifestIndex}`). It reuses
  the **SSRF guard from `bridge/adcheck.py`** — the same resolution, the same
  private-address refusal, the same scheme allow-list — and it never fetches an HLS or
  DASH manifest proactively.
- Ad/content labelling of the manifest rows is by **URL pattern**
  (`dclk_video_ads|googlevideo.com|redirector.gvt1.com` → AD; `.mpd` → CONTENT), with
  the **Refresh timeline** as the fallback when the pattern does not match.
- A fetch failure shows `FETCH FAILED · HTTP <status>: <reason>`.
- **Part 3 (the DASH/HLS rule sets) is not implemented.** The rule sets are not yet
  ported from the `dash-inspector` / `hls-inspector` skills.
- **Known limit:** a Google IMA signed redirect URL
  (`redirector.gvt1.com/.../dclk_video_ads/...`) **always** fetches as HTTP 403,
  because the signed URL expires once the ad has played. The content manifest
  (`tears.mpd`) fetches fine, HTTP 200. An ad manifest can therefore be *listed* but not
  *validated* after the fact.

---

#### F10 — DASH period-gap / period-transition analysis, and a profiler option to find it

**What.**
A dedicated analysis that answers one question: **did the live stream's period
sequence stay continuous?** — and an option in the macOS profiler that surfaces such
issues so an operator can go looking for them deliberately.

*What counts as a period problem.*

| Class | Detected from | Signal |
|---|---|---|
| **Period gap** | Fetched MPD (F9) | The gap between one period's end and the next period's start is non-zero — a missing or overlapping period in the manifest itself. |
| **Period transition mismatch** | Captured transitions | The period the player transitioned into does not follow the period it was in — a `periodId`/`periodIndex` that skips, repeats or goes backwards. |
| **Non-monotonic timeline** | Captured transitions | A period's start time moves backwards relative to the previous period. |
| **Overlap** | Fetched MPD | Two periods whose `[start, start+duration)` ranges intersect. |
| **Negative / zero duration** | Fetched MPD | A period whose duration is not positive. |
| **Stalled manifest** | Captured refreshes | `periodCount` flat across several refreshes on a live stream, or refreshes arriving slower than `minimumUpdatePeriodMs`. |
| **Transition without a stall** | Captured transitions + timeline | A period transition that the player handled cleanly — evidence that a transition *can* be crossed without a stall, which is what makes a stalling transition meaningful. |

The last row is what makes this an analysis rather than a list: the tool can say "the
period transition at 00:42 was crossed in 120 ms, but the one at 01:17 took 9 s" instead
of reporting two transitions of equal standing.

*Where the option lives.* The macOS profiler gets a **"Find period issues"** action
alongside the existing ad-check action:

- a button in the Manifest card that runs the continuity analysis over the session —
  over the captured transitions alone, or over the fetched manifest as well when the
  operator has pressed **Fetch**;
- a timeline overlay marking each detected gap, overlap and stalled transition, with
  the stall duration alongside it;
- a verdict line in the same rules-engine format the other findings use, so it can be
  gated in CI through `check` (F2) rather than only being visible in the browser.

The rule set is written as data in `bridge/manifest_rules.py` (F9) so the same rules
back the browser view and the headless CLI.

**Where.**
`v4-fixes/bridge/manifest_rules.py` — the continuity rules.
`v4-fixes/bridge/analysis.py` — a rule type for period continuity, so the findings
flow through the existing verdict machinery rather than a parallel one.
`v4-fixes/dashboard/exoplayer_profiler_v4.html` — the "Find period issues" action, the
timeline overlay, the verdict line.

**Acceptance.**
- A live fixture session whose period sequence skips a period is reported as a period
  gap, with the two period ids and the missing interval.
- A session whose manifest has two overlapping periods is reported as an overlap.
- The timeline marks each detected period issue at the point in the session where it
  occurred.
- The same findings appear in `check --format json`, so the continuity analysis can
  gate a build.

**Tests.** Python: fixture manifests with a gap, an overlap, a backwards `startTime` and
a negative duration; captured-transition fixtures with a skipped, repeated and
backwards period id; a clean fixture that produces no finding. Dashboard: the action
and the overlay render the findings on a fixture session.

**Effort.** M.

---

#### F11 — Ad-check sweep per session and FL-path tag emission

**What, Mac side.** One click checks every ad tag in the session, not one tag at a time;
results aggregate per ad break; a re-check can be scheduled; and a diff against the
previous check of the same tag is shown (a tag that started 400-ing yesterday is
visible).

**What, FL side.** Make `ADS/TagRequested` reachable from the FL SDK's IMA CSAI path.
Two viable routes: (a) have the FL SDK publish the resolved VMAP/VAST tag through the
profiler at the point IMA requests it, or (b) extend the library's tag discovery beyond
`MediaItem.adsConfiguration` to an explicit API the SDK calls. Route (b) is more
general; route (a) is smaller. Recommend (b) — an explicit `ExoPlayerProfiler.reportAdTag(...)`
entry point, with the SDK as the first caller.

**Acceptance.** The FL sample app's IMA CSAI content produces a populated Ads card with
a working VMAP check.

**Effort.** M.

---

#### F12 — Ad delivery verification

**What.**
Close the loop between what the ad server promised and what the player delivered.

*Derived from data that already exists (S).* Ad-break duration — from the FL SDK's
`ad_start` / `ad_break_end` custom events, reconciled with the `ad_break_start` marker —
compared against the duration the VMAP declared for that creative. Pod structure — the
VMAP's expected ad count per break against the number of `ad_start` events observed,
using `ADS/Snapshot`'s `adGroupCount` / `adCount` / `adPositions` / `adStates` (captured
at `SchemaV3Event.kt:465`–`477`, currently ignored). Ad-versus-content chunk accounting,
via the `contentKind = "AD"` chunk records.

*Needs new library capture (M).* Creative identity — the creative URL or media file the
player actually fetched for each ad, so the delivered creative can be matched against the
VMAP entry. Companion ads — separate from main-line ads, and currently not distinguished.
Fill rate — needs opportunity counting (an ad opportunity was reached), which no
component currently records.

**Where.**
`v4-fixes/dashboard/exoplayer_profiler_v4.html` — extend the Ads card
(`:1389`–`1446`) with expected-versus-delivered columns.
`library-agent-a/profiler/src/main/java/com/exoplayerprofiler/internal/model/SchemaV3Event.kt`
— extend `ADS/Snapshot` with per-ad creative identity and opportunity count.
`library-agent-a/profiler/src/main/java/com/exoplayerprofiler/internal/PlaybackProfilerEngine.kt`
— populate them.
`v4-fixes/bridge/schema.py` — normalise the extended snapshot.

**Acceptance.**
- A session where the VMAP declares three ads and the player played two shows
  "2 of 3 delivered" on the Ads card, with the missing slot identified.
- A session where the played creative differs from the VMAP's first creative shows the
  mismatch rather than silently passing.

**Tests.** Library: snapshot serialisation with the new fields. Dashboard: fixture
sessions for a full pod, a short pod and a creative mismatch.

**Effort.** S (derived part) + M (new capture part).

---

#### F13 — Redaction preview and failure clustering

**What, redaction preview.** A toggle that renders the session in both raw and redacted
forms side by side, so the operator can see exactly what a recipient receives before
sharing.

**What, clustering.** A normalised failure signature per session — error class + stall
cause + chunk-gap pattern — and a cohort view showing "N of M sessions share signature
X", with a jump into any member.

**Effort.** S/M.

---

#### F14 — Per-chunk media format facts, and the ad-versus-content format mismatch

**What.**
Every chunk carries the media facts of the format it was actually delivered in: the
**codec**, the **resolution**, the **frame rate** and the **bitrate**. The dashboard
groups the chunks into one row per format and, when an ad and the content are delivered
in different formats, says so.

*Part 1 — capture (M).* The library resolves each chunk's facts from the format in use,
not from the load event, because Media3 leaves `MediaLoadData.trackFormat` null for
progressive media, HLS segments and ad media (§3.23).

- The **selected track format** (`onTracksChanged`) and the **decoder input format**
  (`onVideoInputFormatChanged` / `onAudioInputFormatChanged`) are remembered per track
  type — and per **content kind**, so an ad chunk is described with the ad's format and
  a content chunk with the content's. This per-kind split is what makes a mismatch
  visible at all.
- A chunk's facts are resolved when the load starts **and again when it completes**: a
  chunk can be requested before the player has reported the format it is playing, so a
  load-start snapshot alone leaves early chunks blank.
- The load's own format wins when it *describes* the media (it has a resolution, a frame
  rate or a bitrate). A rendition format — one that only names the sample mime type —
  is used as a last resort, so the codec is still reported.
- The track type distinguishes `TRACK_TYPE_UNKNOWN` (-1) from `TRACK_TYPE_DEFAULT` (0);
  neither names a track, so both fall back to the sample mime type and then to the codec
  string, which is how a muxed rendition (`mp4a.40.2,avc1.4d401f`) is recognised as
  video.

*Part 2 — the view (S).* The Manifest card's detail view gains a **Media format** table:
one row per format the session delivered, showing the content kind, the track, the
codec, the resolution, the frame rate, the bitrate (as a range, because adaptive
streaming changes it from chunk to chunk) and the number of chunks in that format. Under
the table, the **ad-versus-content mismatch** flag: the dominant format of each kind is
compared and every difference is named — resolution, frame rate, codec.

*Part 3 — the kind attribution (S).* The mismatch is only as good as the kind
attribution. The content kind comes from the engine's own content-kind state, which is
imperfect around ad boundaries (§3.8): a chunk can be labelled `AD` while it carries the
content's format. The flag therefore compares the **dominant** format of each kind and
states the comparison it made, rather than claiming a mismatch from a single chunk.

**Where.**
`library-agent-a/profiler/src/main/java/com/exoplayerprofiler/internal/ChunkFormatResolver.kt`
— the pure resolver (unit-testable, no ExoPlayer state).
`library-agent-a/profiler/src/main/java/com/exoplayerprofiler/internal/PlaybackProfilerEngine.kt`
— the remember calls and the fact resolution.
`library-agent-a/profiler/src/main/java/com/exoplayerprofiler/internal/json/EventJsonWriter.kt`
— the five fields on `ChunkLoadedV3`.
`v4-fixes/dashboard/exoplayer_profiler_v4.html` — `mediaFormatFacts()`, `formatMismatch()`,
the v3 CHUNK normaliser, and the table in `renderManifestPopover()`.

**Acceptance.**
- A chunk from a progressive, an HLS and an ad source each carry a codec, and carry a
  resolution, frame rate and bitrate whenever the format is known.
- An ad chunk and a content chunk are described with their **own** format, so the two
  are not conflated.
- The dashboard shows one row per format with the codec, resolution, frame rate, bitrate
  and chunk count.
- When the ad and the content are delivered in different formats, the card names the
  differences; when they are the same, it says so and does not claim a mismatch.

**Tests.** Library: `ChunkFormatResolverTest` — 19 cases covering the load format
winning, the rendition format falling back, the null load format, the unknown and
default track types, the mime-type and codec-string track-type fallbacks, the per-kind
split, the kind fallback, the NO_VALUE sentinels, the average-bitrate fallback and the
reset. Dashboard: `tests/dashboard_manifest.test.js` — 11 cases covering the grouping,
the bitrate range, the mismatch detection and its naming, the rendered table, and the
"no facts, no table, no claim" case.

**Effort.** M (library) + S (dashboard).

**Status (2026-12-13).** Implemented and verified end to end.

- Library `93e4959` on `feature/profiler-chunk-details`: **130** unit tests pass
  (`:profiler:testDebugUnitTest --offline`; 111 before this work).
- Device, FL sample app, **Built In Content** → "5 ads ima csai - VOD" (progressive MP4
  content with Google IMA CSAI HLS ads), emulator-5554: session
  `9c5d7344-2019-4637-a8fb-52f4b5444965` uploaded by the library's `HttpUploadSink` with
  **334** events, of which **40** are `CHUNK/Loaded` and **35** carry format facts.
  Examples: ad `video/avc` 1280x720 @30 fps 526 kbps; content `video/avc` 854x480
  @29.97 fps 1.59 Mbps.
- Dashboard: the Media format table renders 13 rows for that session, and the mismatch
  flag reads *"The ad is delivered in a different format than the content: resolution
  854x480 → 1280x720; frame rate 29.97003 → 30 fps."* Screenshots in
  `~/Downloads/profiler_chunk_details_2026-12-13/`.
- Known limits: the content-kind attribution around ad boundaries is still imperfect
  (§3.8), so an individual row can carry the wrong kind; the comparison is made on the
  dominant format of each kind to blunt this. The live/DVR stream remains unproven —
  the only available content is a VOD.

---

### 4.6 Defects to fix regardless of feature priority

These are not features. They are wrong behaviour found during the analysis and should be
fixed on their own timeline. **D0 is the most urgent item in this document** — it is
silent data loss with a known-good commit already written.

| ID | Defect | Repo | Fix |
|---|---|---|---|
| **D0** | **The `ADS` capture fix was lost in the merge into `develop`.** `CaptureFilter.ALWAYS` lacks `"ADS"`, so `ADS/TagRequested` and `ADS/Snapshot` are dropped at `STARTUP_ONLY` and `ERROR`. `develop`'s `CaptureFilterTest` asserts the wrong behaviour, so the suite locks in the regression. The fix exists on `origin/agent-a/ads-capture-filter-always` as `951e399`. | `library-agent-a` | Re-apply `951e399` onto `develop` (or make the equivalent one-line change plus the test update). **Highest priority in this table** — it is a silent data loss with a known-good commit waiting to be restored. |
| D1 | `liveStreamUrl` is declared in `PlaybackProfilerConfiguration` but never read; `LiveSink.kt` was deleted in `44288eec8`; the FL sample app sets the knob and believes it is live-streaming. | `fl-android-sdk` (+ sample app) | Either restore a live sink, or remove the knob and the sample-app usage so the config does not lie. **Local commit only — no push without explicit approval.** |
| D2 | `GET /api/v3/sessions` returns live sessions only, while `GET /uploaded-files` returns saved filenames. The two endpoints disagree about what "sessions" means. The README also documents the legacy `POST /upload` endpoint rather than the current `POST /api/v3/sessions`. | `v4-fixes` | Resolve in F3; until then, document the distinction in `README.md`. |
| D3 | The dashboard's own "Save Session" button posts to `/save-session` without a token, so it fails whenever `EXOPROFILER_UPLOAD_TOKEN` is set. | `v4-fixes` | Have the dashboard read the token from `/net-info` (or a `/auth` probe) and attach it. Documented as a known limitation in `README.md:70`; worth fixing properly. |
| D4 | `docs/LIVE_INGEST_PROTOCOL.md` lists items 1.2 (bearer header), 1.8 (SDK live sink), 1.9 (bridge persistence) and 1.21 (viewer channel re-broadcasting viewer messages and not checking `Origin`) as planned. 1.21 is a security defect: a viewer can inject events into the live view. | `v4-fixes` | Ignore viewer messages and check `Origin` on every path. Treat as a security fix, independent of feature work. |
| D5 | The upload directory resolves to `~/Documents/ExoProfiler/uploads`, not the repo's `uploads/`, which is inconsistent with `README.md` §"File Structure" and surprises anyone scripting against the repo. | `v4-fixes` | Make the directory configurable via env var, document the default, and align the README. |
| **D6** | **The shipped macOS app runs with debug mode on by default.** `app.py:116` reads `EXOPROFILER_DEBUG` with default `"1"`, so `webview.start(debug=True)` is the default behaviour for every user. | `v4-fixes` | Default to off; `EXOPROFILER_DEBUG=1` becomes the opt-in. One-line change. |
| **D7** | **The FL SDK's AFC-skip reporting path is committed without a test.** `PlaybackProfilerAnalyticsReporter.kt:195`–`:210` handles `AD_SKIPPED_AFC_POLICY`; no test in `fl-android-analytics/src/test/` covers it. | `fl-android-sdk` | Add a unit test for the reporter's AFC branch before this is relied on. **Local commit only — no push without explicit approval.** |
| **D9** | **FIXED 2026-12-08 — `library-agent-a` `f29e1fd`.** The manifest refresh recorded the wrong liveness and was emitted before the manifest was parsed. `isLive` was computed from the window that is current when the refresh fires (`PlaybackProfilerEngine.kt:233`), which during an IMA session is the ad placeholder — so a VOD session reported live. The refresh fired before `currentManifest` was available, so `manifestType`, `minimumUpdatePeriodMs` and `timeShiftBufferDepthMs` were null. And the one-VOD-refresh-per-session guard was global, so an ad refresh consumed the content's slot and the content's own refresh was never emitted. Measured on sessions `fdea5f87-…` (run 1) and `152ff34d-…` (run 2), 2026-12-08: 19 manifest loads, 2 refreshes, the content one wrong (§3.21). **The fix:** liveness comes from a content window (an ad placeholder window is skipped), the guard is per content kind (`ManifestRefreshPolicy`), and a refresh emitted before the manifest was parsed no longer consumes the slot, so the parsed refresh that follows carries the manifest's facts. 7 new unit tests; 111 pass. **Verified on a device on 2026-12-09** (session `ea0a99b5-e04d-4a69-bf4d-e4c70786f1a9`): the content refresh exists with `manifestType: DASH` and `isLive: false`. | `library-agent-a` | Fixed and verified. The DVR window, `minimumUpdatePeriod` and `timeShiftBufferDepth` remain unproven because the only available content is a VOD: those are live-only attributes, so they need a live stream to confirm. |
| **D10** | **The library had no raw sink, so the VMAP/VAST check was unreachable for every uploaded session.** `FileSink` always serialised with `includeRaw = false` and the engine created only the redacted sink, so no session JSON carried `uriRaw`; the bridge refuses to fetch a redacted tag. The 2026-12-05 run worked only through the now-deleted live-ingest path (§3.22). | `library-agent-a` | **Fixed 2026-12-08** in `7ce2d8c`: a real raw sink, gated on a debuggable build with `captureRawLocal` on and a loopback `uploadUrl`; the redacted file still owns the journal. Library tests 104 pass. |
| **D11** | **The dashboard classified a VOD session as live because it trusted an unparsed content refresh.** `sessionLiveness()` took `isLive` from the content refresh even when that refresh carried no `manifestType` — i.e. when it fired before the manifest was parsed and therefore described the **placeholder window**, not the stream. This is exactly the §3.21 case the plan says must **not** be classified as live, and F8's own acceptance criterion says the live state must then be **inferred** from the session-id heuristics. Measured on 2026-12-13: session `d969cb7d-f019-473e-81ae-800628b5489b` (FL sample app, Built In Content → "5 ads ima csai - VOD", a DASH VOD) was shown as **live**, because its only content refresh (tMs 49) carries `isLive: true` and no manifest type. | `v4-fixes` | **Fixed 2026-12-13.** An unparsed content refresh is no longer authoritative: the session-id heuristics decide, the result is marked `inferred`, and the popover still explains that the refresh fired before the manifest was parsed. Two new dashboard checks (38 pass). |

---

## 5. Dependencies on the other repos

| Dependency | Needed by | Repo | Push policy |
|---|---|---|---|
| Restore `CaptureFilter` `"ADS"` (commit `951e399`) | D0 | `library-agent-a` | May push to `vicky-droid` (own repo) per normal branch rules. |
| `BufferObserver` sampler + new schema fields | F5 | `library-agent-a` | As above. |
| `reportAdTag` API on `ExoPlayerProfiler` | F11 | `library-agent-a` | As above. |
| `ADS/Snapshot` extension (creative identity, opportunity count) | F12 | `library-agent-a` | As above. |
| `isLive` / DVR window / refresh-cadence fields surfaced in the dashboard | F8 | `v4-fixes` only | Fields already exist in the library — no library change needed. |
| Live-edge distance field, if not derivable from captured data | F8 Part 2 | `library-agent-a` | As above. |
| Manifest refresh emitted after the manifest is parsed, with the content window's liveness (D9) | F8 Part 1, D9 | `library-agent-a` | Blocks `isLive` from being trusted. |
| Remove or restore `liveStreamUrl` | D1 | `fl-android-sdk`, `fl-android-sample-app` | **Local commits only. Never push without explicit per-repo approval.** |
| IMA CSAI tag reporting | F11 | `fl-android-sdk` | As above. |
| Test for the AFC-skip reporting path | D7 | `fl-android-sdk` | As above. |
| DASH/HLS validation rule sets, ported from the `dash-inspector` / `hls-inspector` skills | F9 Part 3, F10 | `v4-fixes` | No external dependency. |

Reminder: the FL repos are shared with the team. Other `CBT-*` branches are not ours.

---

## 6. Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| A fix is lost again in a future squash-merge | **High** — it already happened once (§3.15) | High | Check content, not ancestry, when merging. A pre-merge check that diffs the merged tree against the source branches' trees would have caught D0. |
| Feature work on `v4-fixes` collides with another agent in the same worktree | Medium | High | One worktree per phase; rebase before starting; the `main` ref is currently locked by `/Users/vignesh/Documents/copilot/exoplayer-profiler-v4`. |
| The 6266-line single-file dashboard becomes the bottleneck for F4, F5 and F8 | High | Medium | Extract lanes into a small module boundary before F4 rather than growing the file. |
| F3's index drifts from the files on disk | Medium | Medium | Rebuild the index from disk on startup; treat it as a cache, never as the source of truth. |
| Library event-schema change breaks the FL SDK or the bridge normaliser | Medium | High | Ship schema changes with `bridge/schema.py` normalisation in the same release; run all three test suites. |
| F6's device control becomes a remote-command execution surface | Medium | High | Action enum, package allow-list, no shell pass-through, bounded output, local logging. |
| F9's manifest fetch becomes a second, weaker SSRF guard | Medium | High | Reuse the `adcheck.py` guard rather than writing a new one; refuse non-HTTP schemes. The fetch happens only on an explicit button press, never automatically. |
| F10's period analysis reports structural defects that are not the player's fault | Medium | Medium | Keep captured-side and fetched-side findings separate in the output, and label the source; a manifest gap and a player stall are different claims. |
| Feature set grows faster than verification | Medium | Medium | Every feature ships with tests in the same commit; keep the 174/94/20 baselines green at all times; add CI (D8) so this is enforced rather than remembered. |
| Scope creep into a general-purpose telemetry platform | Medium | Medium | Explicit non-goals, §7. |

---

## 7. Non-goals

- Not a replacement for Conviva or NewRelic. This is a per-device forensic tool.
- Not a multi-tenant SaaS. It is a local desktop tool; no accounts, no hosting.
- Not a media player. It analyses sessions; it does not decode video.
- Not a general-purpose command runner over ADB (see F6 safety constraints).
- Not a rules authoring platform. Rulesets are JSON; the SDK team owns the canonical
  rule definitions.
- Not a manifest authoring tool. F9 and F10 validate and report on manifests; they do
  not edit or repackage them.
- Not an ad-decisioning tool. F11 and F12 verify delivery against what the ad server
  declared; they do not bid, waterfall, or optimise ad selection.
- Not an automatic mirror of the live origin. Manifests are fetched only when the
  operator presses **Fetch**; the tool never polls a stream on its own.

---

## 8. Open questions — needed before Phase 1

1. **Primary job.** Debug one session interactively, triage a fleet across releases, or
   gate CI? This sets whether F3/F4 precede F6/F11, and whether F7 matters more than the
   verdict work.
2. **Baseline policy.** Should a "baseline session" be a user-designated session id, a
   ruleset, or a stored aggregate per (content, device, app version)? Affects F3's
   schema and F4's UX.
3. **Index storage.** JSON Lines sidecar or SQLite? SQLite is easier to query and
   aggregate but adds a dependency; JSONL is dependency-free and trivially greppable.
4. **Retention.** Does the index keep every session forever, or is there a retention
   policy? Sessions are large; the index is small, but the index still grows.
5. **F6 scope.** Is launching and driving arbitrary apps in scope, or only a
   configured allow-list of known test apps? The latter is safer and probably
   sufficient.
6. **F5 cadence.** 500 ms is a starting point. What is the right trade-off between
   resolution and event volume for a 10-minute session?
7. **Do we need the ADB logcat tail at all** once F6 can drive the device directly? The
   tail is a useful fallback but is a maintenance surface.
8. **F9 manifest scope.** *Settled:* the tool fetches a manifest **only on request** —
   the operator presses **Fetch** on the Manifest card, and nothing is fetched
   automatically. Default-on would mean network traffic the operator did not ask for and
   an SSRF surface on every session; on-demand costs one click and keeps the bridge
   quiet. What remains open is whether the fetched manifest should be cached to disk
   for the session or held in memory only.
9. **F12 opportunity counting.** Fill rate needs a definition of "opportunity" — every
   ad slot reached? Every ad break the SDK requested? Whichever is chosen changes what
   the FL SDK has to report.
10. **Should live detection change behaviour, or only labelling?** Today the id
    heuristic only selects a UI mode. If `isLive` becomes authoritative, does it also
    change which lanes are shown, which rules apply, and which defaults the cohort
    table sorts by? F8 Part 1 answers "labelling"; the behavioural half is F8 Part 2 and
    F9's card shape.
11. **F10 period-gap scope.** Should the analysis judge continuity from the captured
    transitions alone, from the fetched manifest alone, or from both? The captured side
    is always available and free; the fetched side is more precise but needs a Fetch
    first. The plan assumes both, with the captured side as the floor.

---

## 9. Verification plan for the whole programme

- Keep every suite green on every commit: `v4-fixes` Python (baseline 174),
  `library-agent-a` `:profiler` (baseline 94), `fl-android-sdk` `:fl-analytics`
  (baseline 20).
- Add CI (D8) so "keep every suite green" is enforced, not remembered.
- Add a fixture-session corpus under `v4-fixes/tests/fixtures/` covering: clean VOD,
  VOD with a network stall, VOD with a decode stall, VOD with a buffer-depletion stall,
  SSAI live with an ad break, AFC-skip break, a session with a DRM failure, a live
  session whose id does **not** start with `live-` (to pin the `isLive` detection), and
  a session captured at `STARTUP_ONLY` that contains an `ADS/TagRequested` event (to pin
  D0). Every feature gets fixture-based assertions against this corpus rather than
  ad-hoc samples.
- One manual emulator pass per phase, using the Maestro rules: one flow per test, no
  model call or screenshot between steps, and a token-cost check before any repeat.
- Record each phase's verification in `REPOS.md` §5, which is the workspace's
  verification log.

---

## 10. Provenance

Produced from a read of the four workspace repositories on 2026-12-08, cross-checked
against the test suites and the FL sample app playback runs of 2026-12-05 and
2026-12-07. Line references are to the state at that date.

### 10.1 Addendum — findings recovered after first issue

The first issue of this document summarised the exploration into a curated feature menu
and dropped findings that the exploration had actually established. They were verified
again and added, and the document renumbered accordingly.

**Second pass — 2026-12-08, after a completeness audit.** A further sweep of the four
repositories, checking for findings the first two passes had not recorded, added six
more:

| Added | Was in | Now |
|---|---|---|
| Live/DVR facts captured but mostly unconsumed; live-vs-VOD guessed from the session id | §3.5 | §3.5 |
| The bridge never fetches or validates the manifest | *(absent)* | §3.6 |
| What is worth extracting from the manifest fields already captured | *(absent)* | §3.7 |
| Ad delivery unverified; `ADS/Snapshot` ignored | *(partly in the F11 prose only)* | §3.8 |
| Library events captured but unused (inventory table) | *(absent)* | §2.6 |
| **The `ADS` capture fix was lost in the merge into `develop`** — silent ad-data loss | *(absent)* | **§3.15, D0** |
| No dependency manifest and no CI for the Python suite | *(absent)* | §3.16, D8 |
| Debug mode on by default in the desktop app | *(absent)* | §3.17, D6 |
| The FL SDK's AFC-skip path is committed without a test | *(absent)* | §3.18, D7 |
| Two files named `bridge.py` at different levels | *(absent)* | §3.19 |

**Third pass — 2026-12-08, after review corrections.** Two corrections changed the
document's structure rather than just its wording:

- **Live-vs-VOD is decided by the session id, not the filename.** The dashboard's
  heuristic is `id.startsWith('live-') || packageName === 'live-adb'`
  (`exoplayer_profiler_v4.html:6237`), plus a `?live=1` URL parameter. §3.5 now says
  so precisely.
- **The dashboard already reads part of the manifest data.** The DVR window bounds
  (`:3703`) and the period-transition markers (`:3716`) are rendered inside the
  TIMELINE lane's draw function. The finding is therefore *"the recorded fields reach
  the session file and are mostly ignored"*, not *"none of them are read"* — the
  ignored ones are `isLive`, `timeShiftBufferDepthMs`, `minimumUpdatePeriodMs` and
  refresh-level `manifestType`.

The plan was re-sequenced to match the intended order of work: read the fields and
label live/VOD from them (F8) → DVR window and refresh cadence in the timeline, with a
Manifest card — one card for VOD, a list of manifest items for live, each with a Fetch
button (F8 Parts 2–3, F9 Part 1) → the bridge fetches and validates only on request,
reusing the ad check's SSRF guard (F9 Parts 2–3) → DASH period-gap / period-transition
analysis with a profiler option to find such issues (F10). The three bullets on
live/SSAI in the original notes were one finding, not three: "no live/DVR band", "no
live-edge / DVR-window / seek-to-live visualisation", and "no manifest fetch or
validation" are three *distinct* gaps — the first two are dashboard lanes over data
already captured, the third requires the bridge to fetch a document it currently never
touches.

**On D0 and the merge.** The `ADS` fix was found by checking *content* rather than
ancestry, which is worth stating as method: `git merge-base --is-ancestor` reported the
same "not an ancestor" answer for both the lost fix (`951e399`) and the fix that
survived (`33fc1f3`), because the merge into `develop` was a squash. Only diffing the
file contents distinguished them. Any future merge into a squash-merged branch needs the
same treatment.

**Third pass, verification run — 2026-12-08.** The plan's own claims were checked
against a real session rather than against the code alone. One Maestro run of the FL
sample app's Built In Content item "Google IMA CSAI Pre - Mid-roll - DASH VOD" on
`emulator-5554`, with the bridge on `9090`/`9091` and `adb reverse` set:

- session `152ff34d-3aff-45a9-8ebb-a07825935126`, 210 events, uploaded by the
  library's `HttpUploadSink` (`Upload successful for session 152ff34d-…` in logcat) and
  written to `~/Documents/ExoProfiler/uploads/`;
- `ADS/TagRequested` with `source: ad_period`, `kind: vast_or_vmap` — the restored fix
  working on the FL IMA path for the first time since the merge;
- `POST /api/ad-check` for that tag → `status: ok`, `tagStatus: 200`, `kind: vmap`,
  `breakCount: 50` — the VMAP parsed, with each ad's VAST left unfetched unless asked
  for;
- the session also produced the evidence behind §3.21: two `MANIFEST/Refresh` events
  for nine manifest loads, the content one reporting `isLive: true` with a null
  `manifestType` before the manifest was even requested.

Evidence folder: `~/Downloads/profiler_upload_ads_2026-12-08/` (`flow.yaml`,
`maestro.out`, `maestro2.out`, `logcat.log`, `logcat2.log`).

