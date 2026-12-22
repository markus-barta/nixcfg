import '../../tests/paper-desk-account-fixture.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import fs, { mkdtempSync, readFileSync, writeFileSync, symlinkSync, readdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { readEquityCloses } from './equity-closes.mjs';
import { dayCloses } from './fifo.mjs';
import { openProducer, createRunner, summarizeCloseDiagnostics, EQUITY_CLOSE_DIAGNOSTICS_LIMIT } from './producer.mjs';
import { createEquityCloseDiagnosticsWriter } from './main.mjs';
import { validateResults } from './results-validation.mjs';
import { verifyContracts } from './verify-contracts.mjs';
import { createDeskEquityCloseRecorder, closeBoundary } from '../../hosts/hsb0/docker/joe-board-pusher/desk-equity-closes.mjs';

const now = '2026-10-17T10:00:00.000Z', start = '2026-10-16T11:00:00.000Z';
const fills = JSON.parse(readFileSync(new URL('./fixtures/fills.json', import.meta.url)));
const source = () => [{ type: 'start', at: start }, ...fills.map(fill => ({ type: 'fill', fill })),
  { type: 'authority', at: now, authoritative: true, disagreement: false, evidence: [] }];
function outcome(overrides = {}) {
  return { schema: 'inspr.joe.desk-equity-close.v1', vienna_day: '2026-10-16', desk: 'j',
    closeAt: '2026-10-16T22:00:00.000Z', observedAt: '2026-10-16T21:59:45.000Z', oldestInputAt: '2026-10-16T21:59:30.000Z',
    equityClose: { amount: '5001.12345678', currency: 'EUR' }, reason: null, maxAgeMs: 120000, ...overrides };
}
function fixture() {
  const dir = mkdtempSync(path.join(tmpdir(), 'ops556-results-')), filename = path.join(dir, 'outcomes.jsonl'), diagnostics = [];
  const producer = openProducer(path.join(dir, 'results.jsonl'), { now: () => now, equityClosePath: filename,
    diagnostic: detail => diagnostics.push(detail) });
  producer.ingest(source());
  return { dir, filename, producer, diagnostics, write: rows => writeFileSync(filename, rows.map(r => JSON.stringify(r)).join('\n') + '\n') };
}
const equity = snapshot => snapshot.days.find(d => d.date === '2026-10-16').desks.j.equityClose;
function valid(snapshot) { const checked = validateResults(snapshot, { requirePartialReasons: true }); assert.equal(checked.ok, true, JSON.stringify(checked)); }

