import "../../tests/paper-desk-account-fixture.mjs";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { Readable } from "node:stream";
import fs, { readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";
import { parseIntent as clientParseIntent, runClient, validateKey as clientValidateKey } from "./client/paper-intent.mjs";

import { DESKS, KEEP, LIMITS, assertSideEffect, digest, evaluatePlacement, parseIntent, validateKey } from "./policy.mjs";
import { createServer, createResultsSampler } from "./server.mjs";
import { createCapture } from "../joe-results-producer/capture.mjs";
import { createFxSampler } from "./fx-sampler.mjs";
import { MAX_STATE_BYTES, CAPTURE_DEGRADED_ADMISSION_BYTES, openLedger } from "./state.mjs";
import { tempDir } from "./test-temp.mjs";

// Capture bytes through one descriptor so a concurrent atomic publication
// cannot replace the file between a metadata check and its read.
function readLedgerSnapshot(filename) {
  const fd = fs.openSync(filename, "r");
  try { return readFileSync(fd); }
  finally { fs.closeSync(fd); }
}

// Exercise the real HTTP handler without requiring a listening socket. The
// separate security tests check production bind constraints; live transport
// verification belongs on the host, outside the restricted builder sandbox.
const handlers = new Map();
let nextPort = 9000;
async function fetch(url, options = {}) {
  const target = new URL(url);
  const handler = handlers.get(target.origin);
  if (!handler) throw new Error("test origin unavailable");
  const request = Readable.from(options.body ? [Buffer.from(options.body)] : []);
  request.method = options.method || "GET";
  request.url = `${target.pathname}${target.search}`;
  request.headers = options.headers || {};
  request.socket = { remoteAddress: "127.0.0.1" };
  let body; let status; let headers;
  const response = { headersSent: false, writeHead(code, values) { status = code; headers = values; this.headersSent = true; }, end(value) { body = value; } };
  await handler(request, response);
  return new Response(body, { status, headers });
}

function removeTemp(stateDir) {
  if (!stateDir.includes(`${path.sep}paper-desk-`)) throw new Error("refusing to remove an unexpected directory");
  rmSync(stateDir, { recursive: true, force: true });
}

function valid(overrides = {}) {
  const now = Date.now();
  return {
    schema: "barta.paper-desk-intent.v2",
    intentId: "j-20261006-001",
    desk: "j",
    action: "place",
    createdAt: new Date(now - 10_000).toISOString(),
    expiresAt: new Date(now + 5 * 60_000).toISOString(),
    order: {
      symbol: "AAPL",
      side: "BUY",
      quantity: 2,
      limitPrice: 100,
      stopPrice: 99,
      currency: "USD",
    },
    ...overrides,
  };
}

function okResult(intent) {
  return {
    status: "ok",
    intentId: intent.intentId,
    desk: intent.desk,
    action: intent.action,
    observedAt: "2026-10-06T14:00:00.000Z",
  };
}

async function start(t, overrides = {}) {
  const stateDir = overrides.stateDir ?? tempDir("paper-desk-");
  let calls = 0;
  const execute = overrides.execute ?? (async (intent) => {
    calls += 1;
    return okResult(intent);
  });
  const created = createServer({
    testMode: true,
    listenHost: "127.0.0.1",
    listenPort: 0,
    gatewayPort: 4002,
    gatewayHost: "100.64.0.6",
    allowlist: ["127.0.0.1"],
    gatewayReachable: async () => true,
    ...overrides,
    stateDir,
    execute,
  });
  const address = { port: nextPort++ };
  handlers.set(`http://127.0.0.1:${address.port}`, created.handle);
  const ctx = {
    calls: () => calls,
    stateDir,
    url: `http://127.0.0.1:${address.port}`,
  };
  t.after(async () => {
    handlers.delete(ctx.url);
    removeTemp(stateDir);
  });
  return ctx;
}

async function post(url, body) {
  const response = await fetch(`${url}/v1/intents`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return { status: response.status, body: await response.json() };
}

async function runCli(args, origin) {
  let stdout = "";
  let stderr = "";
  const code = await runClient(args, { fetch: (url, options) => {
    const target = new URL(url);
    assert.equal(target.origin, "http://100.64.0.6:8470");
    assert.equal(options.redirect, "error");
    return fetch(`${origin}${target.pathname}${target.search}`, options);
  }, write: (line) => { stdout += `${line}\n`; }, writeError: (line) => { stderr += `${line}\n`; } });
  return { code, stdout, stderr };
}

test("peer allowlist rejects every source that is not listed", async (t) => {
  const denied = await start(t, { allowlist: ["100.64.0.24"] });
  const response = await fetch(`${denied.url}/v1/health`, { headers: { "X-Forwarded-For": "100.64.0.24" } });
  assert.equal(response.status, 403);
  assert.deepEqual(await response.json(), { status: "rejected", reason: "source is not allowed" });

  const allowed = await start(t, { allowlist: ["127.0.0.1"] });
  const health = await fetch(`${allowed.url}/v1/health`);
  assert.equal(health.status, 200);
  const body = await health.json();
  assert.equal(body.gatewayReachable, true);
  assert.equal(body.halt.active, false);
  assert.equal(body.brakes.newToday, 0);
  assert.equal(body.brakes.newPerDay, 2);
  assert.equal(body.brakes.concurrent, 3);
  assert.equal(body.brakes.fleetConcurrent, 6);
  assert.equal(body.brakes.notionalEur, 15000);
  assert.equal(body.brakes.dailyRiskEur, 0);
  assert.equal(body.brakes.dailyRiskEurLimit, 50);
  assert.equal(body.brakes.placementBlockedOnInitDay, false);
  assert.deepEqual(body.brakes.keep, ["SXR8", "TSLA"]);
  for (const desk of DESKS) {
    assert.equal(body.brakes.perDesk[desk].newPerDay, 2);
    assert.equal(body.brakes.perDesk[desk].concurrentLimit, 3);
    assert.equal(body.brakes.perDesk[desk].dailyRiskEur, 0);
    assert.equal(body.brakes.perDesk[desk].dailyRiskEurLimit, 50);
  }
  assert.equal(body.ledgerBytes, statSync(openLedger(allowed.stateDir).statePath).size);
  assert.equal(body.ledgerPercent, body.ledgerBytes / MAX_STATE_BYTES * 100);
  assert.equal(body.ledgerMaxBytes, MAX_STATE_BYTES);
});

test("recon returns the full first snapshot and compact replay/lookup receipts after restart without broker calls", async (t) => {
  t.mock.method(console, "error", () => {});
  let calls = 0;
  const execute = async (intent) => {
    calls++;
    return { ...okResult(intent), observedAt: new Date().toISOString(), ownershipComplete: false, ownershipHistory: { status: "unavailable", reason: "history gap" }, executions: [{ details: "x".repeat(70000) }], positions: [], openOrders: [], resolutions: { "place-uncertain": { status: "partial" } } };
  };
  const ctx = await start(t, { execute });
  const intent = valid({ intentId: "j-recon-receipt", action: "recon", order: undefined });
  const first = await post(ctx.url, intent);
  assert.equal(first.status, 200);
  assert.equal(first.body.executions[0].details.length, 70000);
  assert.equal(first.body.resultCompacted, undefined);
  const ledger = openLedger(ctx.stateDir), receipt = ledger.load().intents.get(intent.intentId).result;
  assert.equal(receipt.resultCompacted, true);
  assert.equal(receipt.snapshot, "omitted");
  assert.equal(receipt.resultSha256, digest(first.body));
  assert.equal(receipt.ownershipComplete, false);
  assert.deepEqual(receipt.ownershipHistory, first.body.ownershipHistory);
  assert.deepEqual(receipt.omittedCounts, { executions: 1, positions: 0, openOrders: 0, resolutions: 1 });
  const evidence = JSON.parse(readFileSync(ledger.reconEvidencePath, "utf8"));
  assert.deepEqual(evidence.result, first.body);
  assert.equal(evidence.resultSha256, receipt.resultSha256);
  const replay = await post(ctx.url, intent);
  assert.deepEqual(replay.body, { ...receipt, idempotentReplay: true });
  assert.equal(replay.status, 200);
  const lookup = await fetch(`${ctx.url}/v1/intents/${intent.intentId}`);
  assert.deepEqual(await lookup.json(), { ...receipt, ledgerStatus: "done" });
  const cliLookup = await runCli(["status", "--intent-id", intent.intentId], ctx.url);
  assert.equal(cliLookup.code, 0);
  assert.equal(JSON.parse(cliLookup.stdout).snapshot, "omitted");
  assert.match(cliLookup.stderr, /snapshot omitted.*compact receipt.*new recon intent ID/);
  const oldReceiptState = ledger.load();
  delete oldReceiptState.intents.get(intent.intentId).result.snapshot;
  ledger.save(oldReceiptState);
  assert.deepEqual(await (await fetch(`${ctx.url}/v1/intents/${intent.intentId}`)).json(), { ...receipt, ledgerStatus: "done" }, "older compact receipts also identify the omitted snapshot");
  const restarted = await start(t, { stateDir: ctx.stateDir, execute });
  assert.deepEqual((await post(restarted.url, intent)).body, { ...receipt, idempotentReplay: true });
  assert.equal((await post(restarted.url, { ...intent, desk: "j2" })).status, 409);
  assert.equal(calls, 1);
  assert.equal(readFileSync(ledger.reconEvidencePath, "utf8").trim().split("\n").length, 1);
  const audit = readFileSync(ledger.auditPath, "utf8").trim().split("\n").map(JSON.parse).find((row) => row.event === "intent_finished");
  assert.deepEqual(audit.result, receipt, "recon audit points to evidence rather than claiming a full ledger copy");
});

test("a recon archive write failure leaves its durable claim and still admits subsequent place and flatten", async (t) => {
  t.mock.method(console, "error", () => {});
  const seen = [];
  const ctx = await start(t, { execute: async (intent) => {
    seen.push(intent.action);
    return { ...okResult(intent), positions: [{ symbol: "AAPL", position: 2 }], openOrders: [], executions: [] };
  } });
  const ledger = openLedger(ctx.stateDir);
  ledger.load();
  // Inject ENOSPC in the actual evidence write, after the durable claim.
  // Other ledger writes still work, including descriptors reused afterwards.
  const evidenceHandles = new Set();
  let failedWrites = 0;
  const { openSync, writeFileSync, closeSync } = fs;
  t.mock.method(fs, "openSync", (file, ...args) => {
    const handle = openSync(file, ...args);
    if (String(file).startsWith(`${ledger.reconEvidencePath}.`) && String(file).endsWith(".new")) evidenceHandles.add(handle);
    return handle;
  });
  t.mock.method(fs, "writeFileSync", (file, ...args) => {
    if (evidenceHandles.has(file)) { failedWrites++; throw Object.assign(new Error("injected evidence disk full"), { code: "ENOSPC" }); }
    return writeFileSync(file, ...args);
  });
  t.mock.method(fs, "closeSync", (handle) => {
    evidenceHandles.delete(handle);
    return closeSync(handle);
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });
  const intent = valid({ intentId: "j-recon-archive-failed", action: "recon", order: undefined });
  const recon = await post(ctx.url, intent);
  assert.equal(recon.status, 500);
  assert.equal(recon.body.code, "executor_error");
  assert.ok(failedWrites >= 1, "fail in the evidence write rather than its path/read checks");
  const row = ledger.load().intents.get(intent.intentId);
  assert.equal(row.status, "claimed");
  assert.equal(row.result, undefined);
  const replay = await post(ctx.url, intent);
  assert.equal(replay.status, 409);
  assert.equal(replay.body.idempotentReplay, true);
  for (const action of ["place", "flatten"]) {
    const next = valid({ intentId: `j-after-archive-${action}`, action, ...(action === "flatten" ? { order: undefined } : {}) });
    assert.equal((await post(ctx.url, next)).status, 200);
    assert.equal(ledger.load().intents.get(next.intentId).status, "done");
  }
  assert.equal(ledger.load().intents.get(intent.intentId).status, "claimed");
  assert.deepEqual(seen, ["recon", "place", "flatten"]);
  assert.equal((await fetch(`${ctx.url}/v1/health`)).status, 200);
});

test("CLI compact recon replay keeps JSON and exit status while adding a stderr snapshot note", async () => {
  for (const args of [["status", "--intent-id", "recon-cli-receipt"], ["recon", "--desk", "j", "--intent-id", "recon-cli-receipt"]]) {
    const receipt = { status: "ok", action: "recon", intentId: "recon-cli-receipt", resultCompacted: true, snapshot: "omitted" };
    let stdout, stderr;
    const code = await runClient(args, { fetch: async () => new Response(JSON.stringify(receipt)), write: (line) => { stdout = line; }, writeError: (line) => { stderr = line; } });
    assert.equal(code, 0);
    assert.deepEqual(JSON.parse(stdout), receipt);
    assert.match(stderr, /snapshot omitted.*new recon intent ID/);
  }
  let notes = 0;
  assert.equal(await runClient(["health"], { fetch: async () => new Response(JSON.stringify({ status: "ok" })), write: () => {}, writeError: () => { notes++; } }), 0);
  assert.equal(notes, 0);
});

test("idempotent resubmit returns the stored result and a different body conflicts", async (t) => {
  let calls = 0;
  const ctx = await start(t, {
    execute: async (intent) => {
      calls += 1;
      return okResult(intent);
    },
  });
  const intent = valid();
  const first = await post(ctx.url, intent);
  const reordered = {
    order: intent.order,
    expiresAt: intent.expiresAt,
    createdAt: intent.createdAt,
    action: intent.action,
    desk: intent.desk,
    intentId: intent.intentId,
    schema: intent.schema,
  };
  const second = await post(ctx.url, reordered);
  const changed = await post(ctx.url, {
    ...intent,
    order: { ...intent.order, symbol: "MSFT" },
  });
  assert.equal(calls, 1);
  assert.equal(first.status, 200);
  assert.equal(first.body.status, "ok");
  assert.equal(second.status, 200);
  assert.equal(second.body.idempotentReplay, true);
  assert.equal(second.body.intentId, first.body.intentId);
  assert.equal(changed.status, 409);
  assert.match(changed.body.reason, /different content/);
});

test("HALT blocks place and still allows recon and flatten", async (t) => {
  const seen = [];
  const ctx = await start(t, {
    execute: async (intent) => {
      seen.push(intent.action);
      return okResult(intent);
    },
  });
  const halt = await fetch(`${ctx.url}/v1/halt`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ reason: "operator stop" }),
  });
  assert.equal(halt.status, 200);
  assert.equal((await halt.json()).active, true);

  const placeBody = valid();
  const place = await post(ctx.url, placeBody);
  const again = await post(ctx.url, placeBody);
  const recon = await post(ctx.url, valid({
    intentId: "j-20261006-recon",
    action: "recon",
    order: undefined,
  }));
  const flatten = await post(ctx.url, valid({
    intentId: "j-20261006-flat",
    action: "flatten",
    order: undefined,
  }));
  assert.equal(place.status, 422);
  assert.match(place.body.reason, /HALT/);
  assert.equal(again.status, 422);
  assert.equal(again.body.idempotentReplay, true);
  assert.equal(recon.status, 200);
  assert.equal(flatten.status, 200);
  assert.deepEqual(seen, ["recon", "flatten"]);

  const health = await (await fetch(`${ctx.url}/v1/health`)).json();
  assert.equal(health.halt.active, true);
  assert.equal(health.halt.source, "local");
});

