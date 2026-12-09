/* Tests for the dashboard's manifest card logic (F8 Part 1, F9 Part 1).
 *
 * The three functions under test are extracted from the dashboard HTML so the test
 * always runs against the shipped code, not a copy.
 *
 *   node tests/dashboard_manifest.test.js [session.json]
 */
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const HTML = path.join(ROOT, 'dashboard', 'exoplayer_profiler_v4.html');

function extractFunction(src, name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`function ${name} not found in the dashboard`);
  let i = src.indexOf('{', start);
  let depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') {
      depth--;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error(`function ${name} is not balanced`);
}

const html = fs.readFileSync(HTML, 'utf8');
const source = [
  extractFunction(html, 'manifestFacts'),
  extractFunction(html, 'sessionLiveness'),
  extractFunction(html, 'manifestCheckHtml'),
  extractFunction(html, 'renderManifestPopover'),
  extractFunction(html, 'manifestDetailRow'),
  extractFunction(html, 'fmtPeriod'),
].join('\n');

/* Minimal stubs for the helpers the extracted code uses. */
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) =>
  ({ '&': '&', '<': '<', '>': '>', '"': '"' }[c]));
const fmtDur = (ms) => (ms == null ? '—' : `${Math.round(ms)} ms`);

let S = null;
const scope = new Function('S', 'esc', 'fmtDur',
  `${source}\nreturn {manifestFacts, sessionLiveness, renderManifestPopover, manifestCheckHtml};`);
/* The extracted functions close over S, so the scope is built per test state. */
function makeApi(state) {
  return scope(state, esc, fmtDur);
}

/* Build the dashboard state the same way the dashboard does for the fields under test:
   events carry `rel`, `cat`, `event`, `contentKind` and a `details` object; loads are
   the manifest requests paired by URI. */
function stateFromSession(raw) {
  const events = (raw.events || []).map((e) => {
    const d = e.details && typeof e.details === 'object' ? e.details : {};
    return {
      tMs: e.tMs || 0,
      rel: e.tMs || 0,
      cat: e.category || e.cat || '',
      category: e.category || e.cat || '',
      event: e.event,
      contentKind: e.contentKind || e.kind || '',
      details: d,
    };
  });
  const minT = events.length ? Math.min(...events.map((e) => e.tMs)) : 0;
  events.forEach((e) => { e.rel = e.tMs - minT; });
  const loads = [];
  for (const e of events) {
    if (e.event !== 'LoadCompleted') continue;
    if (String(e.details.dataType || '').toUpperCase() !== 'MANIFEST') continue;
    const uri = e.details.uriRedacted || e.details.uri || e.details.uriHash;
    if (!uri) continue;
    loads.push({ dataType: 'manifest', uri, start: e.rel, end: e.rel, dur: 0 });
  }
  return { raw, events, loads };
}

let failures = 0;
function check(name, cond, detail) {
  if (cond) {
    console.log(`  ok   ${name}`);
  } else {
    failures++;
    console.log(`  FAIL ${name}${detail ? ` — ${detail}` : ''}`);
  }
}

console.log('dashboard manifest logic');