test('exact outcome fills equityClose and leaves Results v2 and non-equity economics unchanged', () => {
  const f = fixture(), missing = f.producer.snapshot(now);
  f.write([outcome()]); const snapshot = f.producer.snapshot(now);
  assert.deepEqual(equity(snapshot), outcome().equityClose); valid(snapshot); verifyContracts();
  const stripped = structuredClone(snapshot); stripped.seq = missing.seq;
  for (const day of stripped.days) for (const desk of Object.values(day.desks)) desk.equityClose = null;
  assert.deepEqual(stripped, missing);
  assert.equal(JSON.stringify(snapshot).includes('maxAgeMs'), false);
  assert.equal(JSON.stringify(snapshot).includes('reason":"stale'), false);
  f.producer.close();
});
test('producer restart re-reads the same durable outcome', () => {
  const f = fixture(); f.write([outcome()]); const first = f.producer.snapshot(now); f.producer.close();
  const producer = openProducer(path.join(f.dir, 'results.jsonl'), { now: () => now, equityClosePath: f.filename });
  const replay = producer.snapshot(now); assert.deepEqual(equity(replay), equity(first)); valid(replay); producer.close();
});
test('missing stream gives all null with a value-free diagnostic', () => {
  const f = fixture(), snapshot = f.producer.snapshot(now); valid(snapshot);
  assert.equal(equity(snapshot), null); assert.equal(f.diagnostics[0].reason, 'stream_missing'); f.producer.close();
});
test('unreadable stream gives all null and still publishes', async () => {
  const f = fixture(), other = path.join(f.dir, 'other.jsonl'); writeFileSync(other, JSON.stringify(outcome()) + '\n'); symlinkSync(other, f.filename);
  let sent;
  const runner = createRunner({ producer: f.producer, readSource: source, now: () => Date.parse(now),
    readHealth: async () => ({}), transport: { send: async snapshot => { sent = snapshot; } } });
  assert.equal(await runner.tick(), true); valid(sent); assert.equal(equity(sent), null);
  assert.equal(f.diagnostics[0].reason, 'stream_unreadable'); f.producer.close();
});
test('a valid null outcome keeps its reason in diagnostics only', () => {
  const f = fixture(); f.write([outcome({ equityClose: null, reason: 'stale', observedAt: null, oldestInputAt: null })]);
  const snapshot = f.producer.snapshot(now); valid(snapshot); assert.equal(equity(snapshot), null);
  assert.ok(f.producer.equityCloseDiagnostics.diagnostics.some(row => row.reason === 'stale'));
  assert.equal(readEquityCloses(f.filename, now).closes.size, 0);
  assert.equal(JSON.stringify(snapshot).includes('stale'), false); f.producer.close();
});
for (const [name, change] of [
  ['schema', { schema: 'unknown' }], ['desk', { desk: 'j2' }], ['day-format', { vienna_day: '2026-2-3' }],
  ['invalid-day', { vienna_day: '2026-02-30' }], ['currency', { equityClose: { amount: '1', currency: 'USD' } }],
  ['number', { equityClose: { amount: 5000, currency: 'EUR' } }], ['precision', { equityClose: { amount: '1.123456789', currency: 'EUR' } }],
  ['exponent', { equityClose: { amount: '1e3', currency: 'EUR' } }], ['rounding', { equityClose: { amount: '01.2', currency: 'EUR' } }],
  ['extra-field', { privateLedger: [] }], ['late-observation', { observedAt: '2026-10-16T22:00:00.000Z' }],
  ['wrong-boundary', { closeAt: '2026-10-16T22:00:01.000Z' }], ['stale', { observedAt: '2026-10-16T21:57:59.999Z', oldestInputAt: '2026-10-16T21:57:59.999Z' }],
  ['unbounded-age', { maxAgeMs: 9999999999 }], ['unknown-reason', { equityClose: null, observedAt: null, oldestInputAt: null, reason: 'raw secret' }],
  ['future-input', { oldestInputAt: '2026-10-16T21:59:50.000Z' }],
]) test(`strict invalid ${name} outcome stays null without blocking publication`, () => {
  const f = fixture(); f.write([outcome(change)]); const snapshot = f.producer.snapshot(now); valid(snapshot);
  assert.equal(equity(snapshot), null); assert.equal(f.diagnostics[0].reason, 'stream_invalid');
  assert.equal(JSON.stringify(f.diagnostics).includes('5001.12345678'), false); f.producer.close();
});
for (const name of ['identical', 'conflicting', 'triple']) test(`${name} duplicate key is unusable; an unrelated key survives`, () => {
  const f = fixture(), rows = [outcome(), outcome({ equityClose: { amount: name === 'identical' ? '5001.12345678' : '7000', currency: 'EUR' } }), outcome({ desk: 'joe' })];
  if (name === 'triple') rows.push(outcome()); f.write(rows);
  const snapshot = f.producer.snapshot(now); valid(snapshot); assert.equal(equity(snapshot), null);
  assert.deepEqual(readEquityCloses(f.filename, now).closes.get('2026-10-16:joe'), outcome().equityClose);
  assert.equal(snapshot.days[0].desks.joe, undefined);
  assert.ok(f.diagnostics.some(d => d.reason === 'duplicate_outcome')); f.producer.close();
});
test('malformed or partial stream revokes previously readable closes', () => {
  const f = fixture(); f.write([outcome()]); assert.notEqual(equity(f.producer.snapshot(now)), null);
  for (const bytes of ['{bad}\n', JSON.stringify(outcome()), JSON.stringify(outcome()) + '\n{bad}\n']) {
    writeFileSync(f.filename, bytes); const snapshot = f.producer.snapshot(now); valid(snapshot); assert.equal(equity(snapshot), null);
  }
  f.producer.close();
});
test('an open-day outcome cannot populate a close and earlier tracking days are not added', () => {
  const f = fixture(); f.write([outcome()]);
  assert.equal(readEquityCloses(f.filename, '2026-10-16T21:59:59.000Z').closes.size, 0);
  assert.equal(readEquityCloses(f.filename, '2026-10-16T21:59:59.000Z').diagnostics[0].reason, 'day_not_closed');
  f.write([outcome({ vienna_day: '2026-10-15', closeAt: '2026-10-15T22:00:00.000Z', observedAt: '2026-10-15T21:59:45.000Z', oldestInputAt: '2026-10-15T21:59:45.000Z' })]);
  const snapshot = f.producer.snapshot(now); assert.ok(snapshot.days.every(d => d.date >= '2026-10-16')); f.producer.close();
});
test('an exact close alone cannot create a desk with invented zero activity totals', () => {
  const f = fixture(); f.write([outcome({ desk: 'joel' })]); const snapshot = f.producer.snapshot(now); valid(snapshot);
  assert.equal(snapshot.days[0].desks.joel, undefined); f.producer.close();
});
test('pusher outcome stream is consumed end to end without pusher state access', () => {
  const f = fixture(), before = '2026-10-16T21:59:45.000Z', boundary = '2026-10-16T22:00:05.000Z';
  const recorder = createDeskEquityCloseRecorder({ firstDay: '2026-10-16', intervalSec: 30, revision: 11,
    statePath: path.join(f.dir, 'private-state.json'), outcomePath: f.filename });
  const input = { book: { ts: before, gateway: true, apiReplyCheckedAt: before, summary: {}, positions: [], portfolio: [],
    positionsCoverage: { status: 'complete', observedAt: before } }, deskEquities: { ok: true,
    desks: Object.fromEntries(['j', 'joe', 'joel'].map(id => [id, { positions: [] }])),
    phaseBDesks: Object.fromEntries(['j', 'joe', 'joel'].map(id => [id, { reconciled: id !== 'joe', base: 5000, equity: 5001.25,
      totalPnl: 1.25, openPnl: 0, observedAt: before, oldestInputAt: before, fx: null, positions: [] }])) } };
  assert.equal(recorder.observe(input, before), true); assert.equal(recorder.observe(null, boundary), true);
  const snapshot = f.producer.snapshot(now); valid(snapshot);
  assert.deepEqual(equity(snapshot), { amount: '5001.25', currency: 'EUR' });
  assert.equal(snapshot.days[0].desks.joe, undefined);
  assert.ok(f.producer.equityCloseDiagnostics.diagnostics.some(d => d.desk === 'joe' && d.reason === 'inexact')); f.producer.close();
});