test("OPS-333 a HALT file halts while it is there, even empty or unreadable; without one nothing halts", async (t) => {
  const halts = {
    missing: () => {},
    empty: (file) => writeFileSync(file, ""),
    blank: (file) => writeFileSync(file, " \n"),
    symlink: (file) => fs.symlinkSync("/dev/null", file),
    directory: (file) => fs.mkdirSync(file),
  };
  for (const [name, write] of Object.entries(halts)) await t.test(name, async (t) => {
    const seen = [];
    const ctx = await start(t, { execute: async (intent) => { seen.push(intent.action); return okResult(intent); } });
    write(path.join(ctx.stateDir, "HALT"));
    const halted = name !== "missing", unreadable = ["symlink", "directory"].includes(name);
    const response = await fetch(`${ctx.url}/v1/health`);
    assert.equal(response.status, 200);
    assert.deepEqual((await response.json()).halt, halted ? { active: true, source: "local", ...(unreadable ? { reason: "unreadable" } : {}) } : { active: false, source: null });
    const place = await post(ctx.url, valid());
    assert.equal(place.status, halted ? 422 : 200);
    if (halted) assert.match(place.body.reason, /HALT/);
    for (const action of ["recon", "flatten"]) assert.equal((await post(ctx.url, valid({ intentId: `j-halt-${action}`, action, order: undefined }))).status, 200);
    assert.deepEqual(seen, [...(halted ? [] : ["place"]), "recon", "flatten"]);
  });
});