/* ── 1. A session whose content manifest was parsed (the state after the D9 fix) ── */
const api = makeApi(stateFromSession({
  session: { id: 'abc', packageName: 'com.example' },
  events: [
    {
      tMs: 100, category: 'MANIFEST', event: 'Refresh', contentKind: 'CONTENT',
      details: {
        periodCount: 2, liveWindowStartMs: 0, liveWindowEndMs: 60000,
        minimumUpdatePeriodMs: 5000, timeShiftBufferDepthMs: 300000,
        isLive: false, manifestType: 'DASH',
      },
    },
    {
      tMs: 900, category: 'MANIFEST', event: 'Refresh', contentKind: 'AD',
      details: { periodCount: 1, isLive: false, manifestType: 'DASH' },
    },
    {
      tMs: 200, category: 'NETWORK', event: 'LoadCompleted',
      details: { dataType: 'MANIFEST', uriRedacted: 'https://cdn.example.com/tears.mpd' },
    },
  ],
}));
{
  const facts = api.manifestFacts();
  const live = api.sessionLiveness();
  check('two refreshes are read', facts.refreshes.length === 2, JSON.stringify(facts.refreshes.length));
  check('the content refresh carries the parsed manifest',
    facts.refreshes[0].manifestType === 'DASH' && facts.refreshes[0].periodCount === 2);
  check('the DVR window is read',
    facts.refreshes[0].winStart === 0 && facts.refreshes[0].winEnd === 60000);
  check('the declared cadence and depth are read',
    facts.refreshes[0].minUpdate === 5000 && facts.refreshes[0].tsbDepth === 300000);
  check('live/VOD comes from the captured manifest',
    live.live === false && live.source === 'captured' && live.label === 'VOD', JSON.stringify(live));
  check('the manifest URL is listed', facts.manifests.length === 1 &&
    facts.manifests[0].url.endsWith('tears.mpd'));
  const pop = api.renderManifestPopover();
  check('the popover shows the type', pop.includes('DASH'));
  check('the popover shows the DVR window', pop.includes('60000 ms'));
  check('the popover shows the declared update cadence', pop.includes('update every'));
}

/* ── 2. The session captured before the D9 fix: the content refresh has no manifest ── */
{
  const api = makeApi(stateFromSession({
    session: { id: '152ff34d-3aff-45a9-8ebb-a07825935126', packageName: 'com.firstlight.vstb7.mobile' },
    events: [
      {
        tMs: 51, category: 'MANIFEST', event: 'Refresh', contentKind: 'CONTENT',
        details: { periodCount: 1, isLive: true, manifestType: null },
      },
      {
        tMs: 618, category: 'MANIFEST', event: 'Refresh', contentKind: 'AD',
        details: { periodCount: 1, isLive: false, manifestType: 'DASH' },
      },
    ],
  }));
  const live = api.sessionLiveness();
  check('an unparsed content refresh is not authoritative',
    live.source === 'unparsed', JSON.stringify(live));
  check('the unparsed case is explained', live.note.includes('before the manifest was parsed'));
  const pop = api.renderManifestPopover();
  check('the unparsed case is flagged in the popover', pop.includes('type not captured'));
}

/* ── 3. No content refresh at all: the session-id heuristic, marked inferred ── */
{
  const api = makeApi(stateFromSession({
    session: { id: 'live-2026-11-06T21-02-48-446Z', packageName: 'live-adb' },
    events: [
      {
        tMs: 10, category: 'NETWORK', event: 'LoadCompleted',
        details: { dataType: 'MANIFEST', uriRedacted: 'https://cdn.example.com/live.m3u8' },
      },
    ],
  }));
  const live = api.sessionLiveness();
  check('with no refresh the state is inferred',
    live.source === 'inferred' && live.live === true, JSON.stringify(live));
  check('the inferred case is explained', live.note.includes('inferred'));
}

/* Manifest check result view (F9): the report from /api/manifest-check is rendered next to its row. */
{
  const report = {
    httpStatus: 200, bytes: 512,
    declared: { kind: 'DASH', isLive: true, minimumUpdatePeriodMs: 2000, timeShiftBufferDepthMs: 30000, periodCount: 2 },
    checks: [
      { check: 'isLive', declared: true, captured: false, status: 'mismatch' },
      { check: 'periodCount', declared: 2, captured: 2, status: 'match' },
    ],
  };
  const api2 = makeApi({ manifestCheck: { 0: { status: 'ok', report } } });
  const out = api2.manifestCheckHtml(0);
  check('a finished check shows its HTTP status', out.includes('HTTP 200'));
  check('a mismatch is shown with its status', out.includes('mismatch') && out.includes('isLive'));
  check('no result yet shows nothing', makeApi({}).manifestCheckHtml(0) === '');
  const err = makeApi({ manifestCheck: { 0: { status: 'ok', report: { error: 'Not a DASH MPD or HLS playlist.' } } } })
    .manifestCheckHtml(0);
  check('a bridge-side error is shown', err.includes('Not a DASH MPD'));
}

console.log(failures ? `\n${failures} failure(s)` : '\nall checks passed');
process.exit(failures ? 1 : 0);