function nullControl(read = readEquityCloses) {
  const f = fixture();
  f.write(['j', 'joe', 'joel'].map(desk => outcome({ desk, equityClose: null, observedAt: null, oldestInputAt: null, reason: 'no_observation' })));
  assert.equal(read(f.filename, now).closes.size, 0); f.producer.close();
}
test('null outcomes remain diagnostics and never enter the close map', () => nullControl());
for (const reason of ['recorder_gap', 'contract_unsupported']) test(`${reason} is accepted only as a null diagnostic`, () => {
  const f = fixture(); f.write([outcome({ equityClose: null, reason, observedAt: null, oldestInputAt: null })]);
  const result = readEquityCloses(f.filename, now);
  assert.equal(result.closes.size, 0);
  assert.deepEqual(result.diagnostics, [{ reason, day: '2026-10-16', desk: 'j' }]); f.producer.close();
});

function rowControl(project = dayCloses) {
  const equityCloses = new Map(['j', 'joe', 'joel'].map(desk => [`2026-10-16:${desk}`, null]));
  assert.deepEqual(project([], [], '2026-10-16', { from: start, through: now, equityCloses }).days, []);
  equityCloses.set('2026-10-16:joel', outcome().equityClose);
  assert.deepEqual(project([], [], '2026-10-16', { from: start, through: now, equityCloses }).days, []);
}
test('neither null nor exact outcomes alone create a day or desk row', () => rowControl());