test("OPS-333 health shows the last successful recon and degrades while recon attempts fail", async (t) => {
  t.mock.method(console, "error", () => {});
  let fails = false, ownershipComplete = true;
  const execute = async (intent) => { if (fails) throw new Error("broker reconciliation has errors"); return { ...okResult(intent), ownershipComplete }; };
  const ctx = await start(t, { execute });
  const body = (id) => valid({ intentId: `j-recon-${id}`, action: "recon", order: undefined });
  const recon = (id, url = ctx.url) => post(url, body(id));
  const health = async (url = ctx.url) => (await fetch(`${url}/v1/health`)).json();
  const quiet = await health();
  assert.equal(quiet.status, "ok");
  assert.deepEqual(quiet.recon, { failing: false, lastSuccessAt: null, lastSuccessAgeSeconds: null, concurrentObservedAgeSeconds: null });

  const first = body("good");
  assert.equal((await post(ctx.url, first)).status, 200);
  const ledger = openLedger(ctx.stateDir), state = ledger.load();
  const at = state.intents.get("j-recon-good").finishedAt;
  state.concurrentObservedAt = new Date(Date.now() - 7_200_000).toISOString();
  ledger.save(state);
  const good = await health();
  assert.equal(good.status, "ok", "an old observation alone is no fault");
  assert.equal(good.recon.failing, false);
  assert.equal(good.recon.lastSuccessAt, at);
  assert.ok(good.recon.lastSuccessAgeSeconds >= 0 && good.recon.lastSuccessAgeSeconds < 60);
  assert.ok(good.recon.concurrentObservedAgeSeconds >= 7200 && good.recon.concurrentObservedAgeSeconds < 7260);

  fails = true;
  assert.equal((await recon("bad")).status, 422);
  assert.equal((await post(ctx.url, first)).body.idempotentReplay, true, "a replay is no new reconciliation");
  const restarted = await start(t, { execute, stateDir: ctx.stateDir });
  for (const url of [ctx.url, restarted.url]) {
    const failed = await health(url);
    assert.equal(failed.status, "degraded");
    assert.equal(failed.recon.failing, true);
    assert.equal(failed.recon.lastSuccessAt, at);
  }

  // Without complete ownership history the answer is 200, but it has no positions and no P&L.
  fails = ownershipComplete = false;
  assert.equal((await recon("stale-history")).status, 200);
  for (const url of [ctx.url, (await start(t, { execute, stateDir: ctx.stateDir })).url]) {
    const stale = await health(url);
    assert.deepEqual([stale.status, stale.recon.failing, stale.recon.lastSuccessAt], ["degraded", true, at]);
  }

  // The newest attempt decides, also after a restart: the older failures stay in the ledger.
  ownershipComplete = true;
  assert.equal((await recon("again", restarted.url)).status, 200);
  for (const url of [restarted.url, (await start(t, { execute, stateDir: ctx.stateDir })).url]) assert.equal((await health(url)).status, "ok");

  // The outage of 2026-10-14: a full ledger, by its size or its rows, refused recon before it was claimed.
  const roomy = readFileSync(ledger.statePath, "utf8");
  for (const [name, extra] of [["bytes", { padding: "x".repeat(MAX_STATE_BYTES - 200_000 - roomy.length) }], ["rows", { executions: Array(50_000).fill({}) }]]) {
    writeFileSync(ledger.statePath, JSON.stringify({ ...JSON.parse(roomy), ...extra }));
    const running = await start(t, { execute, stateDir: ctx.stateDir });
    assert.equal((await recon(`refused-${name}`, running.url)).status, 500);
    assert.equal(ledger.load().intents.has(`j-recon-refused-${name}`), false);
    // No row tells of the refusal, so after a restart the full ledger itself does.
    const afterRefusal = await start(t, { execute, stateDir: ctx.stateDir });
    for (const url of [running.url, afterRefusal.url]) {
      const frozen = await health(url);
      assert.deepEqual([frozen.status, frozen.recon.failing], ["degraded", true], name);
    }
    // With room again, the process that saw the refusal still waits for a success.
    writeFileSync(ledger.statePath, roomy);
    assert.equal((await health(running.url)).status, "degraded", name);
    assert.equal((await recon(`room-${name}`, running.url)).status, 200);
    assert.equal((await health(running.url)).status, "ok", name);
    writeFileSync(ledger.statePath, roomy);
  }
});

test("OPS-333 a recon that can never start is refused without a row and does not degrade health", async (t) => {
  t.mock.method(console, "error", () => {});
  const now = Date.now();
  t.mock.timers.enable({ apis: ["Date"], now });
  let release;
  const blocked = new Promise((resolve) => { release = resolve; });
  const seen = [];
  const execute = async (intent) => { seen.push(intent.intentId); if (intent.action === "flatten") await blocked; return okResult(intent); };
  const ctx = await start(t, { execute, attributionConfig: { ownership: { j: [28] } } });
  const body = (intentId, more = {}) => ({ ...valid({ intentId, action: "recon", order: undefined, createdAt: new Date(now).toISOString() }), ...more });
  const recon = await post(ctx.url, body("j-recon-ran"));
  assert.equal(recon.status, 200);

  const refused = [await post(ctx.url, body("joel-recon-unowned", { desk: "joel" }))];
  const flatten = post(ctx.url, body("j-flatten-slow", { action: "flatten" }));
  const queued = post(ctx.url, body("j-recon-queued")), replay = post(ctx.url, body("j-recon-ran"));
  // All three are parsed and queued behind the flatten before they expire.
  for (let i = 0; i < 100; i++) await new Promise(setImmediate);
  t.mock.timers.setTime(now + 6 * 60_000);
  release();
  assert.equal((await flatten).status, 200);
  refused.push(await queued);
  assert.deepEqual(refused.map(({ status, body: { observedAt: _observedAt, ...rest } }) => [status, rest]), [
    [422, { status: "rejected", intentId: "joel-recon-unowned", desk: "joel", action: "recon", code: "executor_error", reason: "executor operation failed" }],
    [422, { status: "rejected", intentId: "j-recon-queued", desk: "j", action: "recon", code: "invalid_intent", reason: "intent validation failed" }],
  ]);
  assert.equal((await replay).body.idempotentReplay, true, "a stored recon keeps its replay");
  assert.deepEqual(seen, ["j-recon-ran", "j-flatten-slow"]);
  assert.deepEqual([...openLedger(ctx.stateDir).load().intents.keys()], ["j-recon-ran", "j-flatten-slow"]);
  assert.equal((await (await fetch(`${ctx.url}/v1/health`)).json()).status, "ok");
  // Without any known desk's client IDs every recon fails in the executor, and that counts.
  for (const ownership of [{}, { j: [], joe: [] }, { retired: [28] }]) {
    const unconfigured = await start(t, { execute: async () => { throw new Error("desk has no ownership client IDs"); }, attributionConfig: { ownership } });
    assert.equal((await post(unconfigured.url, body("j-recon-unconfigured", { createdAt: new Date().toISOString(), expiresAt: new Date(Date.now() + 300_000).toISOString() }))).status, 422);
    assert.equal((await (await fetch(`${unconfigured.url}/v1/health`)).json()).status, "degraded", JSON.stringify(ownership));
  }
});

test("OPS-333 health judges the capacity after retention, like admission, and writes nothing", async (t) => {
  t.mock.method(console, "error", () => {});
  const warnings = t.mock.method(console, "warn", () => {});
  const seed = await start(t, { execute: async (intent) => okResult(intent) });
  const { statePath } = openLedger(seed.stateDir);
  assert.equal((await fetch(`${seed.url}/v1/health`)).status, 200);
  const empty = JSON.parse(readFileSync(statePath, "utf8"));
  const receipt = (hours) => { const at = new Date(Date.now() - hours * 3_600_000).toISOString(); return { action: "recon", desk: "j", hash: "h", status: "done", claimedAt: at, finishedAt: at, result: { resultCompacted: true } }; };
  const recons = (expired) => Object.fromEntries(Array.from({ length: 5_000 }, (_, i) => [`j-recon-${i}`, receipt(i < expired ? 60 : 1)]));
  const note = "x".repeat(MAX_STATE_BYTES - 200_000);
  const failedCapture = { ok: false, since: new Date().toISOString(), code: "EIO", count: 1 };
  const failing = () => { throw Object.assign(new Error("full"), { code: "EIO" }); };
  for (const [name, more, options, admitted, outage = false] of [
    ["a weekend's receipts", { intents: recons(2) }, {}, true],
    ["a large expired row", { intents: { "j-recon-0": { ...receipt(60), note } } }, {}, true],
    ["all current", { intents: recons(0) }, {}, false],
    ["the capture works", { intents: recons(2) }, { beforePrune() {} }, true],
    ["the capture failed and works again", { intents: recons(2), resultsCapture: failedCapture }, { beforePrune() {} }, true, true],
    ["the capture still fails, so nothing expires", { intents: recons(2), resultsCapture: failedCapture }, { beforePrune: failing }, false, true],
  ]) {
    const body = JSON.stringify({ ...empty, ...more });
    writeFileSync(statePath, body);
    const { url } = await start(t, { execute: async (intent) => okResult(intent), stateDir: seed.stateDir, ...options });
    const health = async () => { const { status, recon } = await (await fetch(`${url}/v1/health`)).json(); return [status, recon.failing]; };
    // Only an attempt shows whether an outage of the capture is over; health is degraded for it until then.
    assert.deepEqual(await health(), [admitted && !outage ? "ok" : "degraded", !admitted && !outage], name);
    assert.equal(readFileSync(statePath, "utf8") === body, true, `${name}: health wrote the ledger`);
    assert.equal(warnings.mock.calls.filter(({ arguments: [line] }) => String(line).includes("ledger_retention_pruned")).length, 0, name);
    assert.equal((await post(url, valid({ intentId: "j-recon-next", action: "recon", order: undefined }))).status, admitted ? 200 : 500, name);
    assert.deepEqual(await health(), admitted ? ["ok", false] : ["degraded", true], name);
    warnings.mock.resetCalls();
  }
});