for (const exact of [false, true]) test(`partial gap day retains empty desks with ${exact ? 'exact' : 'null'} handoff outcomes`, () => {
  const f = fixture(); f.producer.close();
  const producer = openProducer(path.join(f.dir, 'partial-results.jsonl'), { now: () => now, equityClosePath: f.filename, diagnostic: () => {} });
  producer.ingest([{ type: 'start', at: start }, { type: 'cut', at: now, authoritative: true, disagreement: false, fills: [], evidence: [],
    captureIssues: ['capture_gap', 'broker_evidence_missing'].map((kind, i) => ({ day: '2026-10-16', kind, id: String(i).repeat(64) })) }]);
  f.write(['j', 'joe', 'joel'].map(desk => outcome({ desk, ...(!exact ? { equityClose: null, observedAt: null, oldestInputAt: null, reason: 'no_observation' } : {}) })));
  const snapshot = producer.snapshot(now); valid(snapshot);
  assert.deepEqual(snapshot.days[0].desks, {});
  assert.equal(snapshot.days[0].coverage, 'partial');
  assert.deepEqual(snapshot.days[0].partialReasons, ['capture_gap', 'broker_evidence_missing']); producer.close();
});

for (const [day, boundary, wrong] of [
  ['2026-10-25', '2026-10-25T23:00:00.000Z', '2026-10-25T22:00:00.000Z'],
  ['2027-03-28', '2027-03-28T22:00:00.000Z', '2027-03-28T23:00:00.000Z'],
]) test(`producer validates DST boundary on ${day} and the last millisecond before midnight`, () => {
  const f = fixture(), at = new Date(Date.parse(boundary) + 2000).toISOString();
  const last = new Date(Date.parse(boundary) - 1).toISOString();
  f.write([outcome({ vienna_day: day, closeAt: boundary, observedAt: last, oldestInputAt: last })]);
  assert.deepEqual(readEquityCloses(f.filename, at).closes.get(`${day}:j`), outcome().equityClose);
  f.write([outcome({ vienna_day: day, closeAt: wrong, observedAt: last, oldestInputAt: last })]);
  assert.equal(readEquityCloses(f.filename, at).diagnostics[0].reason, 'stream_invalid'); f.producer.close();
});

for (const seconds of [119, 121]) test(`producer ${seconds}-second age boundary`, () => {
  const f = fixture(), observedAt = new Date(Date.parse(outcome().closeAt) - seconds * 1000).toISOString();
  f.write([outcome({ observedAt, oldestInputAt: observedAt })]);
  const result = readEquityCloses(f.filename, now);
  assert.equal(result.closes.size, seconds < 120 ? 1 : 0);
  if (seconds > 120) assert.equal(result.diagnostics[0].reason, 'stream_invalid'); f.producer.close();
});

test('missing day/desk records have no_record diagnostics even without activity rows', () => {
  const f = fixture(); f.write([outcome()]); f.producer.snapshot(now);
  assert.deepEqual(f.producer.equityCloseDiagnostics.diagnostics, ['joe', 'joel'].map(desk => ({ reason: 'no_record', day: '2026-10-16', desk })));
  f.producer.close();
});
test('producer logs only newly changed close diagnostics', () => {
  const f = fixture(); f.write([]); f.producer.snapshot(now); const count = f.diagnostics.length;
  assert.equal(count, 3); f.producer.snapshot(now); assert.equal(f.diagnostics.length, count);
  f.write([outcome({ equityClose: null, observedAt: null, oldestInputAt: null, reason: 'stale' })]);
  f.producer.snapshot(now); assert.equal(f.diagnostics.length, count + 1);
  assert.equal(f.diagnostics.at(-1).reason, 'stale'); f.producer.close();
});
test('producer bounds a large missing-history diagnostic batch', () => {
  const f = fixture(); f.producer.close(); const diagnostics = [];
  const producer = openProducer(path.join(f.dir, 'long-results.jsonl'), { now: () => now, equityClosePath: f.filename, diagnostic: row => diagnostics.push(row) });
  producer.ingest([{ type: 'start', at: '2026-01-01T00:00:00.000Z' }, { type: 'authority', at: now, authoritative: true, disagreement: false, evidence: [] }]);
  producer.snapshot(now); assert.equal(diagnostics.length, 21);
  assert.ok(diagnostics.some(row => row.reason === 'stream_missing'), 'stream failure must survive the missing-day log budget');
  assert.equal(diagnostics.at(-1).reason, 'diagnostics_truncated');
  assert.deepEqual(diagnostics.at(-1).reasonCounts, { stream_missing: 1, no_record: 867 });
  assert.deepEqual(diagnostics[1], { event: 'desk_equity_close', reason: 'no_record', day: '2026-10-16', desk: 'j' });
  const handoff = producer.equityCloseDiagnostics;
  assert.equal(handoff.diagnostics.length, EQUITY_CLOSE_DIAGNOSTICS_LIMIT, 'the writer never receives the full list');
  assert.deepEqual(handoff.diagnostics.slice(0, 2), [{ reason: 'stream_missing' }, { reason: 'no_record', day: '2026-10-16', desk: 'j' }]);
  assert.deepEqual(handoff.reasonCounts, { no_record: 867, stream_missing: 1 });
  producer.snapshot(now); assert.equal(diagnostics.length, 21); producer.close();
});