test("KEEP and schema failures are rejected before execution", async (t) => {
  let calls = 0;
  const ctx = await start(t, {
    execute: async () => {
      calls += 1;
      return { status: "ok" };
    },
  });
  const keep = await post(ctx.url, valid({ order: { ...valid().order, symbol: "TSLA" } }));
  const keepEtf = await post(ctx.url, valid({
    intentId: "j-20261006-sxr8",
    order: { ...valid().order, symbol: "SXR8" },
  }));
  const schema = await post(ctx.url, { schema: "barta.paper-desk-intent.v1", intentId: "j-20261006-001" });
  const extra = await post(ctx.url, { ...valid({ intentId: "j-20261006-extra" }), note: "nope" });
  const flattenOrder = await post(ctx.url, valid({
    intentId: "j-20261006-badflat",
    action: "flatten",
  }));
  assert.equal(keep.status, 400);
  assert.match(keep.body.reason, /KEEP/);
  assert.equal(keepEtf.status, 400);
  assert.match(keepEtf.body.reason, /KEEP/);
  assert.equal(schema.status, 400);
  assert.match(schema.body.reason, /schema/);
  assert.equal(extra.status, 400);
  assert.match(extra.body.reason, /unsupported field/);
  assert.equal(flattenOrder.status, 400);
  assert.match(flattenOrder.body.reason, /order is allowed only for place/);
  assert.equal(calls, 0);
});

test("live port 4001 and non-tailnet binds are refused before listen", () => {
  const stateDir = tempDir("paper-desk-");
  try {
    const base = {
      testMode: true,
      listenHost: "127.0.0.1",
      listenPort: 0,
      allowlist: ["127.0.0.1"],
      stateDir,
      execute: async () => ({ status: "ok" }),
    };
    assert.throws(() => createServer({ ...base, gatewayPort: 4001 }), /live port 4001/);
    assert.throws(() => createServer({ ...base, gatewayPort: 4003 }), /non-paper port/);
    assert.throws(() => createServer({
      testMode: false,
      listenHost: "0.0.0.0",
      listenPort: 8470,
      gatewayPort: 4002,
      allowlist: ["100.64.0.24"],
      stateDir,
      execute: async () => ({ status: "ok" }),
    }), /tailnet address/);
    assert.throws(() => createServer({
      testMode: false,
      listenHost: "192.168.1.99",
      listenPort: 8470,
      gatewayPort: 4002,
      allowlist: ["100.64.0.24"],
      stateDir,
      execute: async () => ({ status: "ok" }),
    }), /tailnet address/);
    const production = createServer({
      testMode: false,
      listenHost: "100.64.0.6",
      listenPort: 8470,
      gatewayPort: 4002,
      allowlist: ["100.64.0.24", "100.64.0.14"],
      stateDir,
      execute: async () => ({ status: "ok" }),
    });
    assert.equal(production.listenHost, "100.64.0.6");
    assert.equal(production.listenPort, 8470);
    assert.equal(production.gatewayPort, 4002);
  } finally {
    removeTemp(stateDir);
  }
});

test("a claim without a stored result returns uncertain and is never replayed", async (t) => {
  const stateDir = tempDir("paper-desk-");
  const raw = valid({ intentId: "j-20261006-crash", action: "recon", order: undefined });
  const intent = parseIntent(raw);
  const ledger = openLedger(stateDir);
  const state = ledger.load();
  state.intents.set(intent.intentId, {
    hash: digest(intent),
    action: intent.action,
    desk: intent.desk,
    status: "claimed",
    claimedAt: new Date().toISOString(),
  });
  ledger.save(state);

  let calls = 0;
  const ctx = await start(t, {
    stateDir,
    execute: async () => {
      calls += 1;
      return { status: "ok" };
    },
  });
  const first = await post(ctx.url, raw);
  const second = await post(ctx.url, raw);
  const lookup = await fetch(`${ctx.url}/v1/intents/${intent.intentId}`);
  assert.equal(calls, 0);
  assert.equal(first.status, 409);
  assert.equal(first.body.status, "uncertain");
  assert.match(first.body.reason, /no automatic replay/);
  assert.equal(second.status, 409);
  assert.equal(second.body.status, "uncertain");
  assert.equal(lookup.status, 409);
  assert.equal((await lookup.json()).status, "uncertain");
});

test("the desk client prints JSON for health, place, and status", async (t) => {
  let seen = null;
  const ctx = await start(t, {
    execute: async (intent) => {
      seen = intent;
      return okResult(intent);
    },
  });
  const health = await runCli(["health"], ctx.url);
  assert.equal(health.code, 0);
  assert.equal(JSON.parse(health.stdout).gatewayReachable, true);

  const place = await runCli([
    "place",
    "--desk", "j",
    "--intent-id", "j-20261006-cli1",
    "--symbol", "aapl",
    "--side", "buy",
    "--quantity", "2",
    "--limit", "100",
    "--stop", "99",
  ], ctx.url);
  assert.equal(place.code, 0);
  assert.equal(JSON.parse(place.stdout).status, "ok");
  assert.equal(seen.schema, "barta.paper-desk-intent.v2");
  assert.equal(seen.order.symbol, "AAPL");
  assert.equal(seen.order.side, "BUY");
  assert.equal(seen.order.quantity, 2);

  const status = await runCli(["status", "--intent-id", "j-20261006-cli1"], ctx.url);
  assert.equal(status.code, 0);
  assert.equal(JSON.parse(status.stdout).status, "ok");
  assert.equal(JSON.parse(status.stdout).ledgerStatus, "done");

  const denied = await start(t, { allowlist: ["100.64.0.14"] });
  const forbidden = await runCli(["health"], denied.url);
  assert.equal(forbidden.code, 1);
  assert.equal(JSON.parse(forbidden.stdout).reason, "source is not allowed");
});

test("HALT persists while an execution remains pending", async (t) => {
  let release;
  let entered;
  const ready = new Promise((resolve) => { entered = resolve; });
  const pending = new Promise((resolve) => { release = resolve; });
  const ctx = await start(t, { execute: async (intent, _state, { getHalt }) => {
    entered();
    await pending;
    assert.equal(getHalt().active, true);
    return { ...okResult(intent), status: "rejected", reason: "HALT" };
  } });
  const placing = post(ctx.url, valid());
  await ready;
  try {
    const response = await fetch(`${ctx.url}/v1/halt`, { method: "POST", body: "{}", signal: AbortSignal.timeout(1000) });
    assert.equal(response.status, 200);
    assert.equal(openLedger(ctx.stateDir).haltBody().length > 0, true);
  } finally { release(); }
  assert.equal((await placing).status, 422);
});

test("client treats a 200 rejection as failure with JSON reason", async () => {
  let output;
  const code = await runClient(["health"], { fetch: async () => new Response(JSON.stringify({ status: "rejected", reason: "broker refused" }), { status: 200 }), write: (line) => { output = line; } });
  assert.equal(code, 1);
  assert.equal(JSON.parse(output).reason, "broker refused");
});

test("client rejects unknown flags, reserved identifiers, and path input before fetching", async () => {
  let calls = 0;
  for (const args of [
    ...["__proto__", "constructor", "prototype", "unknown", "url"].map((key) => ["health", `--${key}`, "http://127.0.0.1:9000"]),
    ...["__proto__", "constructor", "prototype", "../health", "short", "https://example.com"].map((id) => ["status", "--intent-id", id]),
    ["health", "--reason", "one", "--reason", "two"],
    ["health", "--reason"],
  ]) {
    const code = await runClient(args, { fetch: async () => { calls++; throw new Error("must not fetch"); }, write: () => {} });
    assert.notEqual(code, 0);
  }
  assert.equal(calls, 0);
});

test("a copied client runs without the paper account and beside a foreign policy.mjs", (t) => {
  const root = tempDir("paper-desk-client-");
  t.after(() => removeTemp(root));
  fs.mkdirSync(path.join(root, "bin"));
  writeFileSync(path.join(root, "policy.mjs"), "export {};\n");
  const copy = path.join(root, "bin", "paper-intent.mjs");
  fs.copyFileSync(new URL("./client/paper-intent.mjs", import.meta.url), copy);
  const node = (...argv) => spawnSync(process.execPath, argv, { cwd: root, encoding: "utf8", env: { PATH: process.env.PATH }, timeout: 20000 });

  const help = node(copy, "--help");
  assert.equal(help.status, 2, help.stderr);
  assert.match(JSON.parse(help.stdout).reason, /^usage: paper-intent /);

  const place = ["place", "--desk", "J", "--intent-id", "j-copied-client", "--symbol", "aapl", "--side", "buy", "--quantity", "2", "--limit", "100", "--stop", "99"];
  const run = node("--input-type=module", "-e", `
    const { runClient } = await import(${JSON.stringify(pathToFileURL(copy).href)});
    process.exitCode = await runClient(${JSON.stringify(place)}, {
      fetch: async (_url, request) => { console.log(request.body); return new Response('{"status":"ok"}'); }, write: () => {},
    });`);
  assert.equal(run.status, 0, run.stderr);
  const sent = JSON.parse(run.stdout);
  assert.deepEqual(parseIntent(sent), sent, "the executor accepts the body unchanged");
  assert.deepEqual(sent.order, { symbol: "AAPL", side: "BUY", quantity: 2, limitPrice: 100, stopPrice: 99, currency: "USD" });

  const executor = node("--input-type=module", "-e", `await import(${JSON.stringify(new URL("./policy.mjs", import.meta.url).href)});`);
  assert.equal(executor.status, 1);
  assert.match(executor.stderr, /IB_DESK_ACCOUNT must configure a paper account/, "the executor's own check stays");
});

for (const node24 of [true, false]) test(`client runs when started through a symlink and stays silent when imported (${node24 ? "import.meta.main" : "older Node"})`, (t) => {
  const root = tempDir("paper-desk-client-");
  t.after(() => removeTemp(root));
  const original = fileURLToPath(new URL("./client/paper-intent.mjs", import.meta.url));
  const client = node24 ? original : path.join(root, "older", "paper-intent.mjs");
  if (!node24) {
    const source = readFileSync(original, "utf8").replace("import.meta.main ??", "undefined ??");
    assert.match(source, /undefined \?\? startedDirectly/);
    fs.mkdirSync(path.dirname(client));
    writeFileSync(client, source, { mode: 0o755 });
  }
  const link = path.join(root, "paper-intent"), linkedDir = path.join(root, "bin"), importer = path.join(root, "importer.mjs");
  fs.symlinkSync(client, link);
  fs.symlinkSync(path.dirname(client), linkedDir);
  writeFileSync(importer, `import ${JSON.stringify(pathToFileURL(link).href)};\n`);
  const node = (...argv) => spawnSync(process.execPath, argv, { cwd: root, encoding: "utf8", env: { PATH: process.env.PATH }, timeout: 20000 });
  assert.equal(fs.statSync(client).mode & 0o111, 0o111, "a link in a bin directory must be executable");
  for (const argv of [[client], [link], [path.join(linkedDir, "paper-intent.mjs")], ["--preserve-symlinks-main", path.join(linkedDir, "paper-intent.mjs")]]) {
    const run = node(...argv, "--help");
    assert.equal(run.status, 2, `${argv.join(" ")}: ${run.stderr}`);
    assert.match(JSON.parse(run.stdout).reason, /^usage: paper-intent /);
  }
  const load = `import ${JSON.stringify(pathToFileURL(client).href)};`;
  const wrapper = "await import(process.argv[1]);"; // argv[1] names the client, but nobody started it
  for (const argv of [[importer, "--help"], ["--input-type=module", "-e", load], ["--input-type=module", "-e", load, "no-such-file", "--help"], ["--input-type=module", "-e", wrapper, client, "--help"], ["--input-type=module", "-e", wrapper, link, "--help"]]) {
    const run = node(...argv);
    assert.deepEqual([run.status, run.stdout, run.stderr], [0, "", ""], argv.join(" "));
  }
});

test("client validation is identical to the executor's policy", () => {
  const read = (file) => readFileSync(new URL(file, import.meta.url), "utf8");
  const declarations = (source) => new Map([...source.matchAll(/^(?:export )?(function (\w+)\((?:.*\}|[\s\S]*?^\})|const (\w+) = .*)$/gm)].map((match) => [match[2] || match[3], match[1]]));
  const client = declarations(read("./client/paper-intent.mjs")), policy = declarations(read("./policy.mjs"));
  // fail() and refuse() map to exit codes in the client; LIMITS carries only the one it needs.
  const mirrored = [...client.keys()].filter((name) => policy.has(name) && !["fail", "refuse", "LIMITS"].includes(name));
  assert.deepEqual(mirrored.toSorted(), ["DESKS", "KEEP", "RESERVED_KEYS", "SCHEMA", "exactKeys", "instant", "newYorkDay", "normalizeOrderRef", "object", "parseIntent", "positive", "text", "validateKey"]);
  for (const name of mirrored) assert.equal(client.get(name), policy.get(name), `${name} differs: copy it from policy.mjs`);
  assert.deepEqual([...new Set([...client.get("parseIntent").matchAll(/LIMITS\.(\w+)/g)].map((match) => match[1]))], ["minStopFraction"], "copy every limit that parseIntent uses");
  assert.equal(client.get("LIMITS"), `const LIMITS = Object.freeze({ minStopFraction: ${LIMITS.minStopFraction} });`);

  const outcome = (call) => { try { return { value: call() }; } catch (error) { return { error: error.message }; } };
  const now = Date.now();
  const at = (offset) => new Date(now + offset).toISOString();
  const order = { symbol: "AAPL", side: "BUY", quantity: 2, limitPrice: 100, stopPrice: 99, currency: "USD" };
  const place = { schema: "barta.paper-desk-intent.v2", intentId: "j-parity-0001", desk: "j", action: "place", createdAt: at(-1000), expiresAt: at(300000), order };
  const bare = { ...place, order: undefined };
  const accepted = [
    place, { ...place, desk: "JOE" }, { ...place, orderRef: "J|261222|Thesis" },
    { ...place, order: { ...order, stopPrice: 99.5 } }, { ...place, order: { ...order, side: "SELL", stopPrice: 101 } },
    { ...place, order: { ...order, entryType: "STP_LMT", triggerPrice: 99.9 } },
    { ...bare, action: "recon" }, { ...bare, action: "flatten" }, { ...bare, action: "flatten", symbol: "KO" },
    { ...bare, action: "cancel", orderId: 30 }, { ...bare, action: "cancel", orderRef: "j|261222|thesis" },
    { ...bare, action: "modify-stop", symbol: "KO", orderId: 30, order: { stopPrice: 100 } },
    { ...bare, action: "modify-stop", symbol: "KO", orderId: 30, order: { breakeven: true } },
  ];
  const rejected = [
    null, [], { ...place, schema: "barta.paper-desk-intent.v1" }, { ...place, account: "other" }, { ...place, desk: "j9" },
    { ...place, intentId: "short" }, { ...place, action: "buy" }, { ...place, createdAt: at(120000) }, { ...place, expiresAt: at(-1) },
    { ...place, expiresAt: at(900000) }, { ...place, orderRef: "joe|261222|thesis" }, { ...place, orderId: 30 }, { ...place, symbol: "KO" },
    ...KEEP.flatMap((symbol) => [{ ...place, order: { ...order, symbol } }, { ...bare, action: "flatten", symbol }]),
    ...[{ side: "HOLD" }, { quantity: 1.5 }, { quantity: 0 }, { limitPrice: -1 }, { stopPrice: 99.6 }, { stopPrice: 101 }, { currency: "EUR" }, { entryType: "MKT" }, { triggerPrice: 100 }, { entryType: "STP_LMT", triggerPrice: 101 }, { tif: "GTC" }].map((change) => ({ ...place, order: { ...order, ...change } })),
    { ...bare, action: "recon", orderRef: "j|261222|thesis" }, { ...bare, action: "cancel" }, { ...bare, action: "cancel", orderId: 30, orderRef: "j|261222|thesis" },
    { ...bare, action: "modify-stop", orderId: 30, order: { stopPrice: 100 } }, { ...bare, action: "modify-stop", symbol: "KO", orderId: 30, order: { stopPrice: 100, breakeven: true } },
  ];
  for (const [rows, field] of [[accepted, "value"], [rejected, "error"]]) for (const raw of rows) {
    const expected = outcome(() => parseIntent(raw, now));
    assert.ok(Object.hasOwn(expected, field), `${field} expected for ${JSON.stringify(raw)}: ${JSON.stringify(expected)}`);
    assert.deepEqual(outcome(() => clientParseIntent(raw, now)), expected);
  }
  for (const kind of ["intentId", "desk", "symbol", "orderRef", "other"]) for (const key of ["j", "J", "AAPL", "aapl", "BRK.B", "j-parity-0001", "J|261222|Thesis", "j|261222|constructor", "zz|261222|thesis", "__proto__", "", 7]) {
    assert.deepEqual(outcome(() => clientValidateKey(key, kind)), outcome(() => validateKey(key, kind)), `${kind} ${key}`);
  }
});