test('recent integrity warnings survive 43 older routine outcomes at startup, newest first', () => {
  const f = fixture(), rows = [];
  for (let i = 0; i < 43; i++) {
    const day = new Date(Date.parse('2026-09-01T12:00:00Z') + i * 86400_000).toISOString().slice(0, 10);
    rows.push(outcome({ vienna_day: day, closeAt: closeBoundary(day), equityClose: null,
      observedAt: null, oldestInputAt: null, reason: 'stale' }));
  }
  f.write([...rows, rows[41], rows[42]]); f.producer.snapshot(now);
  assert.equal(f.diagnostics.length, 21);
  assert.deepEqual(f.diagnostics.slice(0, 2).map(({ reason, day }) => ({ reason, day })), [
    { reason: 'duplicate_outcome', day: '2026-10-13' }, { reason: 'duplicate_outcome', day: '2026-10-12' },
  ]);
  assert.equal(f.diagnostics[2].day, '2026-10-16');
  assert.ok(f.diagnostics.slice(2, 20).every((row, i, list) => !i || list[i - 1].day >= row.day));
  assert.deepEqual(f.diagnostics.at(-1), { event: 'desk_equity_close', reason: 'diagnostics_truncated',
    count: 28, reasonCounts: { duplicate_outcome: 2, no_record: 3, stale: 43 } });
  assert.equal(f.producer.equityCloseDiagnostics.diagnostics.length, 48);
  f.producer.snapshot(now); assert.equal(f.diagnostics.length, 21);
  writeFileSync(f.filename, 'invalid\n'); f.producer.snapshot(now);
  assert.equal(f.diagnostics.at(-1).reason, 'stream_invalid');
  f.producer.close();
});

// Content, mode and identity of one file through one descriptor.
function saved(filename) {
  const fd = fs.openSync(filename, 'r');
  try { return { text: fs.readFileSync(fd, 'utf8'), ino: fs.fstatSync(fd).ino, mode: fs.fstatSync(fd).mode & 0o777 }; }
  finally { fs.closeSync(fd); }
}

test('producer diagnostics persist locally, unchanged lists skip writes and recovery clears them', () => {
  const f = fixture(), filename = path.join(f.dir, 'diagnostics.json'), calls = [];
  const io = { ...fs, writeFileSync: (...args) => { calls.push(args); fs.writeFileSync(...args); } };
  const save = createEquityCloseDiagnosticsWriter(filename, { io });
  f.producer.snapshot(now); save(f.producer.equityCloseDiagnostics);
  const first = saved(filename);
  assert.deepEqual(JSON.parse(first.text), {
    diagnostics: [{ reason: 'stream_missing' }, ...f.producer.equityCloseDiagnostics.diagnostics.filter(row => row.reason !== 'stream_missing')],
    reasonCounts: { no_record: 3, stream_missing: 1 },
  });
  assert.equal(first.mode, 0o600);
  save(f.producer.equityCloseDiagnostics); assert.equal(calls.length, 1);
  save(summarizeCloseDiagnostics([])); assert.deepEqual(JSON.parse(saved(filename).text), { diagnostics: [], reasonCounts: {} });
  assert.equal(calls.length, 2); assert.deepEqual(readdirSync(f.dir).filter(name => name.endsWith('.tmp')), []);
  f.producer.close();
});