test("client validation errors exit 2 before any request; refusals and transport errors exit 1", async () => {
  let calls = 0, output;
  const run = (args, fetch = async () => { calls++; return new Response('{"status":"ok"}'); }) => runClient(args, { fetch, write: (line) => { output = JSON.parse(line); } });
  const id = ["--intent-id", "j-exit-code"];
  const place = (change = {}) => ["place", ...Object.entries({ desk: "j", "intent-id": "j-exit-code", symbol: "AAPL", side: "BUY", quantity: "2", limit: "100", stop: "99", ...change }).flatMap(([key, value]) => [`--${key}`, value])];
  assert.equal(await run(place()), 0);
  assert.equal(calls, 1);
  for (const [args, reason] of [
    [place({ stop: "101" }), /stopPrice must protect/], [place({ stop: "99.9" }), /at least 0\.5%/], [place({ symbol: "TSLA" }), /KEEP/],
    [place({ side: "HOLD" }), /side must be/], [place({ currency: "EUR" }), /only USD/], [place({ desk: "j9" }), /desk is invalid/],
    [place({ "order-ref": "joe|261222|other" }), /another desk/], [place({ "entry-type": "STP_LMT" }), /triggerPrice/],
    [["flatten", "--desk", "j", ...id, "--symbol", "SXR8"], /KEEP/], [["cancel", "--desk", "j", ...id], /exactly one/],
    [["recon", "--desk", "j", ...id, "--order-ref", "j|261222|thesis"], /orderRef is allowed only/],
    [["modify-stop", "--desk", "j", ...id, "--symbol", "KO", "--breakeven"], /exactly one/],
    [["status", "--intent-id", "short"], /intentId is invalid/],
  ]) {
    assert.equal(await run(args), 2, args.join(" "));
    assert.equal(output.status, "rejected");
    assert.match(output.reason, reason);
  }
  assert.equal(calls, 1, "nothing was sent");
  assert.equal(await run(place(), async () => new Response('{"status":"rejected","reason":"HALT"}', { status: 422 })), 1);
  assert.equal(await run(place(), async () => { throw new TypeError("fetch failed"); }), 1);
});

test("client pins the origin and paths and permits only a validated environment override", async () => {
  const previous = process.env.PAPER_DESK_EXECUTOR_ORIGIN;
  const requests = [];
  const options = { fetch: async (url, init) => {
    requests.push({ url, init });
    return new Response('{"status":"ok"}', { status: 200 });
  }, write: () => {} };
  try {
    delete process.env.PAPER_DESK_EXECUTOR_ORIGIN;
    assert.equal(await runClient(["health"], options), 0);
    assert.equal(requests.at(-1).url, "http://100.64.0.6:8470/v1/health");
    process.env.PAPER_DESK_EXECUTOR_ORIGIN = "http://100.64.255.254:1234";
    assert.equal(await runClient(["status", "--intent-id", "safe-id:123"], options), 0);
    assert.equal(requests.at(-1).url, "http://100.64.255.254:1234/v1/intents?intentId=safe-id%3A123");
    assert.equal(requests.at(-1).init.redirect, "error");
    assert.equal(await runClient(["halt", "--reason", "stop"], options), 0);
    assert.equal(requests.at(-1).url, "http://100.64.255.254:1234/v1/halt");
    const count = requests.length;
    for (const origin of ["", "http://localhost:8470", "http://127.0.0.1:8470", "http://169.254.169.254:80", "https://100.64.0.6:8470", "http://100.65.0.6:8470", "http://100.64.256.1:8470", "http://100.64.1.256:8470", "http://100.64.00.6:8470", "http://100.64.0.6:0", "http://100.64.0.6:65536", "http://100.64.0.6:8470/", "http://100.64.0.6:8470@evil.test", "http://100.64.0.6:8470?x=1", "http://100.64.0.6:8470#fragment"]) {
      process.env.PAPER_DESK_EXECUTOR_ORIGIN = origin;
      assert.equal(await runClient(["health"], options), 2);
    }
    assert.equal(requests.length, count);
  } finally {
    if (previous === undefined) delete process.env.PAPER_DESK_EXECUTOR_ORIGIN;
    else process.env.PAPER_DESK_EXECUTOR_ORIGIN = previous;
  }
});

test("reserved intent keys are rejected before execution", async (t) => {
  t.mock.method(console, "error", () => {});
  const ctx = await start(t);
  for (const key of ["__proto__", "constructor", "prototype"]) {
    for (const body of [valid({ intentId: key }), valid({ desk: key }), valid({ order: { ...valid().order, symbol: key } }), valid({ orderRef: `j|261006|${key}` })]) {
      const response = await post(ctx.url, body);
      assert.equal(response.status, 400);
      assert.equal(response.body.code, "invalid_intent");
    }
  }
  assert.equal(ctx.calls(), 0);
});

test("internal errors are recorded in audit and journal while clients receive stable errors", async (t) => {
  const logged = [];
  t.mock.method(console, "error", (error) => logged.push(error));
  const error = new Error("private diagnostic /state/internal-file at internal:123");
  const ctx = await start(t, { execute: async () => { throw error; } });
  const intent = valid();
  const response = await post(ctx.url, intent);
  assert.equal(response.status, 422);
  assert.equal(response.body.code, "executor_error");
  assert.equal(response.body.reason, "executor operation failed");
  assert.equal(JSON.stringify(response.body).includes("private diagnostic"), false);
  assert.equal(logged.includes(error), true);
  const events = readFileSync(openLedger(ctx.stateDir).auditPath, "utf8").trim().split("\n").map((row) => JSON.parse(row));
  assert.equal(events.find((row) => row.event === "executor_error").error.stack, error.stack);
  const replay = await post(ctx.url, intent);
  assert.equal(replay.body.code, "executor_error");
  const broken = await start(t);
  const ledger = openLedger(broken.stateDir);
  // Force a persistence failure with invalid JSON, without depending on permissions.
  writeFileSync(ledger.statePath, "private invalid JSON");
  const health = await fetch(`${broken.url}/v1/health`);
  assert.equal(health.status, 500);
  assert.deepEqual(await health.json(), { status: "rejected", code: "executor_error", reason: "executor operation failed" });
});

test("OPS-816 the 422 answer, its replay and the 400 answer name the rule with its numbers", async (t) => {
  t.mock.method(console, "error", () => {});
  const execute = async (intent) => evaluatePlacement(intent, { positions: [], openOrders: [] }, { placements: [] }, { stockType: "COMMON", usdToEur: 0.9205 });
  const ctx = await start(t, { execute });
  const intent = valid({ order: { ...valid().order, quantity: 60, limitPrice: 60.87, stopPrice: 60.4 } });
  const refusal = { code: "invalid_intent", reason: "intent validation failed", rule: "per_name_risk_eur", detail: "per-name risk 26.48 exceeds EUR 25", value: 26.48, limit: 25, quantity: 60 };
  for (const replay of [{}, { idempotentReplay: true }]) {
    const { status, body } = await post(ctx.url, intent);
    assert.equal(status, 422);
    const { observedAt: _observedAt, ...rest } = body;
    assert.deepEqual(rest, { status: "rejected", intentId: intent.intentId, desk: "j", action: "place", ...refusal, ...replay });
    assert.equal(JSON.stringify(body).includes(process.env.IB_DESK_ACCOUNT), false);
  }
  const invalid = await post(ctx.url, valid({ order: { ...valid().order, quantity: 0 } }));
  assert.equal(invalid.status, 400);
  assert.deepEqual(invalid.body, { status: "rejected", code: "invalid_intent", reason: "intent validation failed", rule: "quantity", detail: "quantity must be a positive integer", quantity: 0 });
});

test("OPS-816 a HALT names its rule alike before and during a placement", async (t) => {
  t.mock.method(console, "error", () => {});
  const ctx = await start(t, { execute: async (intent, _state, { getHalt }) => {
    openLedger(ctx.stateDir).setHalt("test");
    assertSideEffect(intent, { getHalt });
  } });
  const halt = { status: "rejected", desk: "j", action: "place", code: "invalid_intent", rule: "halt", detail: "HALT is active: new orders are refused" };
  for (const [intentId, reason] of [["j-halt-during", "intent validation failed"], ["j-halt-before", halt.detail]]) {
    const { status, body: { observedAt: _observedAt, ...body } } = await post(ctx.url, valid({ intentId }));
    assert.equal(status, 422);
    assert.deepEqual(body, { ...halt, intentId, reason });
  }
});

test("OPS-816 a rule never names itself once an order was sent or the error is internal", async (t) => {
  t.mock.method(console, "error", () => {});
  const publicRule = { rule: "notional_eur", detail: "detail" };
  for (const [sent, publicCode, code] of [[true, "invalid_intent", "uncertain"], [false, undefined, "executor_error"]]) {
    const ctx = await start(t, { execute: async (_intent, _state, { submission }) => { submission.sent = sent; throw Object.assign(new Error("internal"), { publicCode, publicRule }); } });
    const { body } = await post(ctx.url, valid());
    assert.equal(body.code, code);
    assert.equal(Object.hasOwn(body, "rule") || Object.hasOwn(body, "detail"), false);
  }
});

test("CLI modify-stop produces the exact shape for either selector and rejects malformed options before fetch", async () => {
  const base = ["modify-stop", "--desk", "J", "--intent-id", "j-trail-cli", "--symbol", "aapl", "--stop", "100"];
  const seen = [];
  const options = { fetch: async (_url, request) => {
    const intent = parseIntent(JSON.parse(request.body)); seen.push(intent);
    return new Response(JSON.stringify({ status: "ok" }), { status: 200 });
  }, write: () => {} };
  for (const selector of [["--order-id", "21"], ["--order-ref", "J|261006|Trail"]]) assert.equal(await runClient([...base, ...selector], options), 0);
  assert.deepEqual(seen[0].order, { stopPrice: 100 }); assert.equal(seen[0].symbol, "AAPL"); assert.equal(seen[0].orderId, 21);
  assert.equal(seen[1].orderRef, "j|261006|Trail"); assert.equal(seen[1].orderId, undefined);
  const before = seen.length;
  for (const argv of [
    base, [...base, "--order-id", "21", "--order-ref", "j|261006|trail"],
    ...["1.5", "0", "-1", "NaN", "Infinity"].map((id) => [...base, "--order-id", id]),
    ...["0", "-1", "NaN", "Infinity"].map((price) => [...base.slice(0, -1), price, "--order-id", "21"]),
    [...base, "--order-id", "21", "--quantity", "3"], [...base, "--order-id", "21", "--side", "SELL"],
    [...base, "--order-id", "21", "--currency", "USD"], [...base, "--order-id", "21", "--limit", "99"],
    [...base, "--order-ref", "joe|261006|trail"],
    ["modify-stop", "--desk", "j", "--intent-id", "j-trail-cli", "--stop", "100", "--order-id", "21"],
  ]) assert.notEqual(await runClient(argv, options), 0);
  assert.equal(seen.length, before);
});

for (const mode of ['failure', 'slow', 'pacing']) test(`FX ${mode} cannot change or delay place/flatten/recon results or ledger health`, async t => {
  const ctx = await start(t);
  const before = await (await fetch(`${ctx.url}/v1/health`)).text();
  const beforeLedger = readFileSync(openLedger(ctx.stateDir).statePath);
  let started;
  const ready = new Promise(resolve => { started = resolve; });
  const sampler = createFxSampler({ root: ctx.stateDir, now: () => Date.parse('2026-10-26T13:30:00Z'), timeoutMs: 5000,
    request: async ({ signal }) => {
      started();
      if (mode === 'slow') await new Promise((_, reject) => signal.addEventListener('abort', () => reject(new Error('synthetic timeout')), { once: true }));
      throw Object.assign(new Error('synthetic failure'), { reason: mode === 'pacing' ? 'pacing_rejected' : 'quote_failed' });
    },
  });
  t.after(() => sampler.close());
  const sampling = sampler.tick(); await ready;
  const deadline = new Promise((_, reject) => { const timer = setTimeout(() => reject(new Error('intent waited on FX')), 1000); timer.unref(); t.after(() => clearTimeout(timer)); });
  for (const action of ['place', 'flatten', 'recon']) {
    const intent = valid({ intentId: `j-fx-${mode}-${action}`, action, ...(action === 'place' ? {} : { order: undefined }) });
    const result = await Promise.race([post(ctx.url, intent), deadline]);
    assert.equal(result.status, 200);
    assert.equal(JSON.stringify(result.body), JSON.stringify(okResult(intent)));
  }
  if (mode === 'slow') sampler.close();
  await sampling;
  // Repeat health comparison with no trading writes between the samples.
  const afterOrders = await (await fetch(`${ctx.url}/v1/health`)).text();
  const ledgerAfterOrders = readFileSync(openLedger(ctx.stateDir).statePath);
  await sampler.tick();
  assert.equal(await (await fetch(`${ctx.url}/v1/health`)).text(), afterOrders);
  assert.deepEqual(readFileSync(openLedger(ctx.stateDir).statePath), ledgerAfterOrders);
  assert.ok(before.includes('ledgerPercent'));
  assert.ok(beforeLedger.length > 0);
});

test('whole simulated paper day with FX and capture running leaves ledgerPercent and health byte-identical', async t => {
  const stateDir = tempDir("paper-desk-");
  let fx;
  const capture = createCapture(path.join(stateDir, 'results-input.jsonl'), {}, {
    account: 'synthetic-account', attribute: () => ({ desk: 'j' }), executionTime: Date.parse,
  });
  const ctx = await start(t, { stateDir, beforePrune: state => capture({ ...state, resultsFxSampler: fx }) });
  t.after(() => capture.close());
  const before = await (await fetch(`${ctx.url}/v1/health`)).text();
  const ledger = openLedger(ctx.stateDir), bytes = readFileSync(ledger.statePath);
  let now = Date.parse('2026-10-26T13:30:00Z'), calls = 0;
  const sampler = createResultsSampler({ root: ctx.stateDir, now: () => now, request: async () => { calls++; return '0.90000000'; }, ledger,
    capture: state => { fx = state.resultsFxSampler; capture(state); } });
  t.after(() => sampler.close());
  for (let minute = 0; minute <= 395; minute++) {
    now = Date.parse('2026-10-26T13:30:00Z') + minute * 60_000;
    await sampler.tick();
    assert.equal(await (await fetch(`${ctx.url}/v1/health`)).text(), before);
  }
  assert.equal(calls, 27);
  assert.deepEqual(readFileSync(ledger.statePath), bytes);
});

test('capture-only health port reserves 8472 and refuses mailbox or arbitrary ports', async () => {
  const { resultsHealthPort } = await import('./server.mjs');
  assert.equal(resultsHealthPort(), 8472);
  assert.equal(resultsHealthPort('8472'), 8472);
  for (const port of ['8471', '8470', '0', '8472.0', '08472']) assert.throws(() => resultsHealthPort(port));
});

for (const stage of ['admission', 'save']) for (const code of ['unavailable', 'ENOSPC', 'EIO']) {
  test(`capture ${code} at ${stage} never fails HTTP intents or idempotent replay`, async t => {
    const logs = t.mock.method(console, 'error', () => {});
    let failure = true, currentId;
    const ctx = await start(t, { beforePrune: state => {
      if (failure && (stage === 'admission' || state.intents.has(currentId))) throw Object.assign(new Error('synthetic-private-value'), { code });
    } });
    const ledger = openLedger(ctx.stateDir), state = ledger.load();
    state.intents.set('expired-capture-evidence', { action: 'place', status: 'done', finishedAt: '2020-01-01T00:00:00Z', result: { evidence: 'synthetic-evidence' } });
    // Seed without retention so admission itself can prove fail-open retention.
    const disk = JSON.parse(readLedgerSnapshot(ledger.statePath));
    disk.intents = Object.fromEntries(state.intents);
    writeFileSync(ledger.statePath, JSON.stringify(disk));
    for (const action of ['place', 'flatten', 'recon', 'cancel']) {
      const intent = valid({ intentId: `synthetic-${stage}-${code}-${action}`, action,
        ...(action === 'place' ? {} : { order: undefined }), ...(action === 'cancel' ? { orderId: 123 } : {}) });
      currentId = intent.intentId;
      const result = await post(ctx.url, intent);
      assert.equal(result.status, 200);
      assert.deepEqual(result.body, okResult(intent));
      const beforeReplay = ctx.calls();
      const replay = await post(ctx.url, intent);
      assert.equal(replay.status, 200);
      assert.equal(replay.body.idempotentReplay, true);
      assert.equal(ctx.calls(), beforeReplay);
    }
    assert.equal(ctx.calls(), 4);
    const retained = JSON.parse(readLedgerSnapshot(ledger.statePath));
    if (stage === 'admission') assert.equal(retained.intents['expired-capture-evidence'].result.evidence, 'synthetic-evidence');
    assert.equal(retained.resultsCapture.ok, false);
    assert.equal(retained.resultsCapture.code, code);
    assert.equal(retained.resultsCaptureAlerts.length, 1);
    assert.equal(retained.resultsCaptureAlerts[0].code, code);
    const health = await (await fetch(`${ctx.url}/v1/health`)).json();
    assert.equal(health.status, 'degraded');
    assert.equal(health.resultsCapture.ok, false);
    assert.equal(health.resultsCapture.degraded, true);
    assert.equal(health.resultsCapture.ledgerBytes, readLedgerSnapshot(ledger.statePath).length);
    assert.equal(health.resultsCapture.ledgerMaxBytes, MAX_STATE_BYTES);
    assert.equal(health.resultsCapture.admissionThresholdBytes, CAPTURE_DEGRADED_ADMISSION_BYTES);
    assert.equal(health.resultsCapture.newAdmissionsBlocked, false);
    assert.equal(health.halt.active, false);
    assert.equal(health.resultsCapture.code, code);
    assert.equal(JSON.stringify([health.resultsCapture, retained.resultsCaptureAlerts, logs.mock.calls]).includes('synthetic-private-value'), false);
    // Admission capture alone cannot resolve an outage before full catch-up.
    assert.equal(logs.mock.callCount(), 1);
    failure = false;
    const recovered = await post(ctx.url, valid({ intentId: `synthetic-recovered-${stage}-${code}` }));
    assert.equal(recovered.status, 200);
    const after = await (await fetch(`${ctx.url}/v1/health`)).json();
    assert.equal(after.resultsCapture.ok, true);
    assert.equal(after.status, 'ok');
    assert.equal(after.resultsCapture.degraded, false);
    assert.ok(after.resultsCapture.lastRecoveredAt);
    assert.equal(JSON.parse(readLedgerSnapshot(ledger.statePath)).intents['expired-capture-evidence'], undefined);
  });
}