test('a deleted diagnostics file is written again without any change of content', () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'ops597-diagnostics-')), filename = path.join(dir, 'diagnostics.json');
  const save = createEquityCloseDiagnosticsWriter(filename), summary = summarizeCloseDiagnostics([{ reason: 'stream_missing' }]);
  save(summary); const first = saved(filename);
  save(summary); assert.equal(saved(filename).ino, first.ino, 'unchanged content is not rewritten');
  fs.unlinkSync(filename); save(summary);
  assert.equal(saved(filename).text, first.text); assert.deepEqual(readdirSync(dir), ['diagnostics.json']);
});

test('failed local diagnostics writes retain the last list, clean temp files and retry without throwing', t => {
  const dir = mkdtempSync(path.join(tmpdir(), 'ops556-diagnostics-')), filename = path.join(dir, 'diagnostics.json'), events = [];
  let fail = false, clock = 0; t.mock.method(Date, 'now', () => clock);
  const save = createEquityCloseDiagnosticsWriter(filename, { diagnostic: event => events.push(event),
    io: { ...fs, writeFileSync: (...args) => {
      fs.writeFileSync(...args);
      if (fail) throw new Error('injected_write_failure');
    } } });
  const invalid = summarizeCloseDiagnostics([{ reason: 'stream_invalid' }]);
  save(summarizeCloseDiagnostics([])); fail = true;
  for (let i = 0; i < 10; i++) save(invalid);
  assert.deepEqual(JSON.parse(readFileSync(filename)), { diagnostics: [], reasonCounts: {} });
  assert.deepEqual(readdirSync(dir), ['diagnostics.json']);
  assert.deepEqual(events, [{ event: 'desk_equity_close', reason: 'local_diagnostics_unavailable' }]);
  clock = 15 * 60_000; save(invalid); assert.equal(events.length, 2);
  fail = false; save(invalid);
  assert.deepEqual(JSON.parse(readFileSync(filename)), { diagnostics: [{ reason: 'stream_invalid' }], reasonCounts: { stream_invalid: 1 } });
});

test('failed ticks before outcomes evaluation preserve existing diagnostics until an evaluated empty list', async () => {
  const f = fixture(), filename = path.join(f.dir, 'diagnostics.json'), writes = [];
  const prior = '{"diagnostics":[{"reason":"stream_invalid"}],"reasonCounts":{"stream_invalid":1}}\n';
  writeFileSync(filename, prior);
  const save = createEquityCloseDiagnosticsWriter(filename, {
    io: { ...fs, writeFileSync: (...args) => { writes.push(args); fs.writeFileSync(...args); } },
  });
  const runner = createRunner({ producer: f.producer, now: () => Date.parse(now),
    readSource: () => { throw new Error('source_unavailable'); }, readHealth: async () => ({}),
    transport: { send: async () => assert.fail('no snapshot available') } });
  try { await assert.rejects(runner.tick(), /source_unavailable/); }
  finally { save(f.producer.equityCloseDiagnostics); }
  assert.equal(f.producer.equityCloseDiagnostics, null);
  assert.equal(readFileSync(filename, 'utf8'), prior); assert.equal(writes.length, 0);
  // Same-day tracking has no closed days and an empty, evaluated outcome stream.
  f.producer.close();
  const producer = openProducer(path.join(f.dir, 'empty-results.jsonl'), { now: () => now, equityClosePath: f.filename });
  producer.ingest([{ type: 'start', at: now }, { type: 'authority', at: now, authoritative: true, disagreement: false, evidence: [] }]);
  f.write([]); producer.snapshot(now); save(producer.equityCloseDiagnostics);
  assert.deepEqual(producer.equityCloseDiagnostics, { diagnostics: [], reasonCounts: {} }); assert.equal(writes.length, 1);
  assert.deepEqual(JSON.parse(readFileSync(filename)), { diagnostics: [], reasonCounts: {} });
  producer.close();
});