test('capture cap publishes degraded health and refuses new placements while replay, cancel, flatten and recon stay available', async t => {
  const logs = t.mock.method(console, 'error', () => {});
  t.mock.method(console, 'warn', () => {});
  const ctx = await start(t, { beforePrune: () => { throw Object.assign(new Error('synthetic-private-value'), { code: 'ENOSPC' }); } });
  const replayIntent = valid({ intentId: 'synthetic-replay-at-cap' });
  assert.equal((await post(ctx.url, replayIntent)).status, 200);
  const ledger = openLedger(ctx.stateDir);
  const disk = JSON.parse(readLedgerSnapshot(ledger.statePath));
  disk.intents['synthetic-expired-evidence'] = { action: 'place', status: 'done', finishedAt: '2020-01-01T00:00:00Z', result: { padding: 'x'.repeat(CAPTURE_DEGRADED_ADMISSION_BYTES + 1024) } };
  // Simulate the FIRST capture failure at the cap as well as sustained failures.
  delete disk.resultsCapture;
  delete disk.resultsCaptureAlerts;
  writeFileSync(ledger.statePath, JSON.stringify(disk));
  for (let i = 0; i < 3; i++) {
    const refused = valid({ intentId: `synthetic-new-at-cap-${i}` });
    assert.deepEqual(await post(ctx.url, refused), { status: 422, body: {
      status: 'rejected', code: 'results_capture_degraded_ledger_cap', reason: 'results_capture_degraded_ledger_cap',
    } });
    assert.equal(JSON.parse(readLedgerSnapshot(ledger.statePath)).intents[refused.intentId], undefined);
  }
  assert.equal(ctx.calls(), 1);
  const health = await (await fetch(`${ctx.url}/v1/health`)).json();
  assert.equal(health.status, 'degraded');
  assert.equal(health.resultsCapture.newAdmissionsBlocked, true);
  assert.equal(health.resultsCapture.ledgerBytes, readLedgerSnapshot(ledger.statePath).length);
  assert.equal(health.resultsCapture.ledgerMaxBytes, MAX_STATE_BYTES);
  assert.equal(health.resultsCapture.admissionThresholdBytes, CAPTURE_DEGRADED_ADMISSION_BYTES);
  assert.equal(health.halt.active, false);
  assert.equal(health.brakes.placementBlockedOnInitDay, false);
  const replay = await post(ctx.url, replayIntent);
  assert.equal(replay.status, 200);
  assert.equal(replay.body.idempotentReplay, true);
  assert.equal(ctx.calls(), 1);
  for (const action of ['cancel', 'flatten', 'recon']) {
    const intent = valid({ intentId: `synthetic-safety-at-cap-${action}`, action, order: undefined,
      ...(action === 'cancel' ? { orderId: 123 } : {}) });
    assert.deepEqual(await post(ctx.url, intent), { status: 200, body: okResult(intent) });
  }
  assert.equal(ctx.calls(), 4);
  const retained = JSON.parse(readLedgerSnapshot(ledger.statePath));
  assert.ok(retained.intents['synthetic-expired-evidence']);
  assert.equal(fs.existsSync(ledger.reconEvidencePath), false);
  assert.equal(logs.mock.calls.filter(call => JSON.parse(call.arguments[0]).event === 'results_capture_failed').length, 2);
  assert.equal(JSON.stringify([health, retained.resultsCaptureAlerts, logs.mock.calls]).includes('synthetic-private-value'), false);
});

test('board health stays degraded when capture succeeds but catch-up fails and clears only after durable recovery', async t => {
  const logs = t.mock.method(console, 'error', () => {});
  const ctx = await start(t, { beforePrune: () => {} });
  let failing = true;
  const ledger = openLedger(ctx.stateDir, { beforePrune: () => {
    if (failing) throw Object.assign(new Error('synthetic-private-value'), { code: 'ENOSPC' });
  } });
  const state = ledger.load();
  state.intents.set('synthetic-expired-recon', { action: 'recon', status: 'done', finishedAt: '2020-01-01T00:00:00Z', result: { executions: [{ padding: 'x'.repeat(10000) }] } });
  ledger.save(state);
  const failedBytes = readLedgerSnapshot(ledger.statePath).length;
  failing = false;
  const rename = fs.renameSync;
  let pruneFails = true;
  t.mock.method(fs, 'renameSync', (from, to) => {
    if (pruneFails && to === ledger.reconEvidencePath) throw Object.assign(new Error('synthetic-private-value'), { code: 'EIO' });
    return rename(from, to);
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });
  ledger.save(state);
  const beforeHealth = readLedgerSnapshot(ledger.statePath);
  const health = await (await fetch(`${ctx.url}/v1/health`)).json();
  assert.equal(health.status, 'degraded');
  assert.equal(health.resultsCapture.ok, false);
  assert.equal(health.resultsCapture.code, 'EIO');
  assert.equal(health.resultsCapture.lastRecoveredAt, undefined);
  assert.deepEqual(readLedgerSnapshot(ledger.statePath), beforeHealth);
  assert.ok(state.resultsCaptureAlerts.every(row => !row.resolvedAt));
  pruneFails = false;
  ledger.save(state);
  const recovered = await (await fetch(`${ctx.url}/v1/health`)).json();
  assert.equal(recovered.status, 'ok');
  assert.equal(recovered.resultsCapture.ok, true);
  assert.equal(recovered.resultsCapture.degraded, false);
  assert.ok(recovered.resultsCapture.lastRecoveredAt);
  assert.ok(recovered.ledgerBytes < failedBytes);
  assert.ok(state.resultsCaptureAlerts.every(row => row.resolvedAt));
  assert.equal(logs.mock.callCount(), 2);
});


test("CLI STP-LMT and breakeven emit validated requests and reject unsafe combinations before fetch", async () => {
  const seen = [];
  const options = { fetch: async (_url, request) => { seen.push(parseIntent(JSON.parse(request.body))); return new Response(JSON.stringify({ status: "ok" })); }, write: () => {} };
  const base = ["place", "--desk", "j", "--intent-id", "j-stplmt-cli", "--symbol", "AAPL", "--quantity", "2", "--limit", "101", "--stop", "99", "--side", "BUY"];
  assert.equal(await runClient(base, options), 0);
  assert.equal(seen.at(-1).order.entryType, undefined);
  assert.equal(await runClient([...base, "--entry-type", "STP_LMT", "--trigger", "100"], options), 0);
  assert.equal(seen.at(-1).order.entryType, "STP_LMT"); assert.equal(seen.at(-1).order.triggerPrice, 100);
  const modify = ["modify-stop", "--desk", "j", "--intent-id", "j-breakeven-cli", "--symbol", "AAPL"];
  for (const selector of [["--order-id", "21"], ["--order-ref", "J|261006|entry"]]) {
    assert.equal(await runClient([...modify, "--breakeven", ...selector], options), 0);
    assert.deepEqual(seen.at(-1).order, { breakeven: true });
  }
  const before = seen.length;
  for (const argv of [
    [...base, "--entry-type", "STP_LMT"], [...base, "--trigger", "100"],
    [...base, "--entry-type", "MKT"], [...base, "--entry-type", "STP_LMT", "--trigger", "102"],
    [...base, "--breakeven"], [...modify, "--order-id", "21", "--breakeven", "--stop", "100"],
    [...modify, "--order-id", "21", "--breakeven", "true"], [...modify, "--order-id", "21", "--breakeven", "--breakeven"],
    [...modify, "--breakeven"], [...modify, "--order-id", "21", "--breakeven", "--entry-type", "LMT"],
    ["health", "--breakeven"], ["recon", "--desk", "j", "--intent-id", "j-recon-test", "--trigger", "100"],
  ]) assert.notEqual(await runClient(argv, options), 0);
  assert.equal(seen.length, before);
});