test('saved diagnostics cap entries with integrity first and count even dropped reasons', () => {
  const routine = Array.from({ length: EQUITY_CLOSE_DIAGNOSTICS_LIMIT + 5 }, (_, i) => ({ reason: 'no_record',
    day: new Date(Date.parse('2026-01-01T12:00:00Z') + i * 86400_000).toISOString().slice(0, 10), desk: 'j' }));
  const integrity = [{ reason: 'stream_invalid' }, { reason: 'duplicate_outcome', day: '2026-01-01', desk: 'j' },
    { reason: 'day_not_closed', day: '2026-11-16', desk: 'j' }];
  const all = [...routine, { reason: 'stale', day: '2025-12-31', desk: 'j' }, ...integrity], original = structuredClone(all);
  const saved = summarizeCloseDiagnostics(all);
  assert.equal(saved.diagnostics.length, EQUITY_CLOSE_DIAGNOSTICS_LIMIT);
  assert.deepEqual(saved.diagnostics.slice(0, 3), [integrity[2], integrity[1], integrity[0]]);
  assert.deepEqual(saved.diagnostics.slice(3), routine.slice().reverse().slice(0, EQUITY_CLOSE_DIAGNOSTICS_LIMIT - 3));
  assert.deepEqual(saved.reasonCounts, { no_record: routine.length, stale: 1, stream_invalid: 1, duplicate_outcome: 1, day_not_closed: 1 });
  assert.deepEqual(all, original);
});

test('startup removes only matching stale temp files and ignores individual cleanup errors', () => {
  const removed = [];
  const [crash, next] = ['0b7f3c1e-5d2a-4e8f-9a6b-1c2d3e4f5a6b', '9f8e7d6c-5b4a-4321-8765-0123456789ab'].map(uuid => `diagnostics.json.${uuid}.tmp`);
  const entries = [crash, next, 'diagnostics.json', 'diagnostics.json.tmp', 'diagnostics.json.operator-copy.tmp',
    crash.replace('diagnostics', 'other'), `${crash}.keep`, `prefix-${crash}`];
  createEquityCloseDiagnosticsWriter('/fixture/diagnostics.json', { io: {
    readdirSync: (directory, options) => {
      assert.equal(directory, '/fixture'); assert.deepEqual(options, { withFileTypes: true });
      return [...entries.map(name => ({ name, isFile: () => true })),
        { name: crash.replace('0b7f', 'dddd'), isFile: () => false }]; // A directory or symlink with a matching name.
    },
    unlinkSync: filename => { removed.push(filename); if (removed.length === 1) throw new Error('cleanup_failed'); },
  } });
  assert.deepEqual(removed, [crash, next].map(name => `/fixture/${name}`));
  assert.doesNotThrow(() => createEquityCloseDiagnosticsWriter('/fixture/diagnostics.json', { io: {
    readdirSync: () => { throw new Error('directory_unavailable'); },
  } }));
});

test('M2 mutation controls reject null close entries and synthetic desk rows', async () => {
  for (const [name, file, needle, replacement, check] of [
    ['null-map', './equity-closes.mjs', 'if (row.equityClose !== null) closes.set(key, row.equityClose);', 'closes.set(key, row.equityClose);', module => nullControl(module.readEquityCloses)],
    ['row-creation', './fifo.mjs', 'const result = [...days]', `for (const [key, equityClose] of equityCloses) {
      const [date, desk] = key.split(':'); const desks = days.get(date) || Object.create(null);
      desks[desk] ||= { equityClose }; days.set(date, desks);
    }
    const result = [...days]`, module => rowControl(module.dayCloses)],
  ]) {
    const original = readFileSync(new URL(file, import.meta.url), 'utf8'); assert.ok(original.includes(needle), name);
    const changed = original.replace(needle, replacement).replace(/from '(\.\/[^']+)'/g, (_, specifier) => `from '${new URL(specifier, import.meta.url).href}'`);
    const dir = mkdtempSync(path.join(tmpdir(), 'ops556-m2-mutant-')), filename = path.join(dir, 'mutant.mjs');
    writeFileSync(filename, changed); const module = await import(pathToFileURL(filename));
    assert.throws(() => check(module), { name: 'AssertionError' }, `${name} mutation survived`);
  }
});
