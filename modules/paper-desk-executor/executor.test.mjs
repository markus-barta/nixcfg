import "../../tests/paper-desk-account-fixture.mjs";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { spawnSync } from "node:child_process";
import test from "node:test";
import { readFileSync, rmSync } from "node:fs";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import path from "node:path";
import { Readable } from "node:stream";
import { createExecutorAttribution } from "../../hosts/hsb0/docker/joe-board-pusher/executor-attribution.mjs";
import { createServer } from "./server.mjs";
import { executeIntent } from "./executor.mjs";
import { deskPositions, flattenOwned, freshMarks, openSession, pnlPerDesk, publicSnapshot, readPusherExecutions, reconcileDeskPositions } from "./ib.mjs";
import { brakeUsage, digest, parseIntent, newYorkDay } from "./policy.mjs";
import { runClient } from "./client/paper-intent.mjs";
import { openLedger } from "./state.mjs";
import { attributionConfig } from "./attribution.mjs";
import { tempDir } from "./test-temp.mjs";

const ACCOUNT = "DU0000001";

test("startup requires an explicit paper account and pins requests to that account", () => {
  const script = `
    import { assertTargetAccount } from "./ib.mjs";
    assertTargetAccount();
    let refused = false;
    try { assertTargetAccount("DU0000002"); } catch { refused = true; }
    if (!refused) throw new Error("foreign paper account was accepted");
    process.env.IB_DESK_ACCOUNT = "DU0000002";
    refused = false;
    try { assertTargetAccount(); } catch { refused = true; }
    if (!refused) throw new Error("runtime account pin changed");
  `;
  const valid = spawnSync(process.execPath, ["--input-type=module", "-e", script], {
    cwd: new URL(".", import.meta.url), encoding: "utf8",
    env: { ...process.env, IB_DESK_ACCOUNT: ACCOUNT },
  });
  assert.equal(valid.status, 0, valid.stderr);

  for (const account of [undefined, "", "U0000001", "not-an-account", " DU0000001", "DU0000001\n"]) {
    const childEnv = { ...process.env };
    delete childEnv.IB_DESK_ACCOUNT;
    if (account !== undefined) childEnv.IB_DESK_ACCOUNT = account;
    const child = spawnSync(process.execPath, ["server.mjs"], {
      cwd: new URL(".", import.meta.url), encoding: "utf8",
      env: childEnv,
      timeout: 5000,
    });
    assert.equal(child.status, 1, child.stderr);
    assert.match(child.stderr, /IB_DESK_ACCOUNT must configure a paper account/);
    assert.doesNotMatch(child.stderr, /listening/);
  }
});
const events = Object.fromEntries(["error", "connected", "disconnected", "managedAccounts", "position", "positionEnd", "openOrder", "openOrderEnd", "execDetails", "execDetailsEnd", "nextValidId", "orderStatus", "contractDetails", "contractDetailsEnd", "accountUpdateMulti", "accountUpdateMultiEnd", "commissionReport", "tickPrice", "tickString", "tickSnapshotEnd"].map((key) => [key, key]));
const contract = (symbol = "AAPL", conId = 1) => ({ symbol, conId, secType: "STK", currency: "USD", exchange: "SMART" });
// Keep order dates on the same New York clock as fills and history coverage,
// including tests that freeze Date themselves.
const ref = (desk = "j", thesis = "test", now = Date.now()) => `${desk}|${newYorkDay(now).slice(2).replaceAll("-", "")}|${thesis}`;
const fill = (overrides = {}) => ({ contract: contract(), execution: { execId: "fill.1", acctNumber: ACCOUNT, clientId: 705, orderRef: ref(), side: "BOT", shares: 2, price: 100, time: `${newYorkDay().replaceAll("-", "")} 15:00:00`, orderId: 20, ...overrides } });
const order = (overrides = {}) => ({ ...contract(), orderId: 30, clientId: 705, action: "BUY", orderType: "LMT", quantity: 2, orderRef: ref(), parentId: 0, status: "Submitted", ...overrides });
function intent(action = "place", overrides = {}) {
  return parseIntent({ schema: "barta.paper-desk-intent.v2", intentId: "j-executor-test", desk: "j", action, createdAt: new Date(Date.now() - 1000).toISOString(), expiresAt: new Date(Date.now() + 300000).toISOString(), ...(action === "place" ? { orderRef: ref(), order: { symbol: "AAPL", side: "BUY", quantity: 2, limitPrice: 100, stopPrice: 99, currency: "USD" } } : {}), ...overrides });
}
function ledger() { return { initializedAt: new Date().toISOString(), intents: new Map(), placements: [], executions: [] }; }
function intradayCoverage() {
  const now = Date.now();
  let midnight = Math.floor(now / 3600000) * 3600000;
  while (newYorkDay(midnight - 3600000) === newYorkDay(now)) midnight -= 3600000;
  return { status: "known", gaps: [{ fromInclusive: new Date(midnight).toISOString(), toExclusive: new Date(now).toISOString(), reason: "no authoritative completeness receipt" }], target: { fromInclusive: new Date(midnight - 86400000).toISOString(), toExclusive: new Date(now).toISOString() } };
}
function harness(options = {}) {
  const broker = { managedAccounts: ACCOUNT, positionRequests: [], positions: [], orders: [], executions: [], commissions: [], placed: [], cancelled: [], connections: [], executionRequests: [], marketDataTypes: [], markRequests: [], live: new Set(), ...options };
  class FakeIB extends EventEmitter {
    constructor({ clientId }) { super(); this.clientId = clientId; this.autoCancelled = new Set(); }
    connect() {
      assert.equal(broker.live.has(this.clientId), false, "duplicate client session");
      broker.live.add(this.clientId); broker.connections.push(this.clientId);
      this.emit(events.connected);
    }
    disconnect() { broker.live.delete(this.clientId); this.emit(events.disconnected); }
    reqManagedAccts() { this.emit(events.managedAccounts, broker.managedAccounts); }
    reqPositions() { broker.positionRequests.push(this.clientId); for (const row of broker.positions) this.emit(events.position, ACCOUNT, row, row.position, row.averageCost || 100); this.emit(events.positionEnd); }
    reqAllOpenOrders() { for (const row of broker.orders) { this.emit(events.openOrder, row.orderId, row, { ...row, totalQuantity: row.quantity }, { status: row.status }); if (!broker.noOrderEvidence) this.emit(events.orderStatus, row.orderId, row.status, row.filled || 0, row.quantity - (row.filled || 0), 0, 0, row.parentId, 0, row.clientId); } if (!broker.noCancelOrdersEnd || !broker.cancelled.length) this.emit(events.openOrderEnd); }
    reqExecutions(id, filter) {
      broker.executionRequests.push({ id, filter });
      if (broker.executionError) this.emit(events.error, new Error("execution snapshot failed"), 201, id);
      for (const row of broker.executions) this.emit(events.execDetails, id, row.contract, row.execution);
      for (const fee of broker.commissions) this.emit(events.commissionReport, fee);
      if (!broker.noCancelExecutionsEnd || !broker.cancelled.length) this.emit(events.execDetailsEnd, broker.wrongExecutionRequest ? id + 1 : id);
      broker.onExecutionRequest?.(this, id);
    }
    reqIds() { this.emit(events.nextValidId, 100 + broker.placed.length); }
    reqContractDetails(id, request) { this.emit(events.contractDetails, id, { contract: broker.resolve ? broker.resolve(request) : contract(request.symbol, request.symbol === "AAPL" ? 1 : 2), stockType: broker.stockType ?? "COMMON", minTick: Object.hasOwn(broker, "minTick") ? broker.minTick : 0.01 }); this.emit(events.contractDetailsEnd, id); broker.onContractDetails?.(this); }
    reqAccountUpdatesMulti(id) { this.emit(events.accountUpdateMulti, id, ACCOUNT, "", "ExchangeRate", "1", "EUR"); this.emit(events.accountUpdateMulti, id, ACCOUNT, "", "ExchangeRate", "0.9", "USD"); this.emit(events.accountUpdateMultiEnd, id); broker.onFx?.(); }
    cancelAccountUpdatesMulti() {}
    reqMarketDataType(type) { broker.marketDataTypes.push(type); this.marketDataType = type; }
    reqMktData(id, c) {
      assert.equal(this.marketDataType, 3, "delayed data must be selected before requesting quotes");
      broker.markRequests.push({ id, contract: c });
      broker.onMarkRequest?.(this, id, c);
      if (broker.mark354) this.emit(events.error, new Error("Requested market data is not subscribed; delayed data is available"), 354, id);
      if (broker.mark10089) this.emit(events.error, new Error("Requested market data is not subscribed"), 10089, id);
      if (broker.mark10167) this.emit(events.error, new Error("Requested market data is not subscribed. Displaying delayed market data."), 10167, id);
      if (!broker.noMark && !broker.noMarkSymbols?.includes(c.symbol)) for (const [field, price] of broker.quotes || [[4, broker.mark ?? 101]]) this.emit(events.tickPrice, id, field, price);
      if (broker.delayedLastTimestamp !== undefined) this.emit(events.tickString, id, 88, String(broker.delayedLastTimestamp));
      if (!broker.noMarkEnd) this.emit(events.tickSnapshotEnd, id);
      broker.onMark?.(this);
    }
    cancelMktData(id) { if (broker.markCancel300) this.emit(events.error, new Error("Can't find EId with tickerId"), 300, id); }
    placeOrder(id, c, value) {
      broker.placed.push({ id, contract: { ...c }, order: { ...value }, clientId: this.clientId });
      if (broker.errorOnPlace) this.emit(events.error, new Error("paper rejection"), 201, id);
      if (!broker.noAck && !broker.noStatusAck && !(broker.missingStopAck && value.orderType === "STP")) this.emit(events.orderStatus, id, broker.partial ? "Submitted" : value.orderType === "MKT" ? "Filled" : "Submitted", broker.badQuantity ? 0 : broker.partial ? 1 : value.orderType === "MKT" ? value.totalQuantity : 0, broker.badQuantity ? 0 : broker.partial ? 1 : value.orderType === "MKT" ? 0 : value.totalQuantity, 100, 0, value.parentId, 0, this.clientId);
      if (broker.ackModification && broker.orders.some((row) => row.orderId === id && row.clientId === this.clientId)) {
        broker.orders = broker.orders.map((row) => row.orderId === id && row.clientId === this.clientId ? { ...row, ...value, quantity: value.totalQuantity } : row);
        if (!broker.noAck && !broker.noPriceAck) this.emit(events.openOrder, id, c, { ...value, clientId: this.clientId, ...broker.modificationAck }, { status: "Submitted" });
      }
      broker.afterPlace?.(broker.placed.length);
    }
    cancelOrder(id) {
      if (broker.autoCancelChildren) {
        for (const row of broker.orders.filter((row) => row.parentId === id && row.clientId === this.clientId)) this.autoCancelled.add(row.orderId);
        broker.orders = broker.orders.filter((row) => !this.autoCancelled.has(row.orderId));
      }
      broker.cancelled.push(id); if (!broker.keepCancelledOrder) broker.orders = broker.orders.filter((row) => row.orderId !== id);
      if (broker.errorOnCancel) this.emit(events.error, new Error("cancel rejection"), 201, id);
      if (broker.cancelErrorCode || this.autoCancelled.has(id)) this.emit(events.error, new Error("order is not cancellable or not found"), broker.cancelErrorCode || 161, broker.cancelErrorOrderId ?? id);
      if (broker.cancel202) this.emit(events.error, new Error("Order Canceled"), 202, broker.cancel202OrderId ?? id);
      if (!broker.noCancelAck && (!this.autoCancelled.has(id) || broker.autoCancelChildAck)) this.emit(events.orderStatus, id, broker.cancelStatus || "Cancelled", broker.cancelFilled || 0, 0, 0, 0, 0, 0, this.clientId);
      broker.afterCancel?.();
    }
  }
  const connect = async (id, sessionOptions) => {
    const session = await openSession(id, broker.wrongExecutionRequest ? 5 : 1000, { ...sessionOptions, IBApi: FakeIB, EventName: events, wait: broker.wait || (async () => {}) });
    if (!sessionOptions?.ordersOnly) await broker.onSnapshot?.(session);
    return session;
  };
  const history = { schema: "inspr.joe.best-available-history.v1", version: 1, account: ACCOUNT, executions: options.history || [], coverage: { status: "complete", gaps: [], target: { fromInclusive: new Date(Date.now() - 40 * 86400000).toISOString(), toExclusive: new Date().toISOString() } } };
  if (options.coverage) history.coverage = options.coverage;
  const readHistory = (file, now = Date.now(), _readFile, historyOptions) => readPusherExecutions(file, now, () => { if (options.missingHistory) throw new Error("ENOENT"); return JSON.stringify(history); }, historyOptions);
  const config = { resultsCaptureEnabled: true, clientIds: { executor: 705, recon: 700 }, ownership: { j: [702], j2: [706], j5: [703], joe: [701], joel: [704] }, ownershipLedger: "/pusher-state/family-history.json", blockOnInitDay: false };
  const run = (value, state = ledger(), context = {}) => executeIntent(value, state, { halt: { active: false }, saveState: () => {}, ...context }, { config, connect, readHistory });
  return { broker, run, connect, readHistory, config, runtime: { config, connect, readHistory } };
}

test("recon and placement refuse any managed-account list other than the configured paper account", async (t) => {
  const cases = [
    ["different paper account", "DU0000002"],
    ["paper and live accounts", `${ACCOUNT},U0000001`],
    ["empty account list", ""],
    ["live account only", "U0000001"],
  ];
  for (const [label, managedAccounts] of cases) for (const action of ["recon", "place"]) {
    await t.test(`${action}: ${label}`, async () => {
      const h = harness({ managedAccounts }), state = ledger();
      const before = structuredClone(state);
      let saves = 0;
      await assert.rejects(h.run(intent(action), state, { saveState: () => { saves += 1; } }), /managed account is not exactly the paper account/);
      assert.deepEqual(h.broker.connections, [h.config.clientIds.recon]);
      assert.deepEqual(h.broker.positionRequests, [], "refusal must precede reqPositions");
      assert.deepEqual(h.broker.executionRequests, []);
      assert.deepEqual(h.broker.placed, [], "refusal must precede placeOrder");
      assert.deepEqual(state.placements, [], "refusal must not reserve a placement");
      assert.equal(state.intents.size, 0, "refusal must not reserve an intent");
      assert.deepEqual(state, before, "refusal must leave the ledger unchanged");
      assert.equal(saves, 0, "refusal must not persist a ledger reservation");
      assert.equal(h.broker.live.size, 0, "refused sessions must disconnect");
    });
  }
});

test("pusher history accepts files up to 32 MiB (the pusher writer cap) and refuses larger files before reading", (t) => {
  const now = Date.now();
  const ledgerPath = "/pusher-state/family-history.json";
  const history = { schema: "inspr.joe.best-available-history.v1", version: 1, account: ACCOUNT, executions: [fill()], coverage: { status: "complete", gaps: [], target: { fromInclusive: new Date(now - 40 * 86400000).toISOString(), toExclusive: new Date(now).toISOString() } } };
  let size = 20 * 1024 * 1024;
  t.mock.method(fs, "statSync", (file) => { assert.equal(file, ledgerPath); return { size }; });
  const read = t.mock.method(fs, "readFileSync", (file, encoding) => { assert.equal(file, ledgerPath); assert.equal(encoding, "utf8"); return JSON.stringify(history); });
  syncBuiltinESMExports();
  try {
    for (size of [20 * 1024 * 1024, 32 * 1024 * 1024]) {
      const rows = readPusherExecutions(ledgerPath, now);
      assert.equal(rows.length, 1);
      assert.equal(rows[0].execution.execId, history.executions[0].execution.execId);
    }
    size = 32 * 1024 * 1024 + 1;
    assert.throws(() => readPusherExecutions(ledgerPath, now), /durable ownership ledger unavailable: ownership history exceeds size limit/);
    assert.equal(read.mock.callCount(), 2, "oversized history must be refused before reading");
  } finally {
    t.mock.restoreAll();
    syncBuiltinESMExports();
  }
});

test("executeIntent places accepted tagged bracket on initialization day using distinct sequential sessions", async () => {
  const h = harness(); const state = ledger();
  const result = await h.run(intent(), state);
  assert.equal(result.status, "ok"); assert.deepEqual(h.broker.connections, [700, 705]);
  assert.equal(h.broker.placed.length, 2); assert.ok(h.broker.placed.every((row) => row.order.orderRef === ref()));
  assert.equal(state.placements[0].status, "submitted"); assert.equal(h.broker.live.size, 0);
});

const liveOwnership = { j: [27, 28, 29, 50, 51, 52, 53, 54, 55, 56, 76, 78, 79, 80, 83, 702], j2: [706], j5: [703], joe: [22, 89, 90, 91, 119, 130, 131, 148, 151, 152, 701], joel: [704] };
const flatContracts = [contract("AMD", 2), contract("AVGO", 3), contract("NVDA", 4)];
const keptPositions = () => [{ ...contract("SXR8", 5), currency: "EUR", position: 1401 }, { ...contract("TSLA", 6), position: 1 }, { ...contract("MU", 7), position: 0 }, { ...contract("AMZN", 8), position: 0 }];
function accountFlatHistory() {
  const rows = flatContracts.flatMap((c, index) => [
    { contract: c, execution: fill({ execId: `${c.symbol}-buy.1`, clientId: [27, 76, 79][index], shares: [1, 2, 4][index], time: "2026-09-22T15:00:00Z", orderRef: undefined, orderId: undefined }).execution },
    { contract: c, execution: fill({ execId: `${c.symbol}-sell.1`, clientId: [119, 130, 131][index], shares: [1, 2, 4][index], side: "SLD", time: "2026-09-23T15:00:00Z", orderRef: undefined, orderId: undefined }).execution },
  ]);
  return [...rows, ...[229, 28].map((clientId, index) => ({ contract: flatContracts[2], execution: fill({ execId: `NVDA-unmapped-${index}.1`, clientId, shares: 1, side: index ? "SLD" : "BOT", time: `2026-10-06T16:0${index}:00Z`, orderRef: undefined, orderId: undefined }).execution }))];
}
const newNvdaFill = () => ({ contract: flatContracts[2], execution: fill({ execId: "NVDA-new.1", shares: 2, time: "2026-10-07T19:00:00Z", orderRef: "j|261007|new" }).execution });
function flatHarness(options = {}) {
  const h = harness({ history: accountFlatHistory(), positions: keptPositions(), resolve: (request) => flatContracts.find((row) => row.symbol === request.symbol) || contract(request.symbol), ...options });
  h.config.ownership = liveOwnership;
  return h;
}

test("historical outside-client fills stay unassigned during place, recon and flatten", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-07T20:03:00Z") });
  const history = accountFlatHistory(), snapshot = { account: ACCOUNT, positions: keptPositions() };
  assert.deepEqual(deskPositions(history, liveOwnership, 705), []);
  assert.deepEqual(deskPositions(history, liveOwnership, 705, snapshot), []);
  assert.doesNotThrow(() => reconcileDeskPositions(history, snapshot, liveOwnership, 705));
  for (const desk of ["j", "joe"]) for (const action of ["place", "recon", "flatten"]) {
    const h = flatHarness(), state = ledger();
    const result = await h.run(intent(action, { desk, ...(action === "place" ? { orderRef: ref(desk) } : {}) }), state);
    assert.equal(result.status, "ok"); assert.deepEqual(state.deskPositions, []);
    assert.equal(result.ownershipSnapshot, undefined);
    if (action === "place") { assert.equal(h.broker.placed.length, 2); assert.equal(result.budget.concurrentBefore, 0); }
    else {
      assert.deepEqual(h.broker.placed, []);
      for (const name of ["j", "joe"]) assert.equal(brakeUsage(state).perDesk[name].concurrent, 0);
      if (action === "recon") { assert.deepEqual(result.deskPositions, []); assert.ok(result.positions.filter((row) => ["SXR8", "TSLA"].includes(row.symbol)).every((row) => row.keep)); }
      else assert.deepEqual(result.flattened, []);
    }
    assert.deepEqual(h.broker.cancelled, []); assert.equal(h.broker.live.size, 0);
  }
});

test("new tagged ownership after flat is exactly two shares for place, recon and flatten", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-07T20:03:00Z") });
  for (const action of ["place", "recon", "flatten"]) {
    const state = ledger();
    const h = flatHarness({ executions: [newNvdaFill()], positions: [...keptPositions(), { ...flatContracts[2], position: 2 }] });
    const result = await h.run(intent(action), state);
    assert.deepEqual(state.deskPositions.map((row) => [row.desk, row.symbol, row.quantity]), [["j", "NVDA", 2]]);
    if (action === "flatten") { assert.equal(result.flattened[0].quantity, 2); assert.equal(h.broker.placed[0].order.totalQuantity, 2); }
    if (action === "recon") { assert.equal(result.deskPositions[0].quantity, 2); assert.equal(brakeUsage(state).perDesk.j.concurrent, 1); assert.equal(brakeUsage(state).perDesk.joe.concurrent, 0); }
    assert.equal(h.broker.live.size, 0);
  }
});

test("a mismatched contract retains its old ownership and names the symbol before effects", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-07T20:03:00Z") });
  for (const action of ["place", "flatten", "cancel"]) {
    const owned = [newNvdaFill(), { ...newNvdaFill(), execution: fill({ execId: "owned-short.1", orderId: 120, side: "SLD", shares: 4, orderRef: "joe|261007|short" }).execution }];
    owned[0].execution.shares = 3;
    const h = flatHarness({ history: owned, positions: [...keptPositions(), { ...flatContracts[2], position: 1 }], orders: action === "cancel" ? [order({ ...flatContracts[2], clientId: 700 })] : [] });
    const snapshot = { account: ACCOUNT, positions: h.broker.positions };
    assert.deepEqual(deskPositions(owned, liveOwnership, 705, snapshot).map((row) => [row.desk, row.symbol, row.quantity]), [["j", "NVDA", 3], ["joe", "NVDA", -4]]);
    const overrides = action === "cancel" ? { orderId: 30 } : action === "place" ? { order: { ...intent().order, symbol: "NVDA" } } : {};
    await assert.rejects(h.run(intent(action, overrides)), /desk ownership does not reconcile with broker position for NVDA/);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
  }
});

test("outside-client untagged orders refuse cancellation even when the account is flat", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-07T20:03:00Z") });
  const h = flatHarness({ orders: [order({ ...flatContracts[1], clientId: 76, orderRef: "legacy" })] }), state = ledger();
  await assert.rejects(h.run(intent("cancel", { orderId: 30 }), state), /cancel target/);
  assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
});

test("recon gates the reset against the session supplying its latest execution replay", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-07T20:03:00Z") });
  const h = flatHarness({ executions: [newNvdaFill()], positions: [...keptPositions(), { ...flatContracts[2], position: 2 }], onSnapshot: (session) => {
    if (session.state.executionSnapshot.requestId === 880700) { session.state.executions = []; session.state.positions = keptPositions(); }
  } });
  const result = await h.run(intent("recon"));
  assert.deepEqual(result.deskPositions.map((row) => [row.desk, row.symbol, row.quantity]), [["j", "NVDA", 2]]);
});

test("saved ownership after bracket submission uses the placing session's new fills and positions", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-07T20:03:00Z") });
  let placing;
  const h = flatHarness({ history: [], onSnapshot: (session) => { if (session.state.executionSnapshot.requestId === 880705) placing = session.state; }, afterPlace: (count) => {
    if (count === 2) { placing.executions.push(newNvdaFill()); placing.positions.push({ ...flatContracts[2], position: 2 }); }
  } });
  const state = ledger();
  await h.run(intent("place", { order: { ...intent().order, symbol: "NVDA" } }), state);
  assert.deepEqual(state.deskPositions.map((row) => [row.desk, row.symbol, row.quantity]), [["j", "NVDA", 2]]);
});

test("flatten returns same-session ownership evidence after its closing fill makes the account flat", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-07T20:03:00Z") });
  let placing;
  const h = flatHarness({ executions: [newNvdaFill()], positions: [...keptPositions(), { ...flatContracts[2], position: 2 }], onSnapshot: (session) => { if (session.state.executionSnapshot.requestId === 880705) placing = session.state; }, afterPlace: () => {
    placing.executions.push({ contract: flatContracts[2], execution: fill({ execId: "NVDA-close.1", orderId: h.broker.placed[0].id, shares: 2, side: "SLD", time: new Date().toISOString() }).execution });
    placing.positions.find((row) => row.conId === 4).position = 0;
  } });
  const state = ledger(), result = await h.run(intent("flatten"), state);
  assert.equal(result.flattened[0].quantity, 2); assert.deepEqual(state.deskPositions, []);
  assert.equal(result.ownershipSnapshot, undefined); assert.equal(h.broker.live.size, 0);
});

test("pusher history stays strict by default for today's ownership gap", () => {
  const h = harness({ coverage: intradayCoverage() });
  assert.throws(() => h.readHistory(h.config.ownershipLedger), /coverage is incomplete|gaps require a fresh same-session/);
  assert.equal(h.readHistory(h.config.ownershipLedger, Date.now(), undefined, { allowIntradayGaps: true }).coverage.status, "known");
});

test("place accepts today's ownership gap with the recon session's fresh execution snapshot", async (t) => {
  const now = Date.parse("2026-10-07T19:13:00Z");
  t.mock.timers.enable({ apis: ["Date"], now });
  const coverage = intradayCoverage();
  coverage.target.toExclusive = coverage.gaps[0].toExclusive = new Date(now - 30000).toISOString();
  const executions = ["MSFT", "NVDA", "META"].map((symbol, index) => ({ contract: contract(symbol, index + 2), execution: fill({ execId: `other-${index}.1`, clientId: [701, 703, 704][index], orderRef: ref(["joe", "j5", "joel"][index]) }).execution }));
  for (const desk of ["j", "j2", "j5"]) {
    const state = ledger();
    const h = harness({ coverage, executions, positions: executions.map((row) => ({ ...row.contract, position: 2 })) });
    const result = await h.run(intent("place", { desk, orderRef: ref(desk) }), state);
    assert.deepEqual(result.ownershipHistory, { status: "complete" });
    assert.equal(state.ownershipComplete, true); assert.equal(state.deskPositions.length, 3);
    assert.equal(h.broker.placed.length, 2); assert.equal(state.placements[0].status, "submitted");
    assert.deepEqual(h.broker.connections, [700, 705]);
    assert.deepEqual(h.broker.executionRequests[0], { id: 880700, filter: { acctCode: ACCOUNT } });
    assert.equal(h.broker.live.size, 0);
  }
});

test("place and recon refuse missing, stale, wrong-account and uncovered recon execution snapshots", async (t) => {
  const now = Date.parse("2026-10-07T19:13:00Z");
  t.mock.timers.enable({ apis: ["Date"], now });
  const coverage = intradayCoverage();
  coverage.target.toExclusive = coverage.gaps[0].toExclusive = new Date(now - 30000).toISOString();
  for (const fault of ["missing", "incomplete", "stale", "wrong-account", "uncovered"]) for (const action of ["place", "recon"]) {
    const state = ledger();
    const h = harness({ coverage, executions: [fill({ clientId: 702 })], onSnapshot: (session) => {
      if (session.state.executionSnapshot.requestId !== 880700) return;
      if (fault === "missing") session.state.executionSnapshot = null;
      if (fault === "incomplete") session.state.executionSnapshot.completedAt = null;
      if (fault === "stale") session.state.executionSnapshot = { ...session.state.executionSnapshot, requestedAt: new Date(now - 120001).toISOString(), completedAt: new Date(now - 120001).toISOString() };
      if (fault === "wrong-account") session.state.executionSnapshot.account = "not-paper";
      if (fault === "uncovered") session.state.executionSnapshot.requestedAt = new Date(now - 30001).toISOString();
    } });
    const reason = fault === "uncovered" ? /gap is not covered by the same-session execution snapshot/ : /fresh same-session paper-account execution snapshot is missing or stale/;
    if (action === "place") {
      await assert.rejects(h.run(intent(), state), reason);
      assert.deepEqual(h.broker.connections, [700]); assert.deepEqual(state.placements, []);
    } else {
      const result = await h.run(intent("recon"), state);
      assert.equal(result.ownershipHistory.status, "unavailable"); assert.match(result.ownershipHistory.reason, reason);
      assert.equal(result.ownershipComplete, false); assert.deepEqual(result.deskPositions, []);
      assert.deepEqual(h.broker.connections, [700, 705]);
    }
    assert.equal(state.ownershipComplete, false); assert.deepEqual(state.deskPositions, []);
    assert.equal(state.resultsHistoryCoverage, null);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
    assert.equal(h.broker.live.size, 0);
  }
});

test("Results position proof time belongs to a complete snapshot, never a later streaming update", async (t) => {
  const now = Date.parse("2026-10-07T19:13:00Z");
  t.mock.timers.enable({ apis: ["Date"], now });
  const h = harness({ positions: [{ ...contract(), position: 2 }] });
  const session = await h.connect(700);
  try {
    assert.equal(session.state.positionsObservedAt, new Date(now).toISOString());
    t.mock.timers.tick(1000);
    session.api.emit(events.position, ACCOUNT, contract(), 1, 100);
    assert.equal(session.state.positionsObservedAt, null);
    session.api.emit(events.positionEnd);
    assert.equal(session.state.positionsObservedAt, new Date(now + 1000).toISOString());
  } finally { session.close(); }
});

test("recon accepts today's ownership gap only after the same session's execution request completed", async (t) => {
  const now = Date.parse("2026-10-07T19:13:00Z");
  t.mock.timers.enable({ apis: ["Date"], now });
  const coverage = intradayCoverage();
  coverage.target.toExclusive = coverage.gaps[0].toExclusive = new Date(now - 30000).toISOString();
  const bought = fill({ clientId: 702 }); const state = ledger();
  const h = harness({ coverage, executions: [bought], positions: [{ ...contract(), position: 2 }], onSnapshot: (session) => {
    assert.ok(session.state.executionSnapshot.completedAt);
    assert.ok(Date.parse(session.state.executionSnapshot.requestedAt) > Date.parse(coverage.gaps[0].toExclusive));
  } });
  const result = await h.run(intent("recon"), state);
  assert.deepEqual(result.ownershipHistory, { status: "complete" }); assert.equal(result.ownershipComplete, true);
  assert.equal(state.ownershipComplete, true); assert.equal(result.deskPositions[0].quantity, 2);
  assert.equal(state.ownershipSnapshot.observedAt, new Date(now).toISOString());
  assert.deepEqual(state.resultsHistoryCoverage, { status: coverage.status, target: coverage.target,
    gaps: coverage.gaps.map(({ fromInclusive, toExclusive }) => ({ fromInclusive, toExclusive })) });
  assert.equal(state.executions[0].execution.execId, bought.execution.execId);
  assert.deepEqual(h.broker.placed, []); assert.equal(h.broker.live.size, 0);
});

test("results history persists only bounds and gaps, excluding receipt lists; legacy ledgers remain readable", async (t) => {
  const now = Date.parse("2026-10-07T19:13:00Z");
  t.mock.timers.enable({ apis: ["Date"], now });
  const coverage = intradayCoverage();
  coverage.completeIntervals = [{ ...coverage.target, receiptIds: ["synthetic-complete-receipt"] }];
  coverage.knownIntervals = [{ ...coverage.target, receiptIds: ["synthetic-known-receipt"] }];
  coverage.gaps[0].receiptIds = ["synthetic-gap-receipt"];
  coverage.target.receiptIds = ["synthetic-target-receipt"];
  const root = tempDir("results-history-projection-");
  const store = openLedger(root), state = store.load();
  assert.equal(state.resultsHistoryCoverage, undefined);
  // Simulate an old round-4 ledger; reconciliation replaces the extra fields.
  state.resultsHistoryCoverage = structuredClone(coverage); store.save(state);
  const loaded = store.load();
  const h = harness({ coverage });
  await h.run(intent("recon"), loaded, { saveState: store.save });
  const persisted = JSON.parse(readFileSync(path.join(root, "ledger.json"), "utf8")).resultsHistoryCoverage;
  const expected = { status: coverage.status,
    target: { fromInclusive: coverage.target.fromInclusive, toExclusive: coverage.target.toExclusive },
    gaps: coverage.gaps.map(({ fromInclusive, toExclusive }) => ({ fromInclusive, toExclusive })) };
  assert.deepEqual(persisted, expected);
  assert.deepEqual(store.load().resultsHistoryCoverage, expected);
  assert.equal(store.load().ownershipSnapshot.observedAt, new Date(now).toISOString());
  assert.deepEqual(coverage.completeIntervals[0].receiptIds, ["synthetic-complete-receipt"]);
  assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
});

test("previous-day ownership gaps remain unavailable for place and recon despite fresh execution snapshots", async (t) => {
  const now = Date.parse("2026-10-07T19:13:00Z");
  t.mock.timers.enable({ apis: ["Date"], now });
  const coverage = intradayCoverage();
  coverage.gaps[0] = { fromInclusive: new Date(now - 86400000 - 60000).toISOString(), toExclusive: new Date(now - 86400000).toISOString() };
  for (const action of ["place", "recon"]) {
    const state = ledger();
    const h = harness({ coverage, positions: ["MSFT", "NVDA", "META"].map((symbol, index) => ({ ...contract(symbol, index + 2), position: 1 })) });
    if (action === "place") await assert.rejects(h.run(intent(), state), /desk concurrent/);
    else {
      const result = await h.run(intent("recon"), state);
      assert.equal(result.ownershipHistory.status, "unavailable"); assert.match(result.ownershipHistory.reason, /outside today's New York/);
      assert.equal(result.ownershipComplete, false); assert.deepEqual(result.deskPositions, []);
    }
    assert.equal(state.ownershipComplete, false); assert.deepEqual(state.deskPositions, []);
    assert.equal(state.resultsHistoryCoverage, null);
    assert.deepEqual(h.broker.placed, []); assert.equal(h.broker.live.size, 0);
  }
});

test("uppercase intents stamp lowercase desk segments on new orders", async () => {
  const h = harness();
  const result = await h.run(intent("place", { desk: "J", orderRef: "J|261006|S1-AVGO" }));
  assert.equal(result.desk, "j");
  assert.equal(h.broker.placed.length, 2);
  assert.ok(h.broker.placed.every((row) => row.order.orderRef === "j|261006|S1-AVGO"));
});

test("recon attributes J|261006|S1-AVGO orders and positions to j", async () => {
  for (const clientId of [700, 705]) {
    const bought = { ...fill({ clientId, orderRef: "J|261006|S1-AVGO" }), contract: contract("AVGO") };
    const h = harness({ history: [bought], executions: [bought], positions: [{ ...contract("AVGO"), position: 2 }], orders: [order({ ...contract("AVGO"), clientId, orderRef: "J|261006|S1-AVGO" })] });
    const result = await h.run(intent("recon", { desk: "J" }));
    assert.equal(result.deskPositions[0].desk, "j");
    assert.equal(result.deskPositions[0].quantity, 2);
    assert.equal(result.positions[0].desks[0].desk, "j");
    assert.equal(result.openOrders[0].desk, "j");
    assert.equal(result.executions[0].desk, "j");
  }
});

test("recon keeps untagged client 706 fills foreign and only suggests j2", async () => {
  const bought = fill({ clientId: 706, orderRef: undefined });
  const h = harness({ history: [bought], executions: [bought], positions: [{ ...contract(), position: 2 }] });
  const result = await h.run(intent("recon", { desk: "j2" }));
  assert.equal(result.status, "ok");
  assert.equal(result.desk, "j2");
  assert.deepEqual(result.deskPositions, []);
  assert.equal(result.executions[0].desk, null);
  assert.equal(result.executions[0].foreign, true);
  assert.equal(result.executions[0].suggestedDesk, "j2");
});

test("OPS-313 incident replay stays foreign across recon/restart; assigning its cover flattens joe", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-12T20:00:00Z") });
  const nvda = contract("NVDA", 11);
  const short = { contract: nvda, execution: fill({ execId: "test-short.01.01", orderRef: "joe|261012|test-short-nvda", side: "SLD", shares: 4, price: 100, time: "2026-10-12T19:00:00Z" }).execution };
  const cover = { contract: nvda, execution: fill({ execId: "test-outside.01.01", clientId: 28, orderId: 101, permId: 102, orderRef: "", side: "BOT", shares: 4, price: 98, time: "2026-10-12T19:50:12Z" }).execution };
  const h = harness({ history: [short, cover], executions: [short, cover], commissions: [short, cover].map((row) => ({ execId: row.execution.execId, commission: 0.1, currency: "USD" })) });
  h.config.ownership.j.push(28);
  const saved = openLedger(tempDir("ops313-recon-"));
  const alerts = [];
  const context = { saveState: saved.save, audit: saved.audit, alertForeign: (event) => alerts.push(event) };
  const result = await h.run(intent("recon", { desk: "joe" }), saved.load(), context);
  const foreign = result.executions.find((row) => row.execution.execId === cover.execution.execId);
  assert.equal(foreign.desk, null); assert.equal(foreign.foreign, true); assert.equal(foreign.needsAttribution, true); assert.equal(foreign.suggestedDesk, "j");
  assert.deepEqual(result.deskPositions.map((row) => [row.desk, row.quantity]), [["joe", -4]]);
  assert.equal(result.foreignPositions[0].quantity, 4);
  await h.run(intent("recon", { desk: "joe" }), openLedger(saved.root).load(), context);
  assert.equal(alerts.length, 1);
  const change = { execId: cover.execution.execId, desk: "joe", actor: "ops-test", reason: "Outside cover belongs to the short desk" };
  assert.deepEqual(saved.reattribute(change).after.deskPositions, []);
  const applied = saved.reattribute({ ...change, dryRun: false });
  assert.deepEqual(applied.after.deskPositions, []); assert.equal(applied.after.pnlPerDesk.joe.realized, 7.8);
  const after = await h.run(intent("recon", { desk: "joe" }), saved.load(), context);
  assert.deepEqual(after.deskPositions, []); assert.equal(after.pnlPerDesk.joe.realized, 7.8);
  assert.equal(after.executions.find((row) => row.execution.execId === cover.execution.execId).desk, "joe");
  assert.equal(alerts.length, 1); assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
});

test("admin-assigned executor fills with a missing tag remain usable by the owned flatten path", async () => {
  const untagged = fill({ orderRef: "" });
  const h = harness({ history: [untagged], executions: [untagged], positions: [{ ...contract(), position: 2 }] });
  const saved = openLedger(tempDir("ops313-owned-attribution-"));
  const context = { saveState: saved.save, audit: saved.audit, alertForeign: () => {} };
  const before = await h.run(intent("recon", { desk: "joe" }), saved.load(), context);
  assert.deepEqual(before.deskPositions, []);
  assert.equal(before.foreignPositions[0].quantity, 2);
  saved.reattribute({ execId: untagged.execution.execId, desk: "joe", actor: "ops-test", reason: "Recorded desk fill omitted its tag", dryRun: false });
  const after = await h.run(intent("flatten", { desk: "joe", orderRef: ref("joe", "flatten-admin") }), saved.load(), context);
  assert.equal(after.status, "ok");
  assert.equal(after.flattened[0].quantity, 2);
  assert.equal(h.broker.placed.length, 1);
  assert.equal(h.broker.placed[0].order.action, "SELL");
  assert.equal(h.broker.placed[0].order.orderRef, ref("joe", "flatten-admin"));
  assert.deepEqual(h.broker.cancelled, []);
});

test("place blocks only the incident contract until admin assigns or acknowledges its foreign cover", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-12T20:00:00Z") });
  for (const disposition of ["desk", "external"]) await t.test(disposition, async () => {
  const nvda = contract("NVDA", 11);
  const short = { contract: nvda, execution: fill({ execId: "place-short.01.01", orderRef: "joe|261012|nvda-short", side: "SLD", shares: 4, time: "2026-10-12T19:00:00Z" }).execution };
  const cover = { contract: nvda, execution: fill({ execId: "place-cover.01.01", clientId: 28, orderId: 9204, permId: 102, orderRef: "", side: "BOT", shares: 4, time: "2026-10-12T19:50:12Z" }).execution };
  const h = harness({ history: [short, cover], executions: [short, cover], resolve: (request) => request.symbol === "NVDA" ? nvda : contract(request.symbol) });
  h.config.ownership.j.push(28);
  const saved = openLedger(tempDir("ops313-place-gate-"));
  const context = { saveState: saved.save, audit: saved.audit, alertForeign: () => {} };
  const nvdaIntent = () => intent("place", { desk: "joe", intentId: "joe-place-nvda", orderRef: ref("joe", "nvda-place"), order: { symbol: "NVDA", side: "BUY", quantity: 2, limitPrice: 100, stopPrice: 99, currency: "USD" } });
  await assert.rejects(h.run(nvdaIntent(), saved.load(), context), (error) => error.publicCode === "placement_refused" && /unassigned foreign activity for NVDA/.test(error.publicReason));
  assert.deepEqual(h.broker.placed, []);
  assert.equal((await h.run(intent(), saved.load(), context)).status, "ok");
  assert.ok(h.broker.placed.every((row) => row.contract.symbol === "AAPL"));
  const applied = saved.reattribute({ execId: cover.execution.execId, ...(disposition === "external" ? { disposition } : { desk: "joe" }), actor: "ops-test", reason: "Test incident cover", dryRun: false }, { config: attributionConfig(h.config), peer: "100.64.0.14" });
  if (disposition === "external") for (const field of ["realized", "grossRealized"]) assert.equal(applied.after.pnlPerDesk.joe[field], applied.before.pnlPerDesk.joe[field]);
  assert.equal((await h.run(nvdaIntent(), saved.load(), context)).status, "ok");
  assert.equal(h.broker.placed.filter((row) => row.contract.symbol === "NVDA").length, 2);
  assert.deepEqual(h.broker.cancelled, []);
  });
});

test("pre-cutover legacy openings closed by executor flattens allow place on the same conId", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-12T20:00:00Z") });
  const history = ["NVDA", "AMD", "AVGO"].flatMap((symbol, index) => {
    const c = contract(symbol, 11 + index);
    return [
      { contract: c, execution: fill({ execId: `legacy-${symbol}.01`, clientId: 28, orderRef: "", shares: 2, time: "2026-10-11T15:00:00Z" }).execution },
      { contract: c, execution: fill({ execId: `flatten-${symbol}.01`, orderRef: `j|261011|flatten-${symbol}`, side: "SLD", shares: 2, time: "2026-10-11T16:00:00Z" }).execution },
    ];
  });
  const h = harness({ history, executions: history, resolve: (request) => contract(request.symbol, request.symbol === "NVDA" ? 11 : 1) }), state = ledger();
  assert.equal((await h.run(intent("place", { order: { ...intent().order, symbol: "NVDA" } }), state)).status, "ok");
  assert.deepEqual(state.deskPositions, []);
  assert.equal(state.foreignPositions.length, 3);
  assert.equal(h.broker.placed.length, 2);
  assert.ok(h.broker.placed.every((row) => row.contract.conId === 11 && row.contract.symbol === "NVDA"));
});

test("place rechecks foreign activity for its contract in the placing session before any order", async () => {
  const h = harness({ onSnapshot: (session) => {
    if (session.api.clientId === 705) session.state.executions.push(fill({ clientId: 28, orderRef: "", execId: "placing-foreign.01" }));
  } });
  const state = ledger();
  await assert.rejects(h.run(intent(), state, { alertForeign: () => {} }), /unassigned foreign activity for AAPL/);
  assert.deepEqual(h.broker.placed, []);
  assert.equal(state.placements[0].status, "rejected");
  assert.equal(h.broker.live.size, 0);
});

test("flatten and modify-stop keep exact execution receipts after the full alert receipt expires", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-29T20:00:00Z") });
  for (const action of ["flatten", "modify-stop"]) await t.test(action, async () => {
    const receipt = { at: "2026-10-13T20:00:00Z", silent: false };
    const foreign = { contract: contract("AMD", 2), execution: fill({ execId: "receipt-foreign.01", clientId: 28, orderRef: "", time: "2026-10-13T19:00:00Z" }).execution };
    const own = fill();
    const options = { history: [own, foreign], executions: [own, foreign], positions: [{ ...contract(), position: 2 }, { ...foreign.contract, position: 2 }] };
    const h = action === "modify-stop" ? modifyFixture(options) : harness(options);
    const state = h.state || ledger();
    state.executions = [own, { ...foreign, foreignAlertReceipt: receipt }];
    state.foreignAlerts = [];
    const alerts = [], audit = [];
    const result = await h.run(h.value || intent("flatten"), state, { alertForeign: (row) => alerts.push(row), audit: (row) => audit.push(row) });
    assert.equal(result.status, "ok");
    assert.deepEqual(state.executions.find((row) => row.execution.execId === foreign.execution.execId).foreignAlertReceipt, receipt);
    assert.deepEqual(alerts, []); assert.deepEqual(audit, []);
    assert.equal(h.broker.placed.length, 1);
    assert.equal(h.broker.placed[0].contract.symbol, "AAPL");
  });
});

test("historical retired-client desk fills remain available to owned flatten after the cutover", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-13T20:00:00Z") });
  const historical = fill({ clientId: 703, orderRef: "j|261011|historical-fill", time: "2026-10-11T19:00:00Z" });
  const h = harness({ history: [historical], positions: [{ ...contract(), position: 2 }] });
  const result = await h.run(intent("flatten"), ledger(), { alertForeign: () => {} });
  assert.equal(result.status, "ok");
  assert.equal(result.flattened[0].quantity, 2);
  assert.equal(h.broker.placed[0].clientId, 705);
});

test("runtime client IDs and cutover stay consistent across recon, ownership, PnL and flatten", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-10-13T20:00:00Z") });
  for (const mode of ["configured clients", "configured cutover"]) for (const action of ["recon", "flatten"]) await t.test(`${mode}: ${action}`, async () => {
    const own = fill({ clientId: mode === "configured clients" ? 901 : 703 });
    const h = harness({ history: [own], executions: [own], commissions: [{ execId: own.execution.execId, commission: 0.1, currency: "USD" }], positions: [{ ...contract(), position: 2 }], mark: 101 });
    if (mode === "configured clients") h.config.clientIds = { executor: 900, recon: 901 };
    else h.config.foreignAlertSince = "2026-10-14T00:00:00Z";
    const alerts = [], state = ledger();
    const result = await h.run(intent(action), state, { alertForeign: (row) => alerts.push(row) });
    assert.equal(result.status, "ok");
    assert.equal(state.executions[0].attribution.desk, "j");
    assert.equal(state.executions[0].attribution.foreign, false);
    assert.equal(state.deskPositions[0].quantity, 2);
    if (action === "recon") {
      assert.equal(result.pnlPerDesk.j.unrealized, 2);
      assert.equal(result.executions[0].desk, "j");
    } else {
      assert.equal(result.flattened[0].quantity, 2);
      assert.equal(h.broker.placed[0].clientId, h.config.clientIds.executor);
    }
    assert.deepEqual(alerts, []);
  });
});

test("recon alerts on a resting foreign order without waiting for any execution", async () => {
  const h = harness({ orders: [order({ account: ACCOUNT, clientId: 28, orderId: 9204, permId: 102, orderRef: "" })] });
  const saved = openLedger(tempDir("ops313-order-alert-"));
  const alerts = [], context = { saveState: saved.save, audit: saved.audit, alertForeign: (row) => alerts.push(row) };
  await h.run(intent("recon"), saved.load(), context);
  await h.run(intent("recon"), openLedger(saved.root).load(), context);
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0].event, "foreign_open_order");
  assert.equal(alerts[0].key, "order:permId:102");
  assert.deepEqual(h.broker.placed, []);
});

test("cancel matches only the desk segment case-insensitively", async () => {
  for (const brokerDesk of ["J", "j"]) for (const requestDesk of ["J", "j"]) {
    const h = harness({ orders: [order({ orderRef: `${brokerDesk}|261006|S1-AVGO` })] });
    const result = await h.run(intent("cancel", { desk: requestDesk, orderRef: `${requestDesk}|261006|S1-AVGO` }));
    assert.equal(result.status, "ok");
    assert.deepEqual(h.broker.cancelled, [30]);
    assert.deepEqual(h.broker.placed, []);
  }
  for (const orderRef of ["JOE|261006|S1-AVGO", "UNKNOWN|261006|S1-AVGO", "J|261006|s1-avgo", "J|261005|S1-AVGO"]) {
    const h = harness({ orders: [order({ orderRef })] });
    await assert.rejects(h.run(intent("cancel", { orderRef: "j|261006|S1-AVGO" })), /cancel target/);
    if (orderRef.startsWith("JOE|") || orderRef.startsWith("UNKNOWN|")) await assert.rejects(h.run(intent("cancel", { orderId: 30 })), /cancel target/);
    assert.deepEqual(h.broker.cancelled, []);
  }
});

test("flatten owns uppercase tags and leaves another desk's orders and shares alone", async () => {
  for (const clientId of [700, 705]) {
    const bought = fill({ clientId, orderRef: ref("J", "S1-AVGO") });
    const other = fill({ execId: "joe.1", orderId: 21, orderRef: ref("JOE", "S1-AVGO"), shares: 3 });
    const h = harness({ history: [bought, other], positions: [{ ...contract(), position: 5 }], orders: [order({ clientId, orderRef: bought.execution.orderRef, action: "SELL", orderType: "STP" }), order({ orderId: 31, orderRef: other.execution.orderRef, action: "SELL", orderType: "STP", quantity: 3 })] });
    const result = await h.run(intent("flatten", { desk: "J", orderRef: ref("J", "close-AVGO") }));
    assert.equal(result.status, "ok");
    assert.deepEqual(h.broker.cancelled, [30]);
    assert.equal(h.broker.placed.length, 1);
    assert.equal(h.broker.placed[0].order.totalQuantity, 2);
    assert.equal(h.broker.placed[0].order.orderRef, ref("j", "close-AVGO"));
    assert.deepEqual(h.broker.orders.map((row) => row.orderId), [31]);
  }
});

test("case variants of cached and fresh ownership references do not conflict", async () => {
  const bought = fill({ orderRef: ref("j", "S1-AVGO") });
  const state = ledger(); state.executions = [{ ...bought, execution: { ...bought.execution, orderRef: ref("J", "S1-AVGO") } }];
  const h = harness({ history: [bought], executions: [bought], positions: [{ ...contract(), position: 2 }] });
  assert.equal((await h.run(intent("flatten"), state)).status, "ok");
  assert.equal(h.broker.placed[0].order.totalQuantity, 2);
});

test("flatten attributes earlier-day executor fills from identifier-free history through the executor's own execId", async () => {
  // OPS-266 2026-10-07: pusher history rows carry no orderId/orderRef; yesterday's
  // executor KO buy and sell made every flatten fail with "attribution is missing".
  const previousDay = Date.now() - 86400000;
  const yesterday = `${newYorkDay(previousDay).replaceAll("-", "")} 15:00:00`;
  const strip = (row) => ({ ...row, execution: { ...row.execution, orderRef: "", orderId: 0 } });
  const koBuy = fill({ execId: "ko.buy.01", time: yesterday, orderRef: ref("j", "ko-test", previousDay), orderId: 40, shares: 1 });
  koBuy.contract = contract("KO", 3);
  const koSell = fill({ execId: "ko.sell.01", time: yesterday, orderRef: ref("j", "ko-flat", previousDay), orderId: 41, side: "SLD", shares: 1 });
  koSell.contract = contract("KO", 3);
  const bought = fill();
  const state = ledger(); state.executions = [koBuy, koSell];
  const h = harness({ history: [strip(koBuy), strip(koSell), bought], executions: [bought], positions: [{ ...contract(), position: 2 }] });
  const result = await h.run(intent("flatten"), state);
  assert.equal(result.status, "ok");
  assert.equal(h.broker.placed.length, 1);
  assert.equal(h.broker.placed[0].order.totalQuantity, 2);
  // The saved state keeps the attribution, so the next flatten still passes.
  assert.ok(state.executions.some((row) => row.execution.execId === "ko.buy.01" && row.execution.orderRef === ref("j", "ko-test", previousDay) && row.execution.orderId === 40));
  h.broker.positions = [{ ...contract(), position: 2 }];
  assert.equal((await h.run(intent("flatten", { intentId: "j-executor-test-2" }), state)).status, "ok");

  // Without the executor's own record the same history still fails closed.
  const bare = harness({ history: [strip(koBuy), strip(koSell), bought], executions: [bought], positions: [{ ...contract(), position: 2 }] });
  await assert.rejects(bare.run(intent("flatten"), ledger()), /ownership attribution is missing/);
  assert.deepEqual(bare.broker.placed, []);
});

// OPS-1142: IB reuses order numbers. Yesterday's ADBE bracket and today's ADBE
// flatten both got 10837, and every flatten of every desk was refused.
const reusedDay = { now: Date.parse("2026-12-23T20:40:00Z"), first: "2026-12-22T17:36:00.000Z", second: "20261223 15:31:57 US/Eastern" };
const reusedRefs = { first: "j2|261222|ADBE-S-1230-ORB5", second: "j2|261223|FLAT-ADBE" };
const adbe = (overrides) => ({ contract: contract("ADBE", 2), execution: fill({ orderId: 10837, ...overrides }).execution });
const adbePlacement = (overrides = {}) => ({ intentId: "j2-adbe-short", orderRef: reusedRefs.first, desk: "j2", clientId: 705, symbol: "ADBE", side: "SELL", quantity: 5, day: "2026-12-22", reservedAt: "2026-12-22T17:35:50.000Z", status: "filled", orderIds: [10837, 10838], ...overrides });
const pusherRow = ({ contract: c, execution: { orderId: _orderId, orderRef: _orderRef, permId: _permId, ...execution } }) => ({ contract: c, execution });

test("OPS-1142 an order number reused on another New York day blocks no flatten", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: reusedDay.now });
  const opening = adbe({ execId: "adbe-short.01", permId: 44436722, orderRef: reusedRefs.first, side: "SLD", shares: 5, time: reusedDay.first });
  const closing = adbe({ execId: "adbe-flat.01", permId: 576452243, orderRef: reusedRefs.second, side: "BOT", shares: 3, time: reusedDay.second });
  const live = () => harness({ history: [pusherRow(opening), fill()], executions: [fill(), closing], positions: [{ ...contract(), position: 2 }, { ...contract("ADBE", 2), position: -2 }] });
  for (const permId of [true, false]) for (const target of ["AAPL", "ADBE"]) {
    const rows = [opening, closing].map((row) => permId ? row : { ...row, execution: { ...row.execution, permId: undefined } });
    const state = ledger(); state.placements = [adbePlacement()]; state.executions = structuredClone(rows);
    const h = live();
    if (!permId) h.broker.executions[1] = rows[1];
    assert.equal((await h.run(intent("recon"), state)).status, "ok");
    const request = target === "AAPL" ? { symbol: "AAPL" } : { desk: "j2", intentId: "j2-flat-adbe", symbol: "ADBE" };
    const result = await h.run(intent("flatten", request), state);
    assert.equal(result.status, "ok");
    assert.deepEqual(h.broker.placed.map(({ contract: c, order: o }) => [c.symbol, o.action, o.totalQuantity]), [target === "AAPL" ? ["AAPL", "SELL", 2] : ["ADBE", "BUY", 2]]);
    // Each fill keeps its own reference in the saved ledger.
    assert.deepEqual(state.executions.filter((row) => row.contract.symbol === "ADBE").map((row) => row.execution.orderRef), [reusedRefs.first, reusedRefs.second]);
  }
});

test("OPS-1142 contradicting references of one order still refuse flatten", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: reusedDay.now });
  const closing = (overrides) => adbe({ execId: "adbe-flat.01", orderRef: reusedRefs.second, side: "BOT", shares: 3, time: reusedDay.second, ...overrides });
  const other = "joe|261223|OTHER-ADBE";
  for (const [name, { stored = [], placements = [], fresh = closing() }] of Object.entries({
    "two fills on one day": { stored: [closing({ execId: "adbe-other.01", orderRef: other, time: "2026-12-23T14:35:00Z" })] },
    "two fills on one day, only one with a permId": { stored: [closing({ execId: "adbe-other.01", orderRef: other, permId: 1, time: "20261223 09:35:00" })] },
    "one permId under two order numbers": { stored: [closing({ execId: "adbe-other.01", orderRef: other, permId: 7, time: reusedDay.first })], fresh: closing({ orderId: 10838, permId: 7 }) },
    "an unnamed fill on a day with two permIds": { stored: [closing({ execId: "adbe-other.01", permId: 1 })], fresh: closing({ orderRef: "", permId: 2 }) },
    "an unnamed fill whose permId and execId name two owners": { stored: [closing({ orderId: 1 }), closing({ execId: "adbe-other.01", orderId: 2, orderRef: other, permId: 7 })], fresh: closing({ orderRef: "", permId: 7 }) },
    "an unnamed fill whose permId contradicts the placement of its day": { stored: [closing({ execId: "adbe-other.01", orderId: 2, permId: 7 })], placements: [adbePlacement({ orderRef: other, day: "2026-12-23", reservedAt: "2026-12-23T14:30:00Z" })], fresh: closing({ orderRef: "", permId: 7 }) },
    "a placement on the day of the fill": { placements: [adbePlacement({ orderRef: other, day: "2026-12-23", reservedAt: "2026-12-23T14:30:00Z" })] },
    "a placement dated only by its reservation": { placements: [adbePlacement({ orderRef: other, day: undefined, reservedAt: "2026-12-23T14:30:00Z" })] },
    "a placement without any date": { placements: [adbePlacement({ day: undefined, reservedAt: undefined })] },
    "a stored fill whose time cannot be read": { stored: [closing({ execId: "adbe-other.01", orderRef: other, time: "yesterday" })] },
    "one permId on two days": { stored: [closing({ execId: "adbe-other.01", orderRef: other, permId: 7, time: reusedDay.first })], fresh: closing({ permId: 7 }) },
    "the same execution": { stored: [closing({ orderId: 1, orderRef: other })] },
    "the same execution without an order number": { stored: [closing({ orderId: undefined, orderRef: other })] },
    "an unnamed fill and a stored fill, both without an order number": { stored: [closing({ execId: "adbe-other.01", orderId: undefined, orderRef: other })], fresh: closing({ orderId: undefined, orderRef: "" }) },
    "an unnamed fill and a placement, both with order number 0": { placements: [adbePlacement({ orderIds: [0], day: "2026-12-23", reservedAt: "2026-12-23T14:30:00Z" })], fresh: closing({ orderId: 0, orderRef: "" }) },
    "an unknown desk": { fresh: closing({ orderRef: "UNKNOWN|261223|FLAT-ADBE" }) },
    "no reference at all": { fresh: closing({ orderRef: "" }) },
  })) await t.test(name, async () => {
    const h = harness({ history: [fill()], executions: [fill(), fresh], positions: [{ ...contract(), position: 2 }, { ...contract("ADBE", 2), position: 3 }] });
    const options = { desk: "j", clientId: 705, ownershipClientIds: [702], ownership: h.config.ownership, stateExecutions: stored, statePlacements: placements, ownershipLedgerFile: h.config.ownershipLedger, intent: intent("flatten", { symbol: "AAPL" }), connect: h.connect, readHistory: h.readHistory };
    await assert.rejects(flattenOwned(options), /ownership attribution is (unknown or conflicting|missing)/);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
  });
});

test("OPS-1142 today's reuse of a number keeps yesterday's owner away from an unnamed fill", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: reusedDay.now });
  const named = adbe({ execId: "adbe-named.01", orderRef: reusedRefs.second, permId: 2, side: "BOT", shares: 3, time: reusedDay.second });
  const unnamed = adbe({ execId: "adbe-unnamed.01", orderRef: "", permId: 3, side: "BOT", shares: 1, time: reusedDay.second });
  const h = harness({ history: [fill()], executions: [fill(), named, unnamed], positions: [{ ...contract(), position: 2 }, { ...contract("ADBE", 2), position: 4 }] });
  const state = ledger(); state.placements = [adbePlacement({ desk: "joe", intentId: "joe-adbe", orderRef: "joe|261222|ADBE" })];
  await assert.rejects(h.run(intent("flatten", { symbol: "AAPL" }), state), /unknown or conflicting/);
  assert.deepEqual(h.broker.placed, []);
});

test("OPS-1142 unnamed fills of one permId cannot get two owners", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: reusedDay.now });
  const today = { day: "2026-12-23", reservedAt: "2026-12-23T14:30:00Z" };
  const placements = [adbePlacement({ ...today, orderIds: [10] }), adbePlacement({ ...today, orderIds: [20], desk: "joe", intentId: "joe-adbe", orderRef: "joe|261223|ADBE" })];
  const rows = (permIds) => permIds.map((permId, index) => adbe({ execId: `adbe-${index}.01`, orderId: [10, 20][index], orderRef: "", permId, side: "BOT", shares: 1, time: reusedDay.second }));
  const run = (permIds) => {
    const h = harness({ history: [fill()], executions: [fill(), ...rows(permIds)], positions: [{ ...contract(), position: 2 }, { ...contract("ADBE", 2), position: 2 }] });
    const state = ledger(); state.placements = structuredClone(placements);
    return h.run(intent("flatten", { symbol: "AAPL" }), state);
  };
  for (const permIds of [[7, 8], [undefined, undefined], [0, 0]]) assert.equal((await run(permIds)).status, "ok");
  await assert.rejects(run([7, 7]), /unknown or conflicting/);
});

test("OPS-1142 named fills without an order number do not conflict by number", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: reusedDay.now });
  const row = (execId, orderRef) => adbe({ execId, orderId: undefined, orderRef, side: "BOT", shares: 1, time: reusedDay.second });
  const h = harness({ history: [fill()], executions: [fill(), row("adbe-joe.01", "joe|261223|ADBE"), row("adbe-j2.01", reusedRefs.second)], positions: [{ ...contract(), position: 2 }, { ...contract("ADBE", 2), position: 2 }] });
  assert.equal((await h.run(intent("flatten", { symbol: "AAPL" }))).status, "ok");
});

test("OPS-1142 different permIds prove two named orders of one number on one day", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: reusedDay.now });
  const rows = [adbe({ execId: "adbe-joe.01", orderRef: "joe|261223|ADBE", permId: 1, side: "BOT", shares: 1, time: "20261223 09:35:00" }), adbe({ execId: "adbe-j2.01", orderRef: reusedRefs.second, permId: 2, side: "BOT", shares: 3, time: reusedDay.second })];
  const h = harness({ executions: rows, positions: [{ ...contract("ADBE", 2), position: 4 }] });
  assert.equal((await h.run(intent("flatten", { desk: "j2", intentId: "j2-flat-adbe", symbol: "ADBE" }))).status, "ok");
  assert.deepEqual(h.broker.placed.map((row) => [row.order.action, row.order.totalQuantity]), [["SELL", 3]]);
});

test("OPS-1142 an order filled after its placement day keeps its owner", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: reusedDay.now });
  const run = async (fresh, { stored = [], placements = [adbePlacement()] } = {}) => {
    const h = harness({ executions: [fresh], positions: [{ ...contract("ADBE", 2), position: -5 }] });
    const state = ledger(); state.placements = placements; state.executions = stored;
    await h.run(intent("flatten", { desk: "j2", intentId: "j2-flat-adbe", symbol: "ADBE" }), state);
    return h.broker.placed.map((row) => row.order.totalQuantity);
  };
  const late = (overrides) => adbe({ execId: "adbe-late.01", side: "SLD", shares: 5, time: "20261223 09:30:01 US/Eastern", ...overrides });
  assert.deepEqual(await run(late({ orderRef: reusedRefs.first })), [5]);
  assert.deepEqual(await run(late({ orderRef: "" })), [5]);
  // The permId names the owner on any day and under any number.
  const partial = adbe({ execId: "adbe-partial.01", orderId: 1, orderRef: reusedRefs.first, permId: 44436722, side: "SLD", shares: 1, time: reusedDay.first });
  assert.deepEqual(await run(late({ orderRef: "", permId: 44436722 }), { placements: [], stored: [partial] }), [5]);
  // Today's placement of the number wins over yesterday's for a fill of today.
  const today = adbePlacement({ intentId: "j2-adbe-again", orderRef: "j2|261223|ADBE-AGAIN", day: "2026-12-23", reservedAt: "2026-12-23T14:30:00Z" });
  const yesterdayOfJoe = adbePlacement({ desk: "joe", intentId: "joe-adbe", orderRef: "joe|261222|ADBE" });
  assert.deepEqual(await run(late({ orderRef: "" }), { placements: [yesterdayOfJoe, today] }), [5]);
  // Two earlier owners, a later owner or another permId prove nothing.
  const undatedFill = late({ execId: "adbe-undated.01", orderRef: yesterdayOfJoe.orderRef, time: "unknown" });
  await assert.rejects(run(late({ orderRef: "" }), { stored: [undatedFill] }), /unknown or conflicting/);
  const earlierOfJoe = adbePlacement({ desk: "joe", intentId: "joe-adbe", orderRef: "joe|261221|ADBE", day: "2026-12-21", reservedAt: "2026-12-21T15:00:00Z" });
  await assert.rejects(run(late({ orderRef: "" }), { placements: [earlierOfJoe, adbePlacement()] }), /unknown or conflicting/);
  const before = late({ execId: "adbe-before.01", orderRef: reusedRefs.first, permId: 44436722, time: reusedDay.first });
  await assert.rejects(run(late({ orderRef: "", permId: 576452243 }), { placements: [], stored: [before] }), /unknown or conflicting/);
  const h = harness({ history: [late({ orderRef: "", time: reusedDay.first })] });
  const state = ledger(); state.placements = [today];
  await assert.rejects(h.run(intent("flatten"), state), /attribution is missing/);
});

test("OPS-1142 an uncertain cancel counts only fills proven to be of its own order", async () => {
  const cancelled = ref("j", "cancelled-today"), earlier = Date.now() - 86400000;
  const older = (overrides) => fill({ execId: "older.1", orderId: 30, shares: 1, time: new Date(earlier).toISOString(), ...overrides });
  const joe = ref("joe", "older", earlier);
  const own = (overrides) => fill({ execId: "own.1", orderId: 30, orderRef: cancelled, permId: 8, shares: 1, ...overrides });
  for (const [name, permId, executions, expected, orders = []] of [
    ["no fill", 8, [], "absent"],
    ["own partial fill", 8, [own()], "partial"],
    ["own complete fill", 8, [own({ shares: 2 })], "filled"],
    ["own fill known by permId alone", 8, [own({ orderRef: "", shares: 2 })], "filled"],
    ["another permId", 8, [older({ orderRef: joe, permId: 7, shares: 2 })], "absent"],
    ["another permId without a reference", 8, [older({ orderRef: "", permId: 7 }), own()], "partial"],
    ["an unnamed fill of yesterday and a genuine partial fill", 8, [older({ orderRef: "" }), own()], null],
    ["own complete fill under another order number", 8, [own({ orderId: 31, shares: 2 })], "filled"],
    ["another order number without a permId", 8, [own({ orderId: 31, permId: undefined, shares: 2 })], "absent"],
    ["another reference without a permId", 8, [older({ orderRef: joe, shares: 2 })], "absent"],
    ["an old record with an older fill of another reference", undefined, [older({ orderRef: joe, permId: 7, shares: 2 })], "absent"],
    ["an old record with an older fill of another reference and its own partial fill", undefined, [older({ orderRef: joe, permId: 7, shares: 2 }), own()], "partial"],
    ["an old record with its own fill", undefined, [own({ orderRef: ref("J", "cancelled-today"), shares: 2 })], "filled"],
    ["an old record with an unnamed fill", undefined, [older({ orderRef: "", shares: 2 })], null],
    ["an old record with an unproven live order", undefined, [], "partial", [order({ orderRef: "", permId: 9 })]],
    ["an old record with a live order of another reference", undefined, [], "absent", [order({ orderRef: joe, permId: 9 })]],
    ["a live order with another permId", 8, [], "absent", [order({ orderRef: joe, permId: 9 })]],
  ]) {
    const state = ledger(); state.executions = executions;
    state.intents.set("uncertain-cancel", { status: "uncertain", action: "cancel", claimedAt: new Date().toISOString(), result: { status: "uncertain" }, brokerPlan: { clientId: 705, closing: [], cancellationTargets: [{ clientId: 705, orderId: 30, orderRef: cancelled, quantity: 2, ...(permId ? { permId } : {}) }] } });
    await harness({ orders }).run(intent("recon"), state);
    const record = state.intents.get("uncertain-cancel");
    assert.equal(record.resolution?.status ?? null, expected, name);
    assert.equal(record.status, expected === null || expected === "partial" ? "uncertain" : "done", name);
  }
});

test("OPS-1142 cancel and flatten plans keep the permId of the live order", async () => {
  for (const action of ["cancel", "flatten"]) for (const permId of [77, undefined]) {
    const h = harness({ orders: [order({ permId })] });
    const state = ledger(); const value = intent(action, action === "cancel" ? { orderId: 30 } : {});
    state.intents.set(value.intentId, { status: "claimed", action });
    await h.run(value, state);
    assert.deepEqual(state.intents.get(value.intentId).brokerPlan.cancellationTargets, [{ orderId: 30, clientId: 705, orderRef: ref(), quantity: 2, ...(permId ? { permId } : {}) }]);
  }
});

test("OPS-1142 the New York day separates order numbers near midnight in both time formats", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: reusedDay.now });
  // 04:59:59Z is still the 22nd in New York, 05:00:01Z is the 23rd. IB's
  // hyphen format is UTC, so its text shows the 23rd for a fill of the 22nd.
  const beforeMidnight = ["2026-12-23T04:59:59.000Z", "20261222 23:59:59 US/Eastern", "20261223-04:59:59"];
  const afterMidnight = ["2026-12-23T05:00:01.000Z", "20261223 00:00:01 US/Eastern", "20261223-05:00:01"];
  const row = (execId, orderRef, time) => adbe({ execId, orderRef, time, side: "BOT", shares: 1 });
  const run = (first, second) => {
    const h = harness({ history: [fill()], executions: [fill(), row("adbe-second.01", reusedRefs.second, second)], positions: [{ ...contract(), position: 2 }, { ...contract("ADBE", 2), position: 1 }] });
    const state = ledger(); state.executions = [row("adbe-first.01", reusedRefs.first, first)];
    return h.run(intent("flatten", { symbol: "AAPL" }), state);
  };
  for (const second of afterMidnight) {
    for (const first of beforeMidnight) assert.equal((await run(first, second)).status, "ok", `${first} ${second}`);
    for (const first of afterMidnight) await assert.rejects(run(first, second), /unknown or conflicting/, `${first} ${second}`);
  }
});

test("flatten refuses unknown shared-client desk tags before any side effect", async () => {
  const unknown = fill({ orderRef: "UNKNOWN|261006|S1-AVGO" });
  const h = harness({ history: [unknown], positions: [{ ...contract(), position: 2 }], orders: [order({ orderRef: unknown.execution.orderRef })] });
  await assert.rejects(h.run(intent("flatten")), /ownership attribution/);
  assert.deepEqual(h.broker.cancelled, []);
  assert.deepEqual(h.broker.placed, []);
});

test("recon resolves lowercase uncertain references against uppercase broker evidence", async () => {
  for (const evidence of ["fill", "order"]) {
    const state = ledger(); const id = "j-case-uncertain";
    state.intents.set(id, { status: "uncertain", action: "place", claimedAt: new Date().toISOString(), orderRef: "j|261006|S1-AVGO", result: { status: "uncertain" } });
    state.placements.push({ intentId: id, orderRef: "j|261006|S1-AVGO", desk: "j", symbol: "AAPL", status: "uncertain", side: "BUY", quantity: 2, day: newYorkDay(), reservedAt: new Date().toISOString() });
    const bought = fill({ orderRef: "J|261006|S1-AVGO" });
    const h = harness(evidence === "fill" ? { executions: [bought], positions: [{ ...contract(), position: 2 }] } : { orders: [order({ orderRef: "J|261006|S1-AVGO" })] });
    await h.run(intent("recon"), state);
    assert.equal(state.intents.get(id).resolution.status, evidence === "fill" ? "filled" : "partial");
  }
});

test("place reconciles overlapping pusher and live fills without losing live ownership metadata", async () => {
  const time = new Date().toISOString();
  const history = {
    contract: { conId: 15124833, symbol: "NFLX", secType: "STK", currency: "USD", multiplier: 1 },
    execution: { execId: "nflx.01", time, clientId: 700, side: "SELL", shares: 14, price: 68.14 },
  };
  const live = {
    contract: { ...history.contract, exchange: "SMART" },
    execution: { ...history.execution, time: `${time.slice(0, 10).replaceAll("-", "")}-${time.slice(11, 19)}`, side: "SLD", shares: "14", acctNumber: ACCOUNT, orderId: 20, permId: 100, orderRef: ref() },
  };
  const h = harness({ history: [history], executions: [live], positions: [{ ...live.contract, position: -14 }] });
  const state = ledger();
  const result = await h.run(intent(), state);
  assert.equal(result.status, "ok");
  assert.equal(h.broker.placed.length, 2);
  assert.equal(state.executions.length, 1);
  assert.equal(state.executions[0].execution.orderRef, live.execution.orderRef);
  assert.equal(state.executions[0].execution.acctNumber, ACCOUNT);
  assert.equal(state.deskPositions.find((row) => row.symbol === "NFLX").quantity, -14);
  assert.equal(h.broker.live.size, 0);
});

test("missing, incomplete, invalid-gapped and stale history refuse legacy flatten/cancel before any mutation", async () => {
  for (const options of [ { missingHistory: true }, { coverage: { status: "partial", gaps: [] } }, { coverage: { status: "complete", gaps: [{}] } }, { coverage: { status: "complete", gaps: [], target: { fromInclusive: "2026-01-01T00:00:00Z", toExclusive: "2026-01-02T00:00:00Z" } } } ]) {
    for (const action of ["flatten", "cancel"]) {
      const h = harness({ ...options, orders: [order({ clientId: 700 })] });
      await assert.rejects(h.run(intent(action, action === "cancel" ? { orderId: 30 } : {})), /ownership|coverage/);
      assert.equal(h.broker.cancelled.length, 0); assert.equal(h.broker.placed.length, 0);
    }
  }
});

test("trailing-today history gap is covered by account-scoped executions and closes the corrected legacy quantity", async () => {
  const opening = fill({ execId: "legacy-buy.1", clientId: 700, shares: 5 });
  const corrected = fill({ ...opening.execution, execId: "legacy-buy.2", shares: 4 });
  const sold = fill({ execId: "legacy-sell.1", clientId: 700, side: "SLD", shares: 1 });
  const h = harness({ coverage: intradayCoverage(), history: [opening], executions: [corrected, sold], positions: [{ ...contract(), position: 3 }], orders: [order({ clientId: 700, action: "SELL", orderType: "STP" })] });
  const result = await h.run(intent("flatten"));
  assert.equal(result.status, "ok");
  assert.deepEqual(h.broker.cancelled, [30]);
  assert.equal(h.broker.placed[0].order.totalQuantity, 3);
  assert.equal(h.broker.placed[0].order.action, "SELL");
  assert.ok(h.broker.executionRequests.every((row) => row.filter.acctCode === ACCOUNT));
  assert.deepEqual(h.broker.connections, [700, 700, 700, 705]);
  assert.equal(h.broker.live.size, 0);
});

test("twenty-minute-old history uses fresh execution coverage for the trailing span", async (t) => {
  const now = Date.parse("2026-10-06T18:54:00Z");
  t.mock.timers.enable({ apis: ["Date"], now });
  for (const gapped of [false, true]) for (const clientId of [700, 705]) for (const action of ["flatten", "cancel"]) {
    const coverage = intradayCoverage();
    coverage.target.toExclusive = new Date(now - 20 * 60000).toISOString();
    coverage.gaps[0].toExclusive = coverage.target.toExclusive;
    if (!gapped) { coverage.status = "complete"; coverage.gaps = []; }
    const opening = fill({ clientId, time: "20261006 14:00:00" });
    const sold = fill({ clientId, execId: "trailing-sale.1", side: "SLD", shares: 1, time: "20261006 14:50:00", orderId: 21 });
    const h = harness({ coverage, history: [opening], executions: [sold], positions: [{ ...contract(), position: 1 }], orders: [order({ clientId })] });
    const result = await h.run(intent(action, action === "cancel" ? { orderId: 30 } : {}));
    assert.equal(result.status, "ok");
    assert.deepEqual(h.broker.cancelled, [30]);
    if (action === "flatten") {
      assert.equal(h.broker.placed.length, 1);
      assert.equal(h.broker.placed[0].order.totalQuantity, 1);
      assert.equal(h.broker.placed[0].order.action, "SELL");
    } else assert.deepEqual(h.broker.placed, []);
    assert.equal(h.broker.live.size, 0);
  }
});

test("lagging history still refuses invalid targets and missing or stale execution receipts before mutation", async (t) => {
  const now = Date.parse("2026-10-06T18:54:00Z");
  t.mock.timers.enable({ apis: ["Date"], now });
  for (const fault of ["yesterday", "future", "invalid", "missing-receipt", "stale-receipt"]) {
    const coverage = { status: "complete", gaps: [], target: { fromInclusive: new Date(now - 40 * 86400000).toISOString(), toExclusive: new Date(now - 20 * 60000).toISOString() } };
    if (fault === "yesterday") coverage.target.toExclusive = new Date(now - 86400000).toISOString();
    if (fault === "future") coverage.target.toExclusive = new Date(now + 1).toISOString();
    if (fault === "invalid") coverage.target.toExclusive = "invalid";
    for (const clientId of [700, 705]) for (const action of ["flatten", "cancel"]) {
      // Own unfilled cancellation deliberately needs no ownership history.
      if (clientId === 705 && action === "cancel") continue;
      const h = harness({ coverage, history: [fill({ clientId })], positions: [{ ...contract(), position: 2 }], orders: [order({ clientId })], onSnapshot: (session) => {
        if (fault === "missing-receipt") session.state.executionSnapshot = null;
        if (fault === "stale-receipt") session.state.executionSnapshot = { ...session.state.executionSnapshot, requestedAt: new Date(now - 120001).toISOString(), completedAt: new Date(now - 120001).toISOString() };
      } });
      await assert.rejects(h.run(intent(action, action === "cancel" ? { orderId: 30 } : {})), /ownership history target|snapshot.*missing or stale/);
      assert.deepEqual(h.broker.cancelled, []);
      assert.deepEqual(h.broker.placed, []);
      assert.equal(h.broker.live.size, 0);
    }
  }
});

test("a gap crossing New York midnight refuses legacy flatten/cancel with no broker mutation", async () => {
  const coverage = intradayCoverage();
  coverage.gaps[0].fromInclusive = new Date(Date.parse(coverage.gaps[0].fromInclusive) - 1).toISOString();
  for (const action of ["flatten", "cancel"]) {
    const h = harness({ coverage, history: [fill({ clientId: 700 })], positions: [{ ...contract(), position: 2 }], orders: [order({ clientId: 700 })] });
    await assert.rejects(h.run(intent(action, action === "cancel" ? { orderId: 30 } : {})), /outside today's New York/);
    assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
  }
});

test("missing, stale, wrong-account, uncovered and errored execution snapshots cannot bridge today's gap", async () => {
  for (const options of [
    { onSnapshot: (session) => { session.state.executionSnapshot = null; } },
    { onSnapshot: (session) => { session.state.executionSnapshot = { ...session.state.executionSnapshot, requestedAt: new Date(Date.now() - 180000).toISOString(), completedAt: new Date(Date.now() - 180000).toISOString() }; } },
    { onSnapshot: (session) => { session.state.executionSnapshot.account = "not-paper"; } },
    { onSnapshot: (session) => { session.state.executionSnapshot.requestedAt = new Date(Date.now() - 60000).toISOString(); } },
    { executionError: true },
    { wrongExecutionRequest: true },
  ]) {
    const h = harness({ ...options, coverage: intradayCoverage(), history: [fill({ clientId: 702 })], positions: [{ ...contract(), position: 2 }], orders: [order({ clientId: 702 })] });
    await assert.rejects(h.run(intent("flatten")), /snapshot|reconciliation/);
    assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
    assert.equal(h.broker.live.size, 0);
  }
});

test("cached BUY 3 and a missed prior-day stop cannot flatten another owner's account position", async () => {
  const previousDay = Date.now() - 86400000;
  const date = newYorkDay(previousDay).replaceAll("-", "");
  const orderRef = ref("j", "test", previousDay);
  const opening = fill({ execId: "executor-opening.1", shares: 3, orderRef, time: `${date} 15:00:00` });
  const stop = fill({ execId: "executor-stop.1", shares: 3, side: "SLD", orderId: 21, orderRef, time: `${date} 16:00:00` });
  for (const missingHistory of [false, true]) {
    const state = ledger(); state.executions = [opening];
    const h = harness({ missingHistory, history: [opening, stop], positions: [{ ...contract(), position: 3 }] });
    if (missingHistory) await assert.rejects(h.run(intent("flatten"), state), /ownership.*unavailable/);
    else {
      const result = await h.run(intent("flatten"), state);
      assert.equal(result.status, "ok"); assert.equal(result.ownershipComplete, true);
      assert.deepEqual(result.flattened, []); assert.deepEqual(state.deskPositions, []);
    }
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
  }
});

test("cached execution quantities never independently establish executor ownership", async () => {
  const state = ledger(); state.executions = [fill({ shares: 3 })];
  const h = harness({ positions: [{ ...contract(), position: 3 }] });
  assert.deepEqual((await h.run(intent("flatten"), state)).flattened, []);
  assert.deepEqual(h.broker.placed, []);
});

test("today's executor fill comes only from fresh reqExecutions and bridges today's history gap", async () => {
  const h = harness({ coverage: intradayCoverage(), executions: [fill({ shares: 3 })], positions: [{ ...contract(), position: 3 }] });
  const result = await h.run(intent("flatten"));
  assert.equal(result.ownershipComplete, true);
  assert.equal(h.broker.placed[0].order.totalQuantity, 3); assert.equal(h.broker.placed[0].order.action, "SELL");
  assert.ok(h.broker.executionRequests.every((row) => row.filter.acctCode === ACCOUNT));
});

test("cached orderRef and placement linkage attribute evidence without supplying cached quantities", async () => {
  for (const linkage of ["execution", "placement"]) {
    const state = ledger();
    if (linkage === "execution") state.executions = [fill({ shares: 100 })];
    else state.placements = [{ desk: "j", symbol: "AAPL", reservedAt: new Date().toISOString(), orderRef: ref(), orderIds: [20, 21] }];
    const h = harness({ executions: [fill({ orderRef: "", shares: 2 })], positions: [{ ...contract(), position: 2 }] });
    await h.run(intent("flatten"), state);
    assert.equal(h.broker.placed[0].order.totalQuantity, 2);
  }
  const unknown = harness({ executions: [fill({ orderRef: "" })], positions: [{ ...contract(), position: 2 }] });
  await assert.rejects(unknown.run(intent("flatten")), /ownership attribution/);
  assert.deepEqual(unknown.broker.placed, []);
});

test("executor history gaps, stale history and bad execution snapshots refuse before protective cancellation", async () => {
  const coverage = intradayCoverage();
  coverage.gaps[0].fromInclusive = new Date(Date.parse(coverage.gaps[0].fromInclusive) - 1).toISOString();
  for (const options of [
    { missingHistory: true },
    { coverage: { status: "partial", gaps: [] } },
    { coverage },
    { coverage: { status: "complete", gaps: [], target: { fromInclusive: "2026-01-01T00:00:00Z", toExclusive: "2026-01-02T00:00:00Z" } } },
    { onSnapshot: (session) => { session.state.executionSnapshot = null; } },
    { coverage: intradayCoverage(), onSnapshot: (session) => { session.state.executionSnapshot.requestedAt = new Date(Date.now() - 60000).toISOString(); } },
    { executionError: true },
    { wrongExecutionRequest: true },
  ]) {
    const state = ledger(); state.executions = [fill()];
    const h = harness({ ...options, history: [fill()], positions: [{ ...contract(), position: 2 }], orders: [order({ action: "SELL", orderType: "STP" })] });
    await assert.rejects(h.run(intent("flatten"), state), /ownership|snapshot|reconciliation/);
    assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
    assert.equal(h.broker.live.size, 0);
  }
});

test("a complete target starting after the desk's first-order day refuses flatten", async () => {
  for (const origin of ["placement", "retained-date", "cached-fill", "pruned-legacy-ledger"]) {
    const first = new Date(Date.now() - 3 * 86400000).toISOString();
    const state = ledger();
    if (origin === "placement") state.placements = [{ desk: "j", symbol: "AAPL", reservedAt: first, orderRef: ref() }];
    if (origin === "retained-date") state.firstOrders = new Map([["j", new Map([["AAPL", newYorkDay(Date.parse(first))]])]]);
    if (origin === "cached-fill") state.executions = [fill({ time: first })];
    if (origin === "pruned-legacy-ledger") {
      state.initializedAt = first;
      state.placements = [{ desk: "j", symbol: "AAPL", reservedAt: new Date().toISOString(), orderRef: ref() }];
    }
    const h = harness({ coverage: { status: "complete", gaps: [], target: { fromInclusive: new Date(Date.now() - 86400000).toISOString(), toExclusive: new Date().toISOString() } }, executions: [fill()], positions: [{ ...contract(), position: 2 }], orders: [order({ action: "SELL", orderType: "STP" })] });
    await assert.rejects(h.run(intent("flatten"), state), /every day since first order.*j\//);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
  }
});

test("unknown legacy shares refuse a mixed flatten before cancelling an executor protective order", async () => {
  const state = ledger(); state.executions = [fill({ shares: 1 }), fill({ execId: "legacy-opening.1", clientId: 702, shares: 1 })];
  const h = harness({ missingHistory: true, positions: [{ ...contract(), position: 2 }], orders: [order({ action: "SELL", orderType: "STP" })] });
  await assert.rejects(h.run(intent("flatten"), state), /ownership/);
  assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
});

test("own working unfilled cancel ignores partial/missing history and does not request executions", async () => {
  for (const options of [{ missingHistory: true }, { coverage: { status: "partial", gaps: [{}] } }]) {
    const h = harness({ ...options, executionError: true, orders: [order()], positions: [{ ...contract(), position: 100 }] });
    const result = await executeIntent(intent("cancel", { orderId: 30 }), ledger(), {}, { ...h.runtime, readHistory: () => assert.fail("own cancellation must not read pusher history") });
    assert.equal(result.status, "ok"); assert.deepEqual(h.broker.cancelled, [30]);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.executionRequests, []);
  }
});

test("own cancellation rechecks zero-filled status after contract lookup", async () => {
  const h = harness({ missingHistory: true, orders: [order()], onContractDetails: (api) => {
    if (api.clientId === 705) api.emit(events.orderStatus, 30, "Submitted", 1, 1, 100);
  } });
  await assert.rejects(h.run(intent("cancel", { orderId: 30 })), /unfilled/);
  assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
});

test("legacy unfilled cancel accepts a trailing-today gap only with fresh execution coverage", async () => {
  const h = harness({ coverage: intradayCoverage(), orders: [order({ clientId: 700 })] });
  const result = await h.run(intent("cancel", { orderId: 30 }));
  assert.equal(result.status, "ok"); assert.deepEqual(h.broker.cancelled, [30]);
  assert.deepEqual(h.broker.placed, []);
});

test("KEEP stays excluded from unified legacy and executor ownership evidence", async () => {
  for (const symbol of ["TSLA", "SXR8"]) for (const own of [false, true]) {
    const kept = fill({ clientId: own ? 705 : 700 }); kept.contract = contract(symbol, 3);
    const state = ledger(); if (own) state.executions = [kept];
    const h = harness({ coverage: intradayCoverage(), history: [kept], executions: [kept], positions: [{ ...kept.contract, position: 2 }], orders: [order({ symbol, conId: 3, clientId: own ? 705 : 700 })] });
    assert.deepEqual((await h.run(intent("flatten"), state)).flattened, []);
    await assert.rejects(h.run(intent("cancel", { orderId: 30 }), state), /KEEP/);
    assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
  }
});

test("KEEP and contract mismatches fail at the real place/cancel/flatten boundary", async () => {
  for (const symbol of ["TSLA", "SXR8", "", "MSFT"]) {
    const h = harness({ resolve: () => contract(symbol, 1) });
    await assert.rejects(h.run(intent()), /KEEP|unknown|mismatch/);
    assert.equal(h.broker.placed.length, 0);
  }
  for (const symbol of ["TSLA", "SXR8", ""]) {
    const h = harness({ orders: [order({ symbol })] });
    await assert.rejects(h.run(intent("cancel", { orderId: 30 })), /KEEP|unknown/);
    assert.equal(h.broker.cancelled.length, 0);
  }
  const kept = fill(); kept.contract = contract("TSLA", 3);
  const h = harness({ history: [kept], positions: [{ ...kept.contract, position: 2 }], orders: [order({ symbol: "TSLA", conId: 3 })] });
  const result = await h.run(intent("flatten"));
  assert.deepEqual(result.flattened, []); assert.deepEqual(result.cancelled, []);
});

test("broker errors, absent acknowledgement and partial bracket persist uncertain", async () => {
  for (const options of [{ errorOnPlace: true }, { noAck: true }, { missingStopAck: true }, { partial: true }, { badQuantity: true }]) {
    const h = harness(options); const state = ledger();
    await assert.rejects(h.run(intent(), state), { code: "uncertain" });
    assert.equal(state.placements[0].status, "uncertain"); assert.ok(h.broker.placed.length > 0);
  }
});

test("HALT and expiry races refuse before the first leg and mark a sent first leg uncertain", async () => {
  for (const race of ["halt", "expiry"]) {
    let active = false; let epoch = Date.now();
    const h = harness({ onFx: () => { active = true; epoch += 600000; } });
    await assert.rejects(h.run(intent(), ledger(), { getHalt: () => ({ active: race === "halt" && active }), now: () => epoch }), /HALT|expired/);
    assert.equal(h.broker.placed.length, 0);
    active = false; epoch = Date.now();
    const second = harness({ afterPlace: () => { active = true; epoch += 600000; } });
    const state = ledger(), value = intent();
    state.intents.set(value.intentId, { action: "place", status: "claimed" });
    await assert.rejects(second.run(value, state, { getHalt: () => ({ active: race === "halt" && active }), now: () => epoch }), { code: "uncertain" });
    assert.equal(second.broker.placed.length, 1); assert.equal(state.placements[0].status, "uncertain");
    assert.equal(state.intents.get(value.intentId).brokerPlan?.placedBracket, undefined, "the stop was never sent");
  }
});

test("flatten uses corrected ownership, cancels then reconnects recon, and broker errors become uncertain", async () => {
  const first = fill({ execId: "buy.1", clientId: 700, shares: 10 }); const corrected = fill({ execId: "buy.2", clientId: 700, shares: 2 });
  const h = harness({ history: [first, corrected], positions: [{ ...contract(), position: 2 }], orders: [order({ action: "SELL", orderType: "STP" })] });
  const result = await h.run(intent("flatten"));
  assert.equal(result.status, "ok"); assert.deepEqual(h.broker.cancelled, [30]); assert.equal(h.broker.placed[0].order.totalQuantity, 2);
  assert.deepEqual(result.flattened, [{ orderId: 100, symbol: "AAPL", quantity: 2, clientId: 705 }]);
  assert.deepEqual(h.broker.connections, [700, 705, 700, 705]); assert.equal(h.broker.live.size, 0);
  const bad = harness({ history: [corrected], positions: [{ ...contract(), position: 2 }], errorOnPlace: true });
  await assert.rejects(bad.run(intent("flatten")), { code: "uncertain" });
});

test("flatten and cancel persistence failures after broker effects are uncertain", async (t) => {
  for (const action of ["flatten", "cancel"]) for (const failure of ["attribution", "book"]) await t.test(`${action}: ${failure}`, async () => {
    const own = fill();
    const foreign = { contract: contract("AMD", 2), execution: fill({ execId: "post-send-foreign.01", clientId: 28, orderRef: "" }).execution };
    const executions = failure === "attribution" ? [own, foreign] : [own];
    const h = harness({ history: executions, executions, positions: [{ ...contract(), position: 2 }], orders: action === "cancel" ? [order()] : [] });
    const state = ledger(), value = intent(action, action === "cancel" ? { orderId: 30 } : {});
    state.executions = executions;
    state.intents.set(value.intentId, { action, status: "claimed", claimedAt: new Date().toISOString() });
    let before = 0, after = 0;
    const audit = [];
    await assert.rejects(h.run(value, state, { audit: (row) => audit.push(row), alertForeign: () => {}, saveState: () => {
      if (!h.broker.live.size && (h.broker.placed.length || h.broker.cancelled.length)) { after++; throw new Error(`post-send ${failure} save failed`); }
      before++;
    } }), (error) => error.code === "uncertain" && /post-send/.test(error.message));
    assert.ok(before > 0); assert.equal(after, 1);
    assert.equal(h.broker.placed.length, action === "flatten" ? 1 : 0);
    assert.equal(h.broker.cancelled.length, action === "cancel" ? 1 : 0);
    assert.deepEqual(audit, []); assert.equal(h.broker.live.size, 0);
  });
});

test("opposite-sign ownership reconciliation never cancels a protective order", async () => {
  const h = harness({ history: [fill({ clientId: 700 })], positions: [{ ...contract(), position: -1 }], orders: [order()] });
  await assert.rejects(h.run(intent("flatten")), /does not reconcile|exceeds broker/);
  assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
});

test("closing size is capped at the matching live conId and cannot reverse the account position", async () => {
  for (const side of ["BOT", "SLD"]) {
    const h = harness({ history: [fill({ shares: 5, side })], positions: [{ ...contract(), position: side === "BOT" ? 3 : -3 }, { ...contract("MSFT", 2), position: 100 }] });
    await h.run(intent("flatten"));
    assert.equal(h.broker.placed.length, 1); assert.equal(h.broker.placed[0].contract.conId, 1);
    assert.equal(h.broker.placed[0].order.totalQuantity, 3);
    assert.equal(h.broker.placed[0].order.action, side === "BOT" ? "SELL" : "BUY");
  }
});

test("cancel is desk-owned, working, unfilled and allowed during HALT", async () => {
  const h = harness({ orders: [order()] });
  const result = await h.run(intent("cancel", { orderRef: ref() }), ledger(), { getHalt: () => ({ active: true }) });
  assert.equal(result.status, "ok"); assert.deepEqual(h.broker.cancelled, [30]); assert.deepEqual(h.broker.placed, []);
  assert.deepEqual(result.flattened, []);
  for (const options of [{ orders: [order({ orderRef: ref("joe") })] }, { orders: [order({ status: "Filled" })] }, { orders: [order({ filled: 1 })], executions: [fill({ orderId: 30 })], positions: [{ ...contract(), position: 2 }] }]) {
    const denied = harness(options);
    await assert.rejects(denied.run(intent("cancel", { orderId: 30 })), /working|unfilled/);
    assert.deepEqual(denied.broker.cancelled, []);
  }
  const error = harness({ orders: [order()], errorOnCancel: true });
  await assert.rejects(error.run(intent("cancel", { orderId: 30 })), { code: "uncertain" });
});

test("cancel acknowledges working PreSubmitted, Submitted and PendingSubmit via status or IB 202", async (t) => {
  for (const status of ["PreSubmitted", "Submitted", "PendingSubmit"]) for (const ack of ["Cancelled", "ApiCancelled", "202"]) await t.test(`${status}: ${ack}`, async () => {
    const h = harness({ orders: [order({ status })], missingHistory: true, ...(ack === "202" ? { cancel202: true, noCancelAck: true } : { cancelStatus: ack }) });
    const result = await h.run(intent("cancel", { orderRef: ref() }));
    assert.equal(result.status, "ok"); assert.deepEqual(h.broker.cancelled, [30]);
    assert.deepEqual(h.broker.executionRequests, []);
    assert.equal(h.broker.live.size, 0);
  });
});

test("cancel without explicit acknowledgement proves absence using completed open orders and executions", async () => {
  const h = harness({ orders: [order()], noCancelAck: true, missingHistory: true });
  assert.equal((await h.run(intent("cancel", { orderId: 30 }))).status, "ok");
  assert.deepEqual(h.broker.cancelled, [30]);
  assert.equal(h.broker.executionRequests.length, 1);
  assert.equal(h.broker.executionRequests[0].filter.acctCode, ACCOUNT);
});

test("cancel by orderRef confirms a child auto-cancelled with its parent despite IB 161 or 10147", async (t) => {
  for (const code of [161, 10147]) for (const ack of ["absence", "status", "202"]) await t.test(`${code}: ${ack}`, async () => {
    const h = harness({ orders: [order(), order({ orderId: 31, parentId: 30, action: "SELL", orderType: "STP" })], autoCancelChildren: true, autoCancelChildAck: ack === "status", cancel202: ack === "202" });
    // Only the second request fails: IB already removed the child with its parent.
    if (code === 10147) h.broker.afterCancel = () => { h.broker.cancelErrorCode = 10147; };
    assert.equal((await h.run(intent("cancel", { orderRef: ref() }))).status, "ok");
    assert.deepEqual(h.broker.cancelled, [30, 31]); assert.deepEqual(h.broker.orders, []);
    assert.equal(h.broker.executionRequests.length, ack === "absence" ? 1 : 0);
    assert.equal(h.broker.live.size, 0);
  });
});

test("cancel keeps unconfirmed and unrelated IB 161 or 10147 uncertain", async (t) => {
  for (const code of [161, 10147]) for (const [name, options] of [
    ["still working", { noCancelAck: true, keepCancelledOrder: true }],
    ["unrelated request ID", { cancelErrorOrderId: 99 }],
    ["fill", { cancelFilled: 1 }],
    ["incomplete snapshot", { noCancelAck: true, noCancelExecutionsEnd: true }],
  ]) await t.test(`${code}: ${name}`, async (t) => {
    t.mock.timers.enable({ apis: ["Date"], now: Date.now() });
    const h = harness({ orders: [order()], cancelErrorCode: code, wait: async (ms) => { t.mock.timers.tick(ms); }, ...options });
    await assert.rejects(h.run(intent("cancel", { orderId: 30 })), { code: "uncertain" });
    assert.deepEqual(h.broker.cancelled, [30]); assert.equal(h.broker.live.size, 0);
  });
});

test("a cancellation confirmation arriving during the fallback replay resolves the outcome", async (t) => {
  for (const ack of ["202", "Cancelled"]) await t.test(ack, async () => {
    const h = harness({ orders: [order()], noCancelAck: true, noCancelExecutionsEnd: true, onExecutionRequest: (api) => {
      if (ack === "202") api.emit(events.error, new Error("Order Canceled"), 202, 30);
      else api.emit(events.orderStatus, 30, "Cancelled", 0, 0, 0, 0, 0, 0, 705);
    } });
    assert.equal((await h.run(intent("cancel", { orderId: 30 }))).status, "ok");
    assert.deepEqual(h.broker.cancelled, [30]); assert.equal(h.broker.live.size, 0);
  });
});

test("cancel cannot use another order's 202 or absence with a fill, working order or incomplete replay", async (t) => {
  for (const [name, options] of [
    ["still working", { keepCancelledOrder: true }],
    ["wrong 202", { cancel202: true, cancel202OrderId: 99, keepCancelledOrder: true }],
    ["execution proves fill", { afterCancel: (broker) => { broker.executions.push(fill({ orderId: 30 })); } }],
    ["202 with filled status", { cancel202: true, cancelFilled: 1, noCancelAck: false }],
    ["open orders incomplete", { noCancelOrdersEnd: true }],
    ["executions incomplete", { noCancelExecutionsEnd: true }],
    ["execution error", { executionError: true }],
  ]) await t.test(name, async (t) => {
    t.mock.timers.enable({ apis: ["Date"], now: Date.now() });
    const h = harness({ orders: [order()], noCancelAck: true, wait: async (ms) => { t.mock.timers.tick(ms); }, ...options });
    if (options.afterCancel) h.broker.afterCancel = () => options.afterCancel(h.broker);
    await assert.rejects(h.run(intent("cancel", { orderId: 30 })), { code: "uncertain" });
    assert.deepEqual(h.broker.cancelled, [30]); assert.equal(h.broker.live.size, 0);
  });
});

test("expiry is rechecked before cancellation", async () => {
  const h = harness({ orders: [order()] });
  await assert.rejects(h.run(intent("cancel", { orderId: 30 }), ledger(), { now: () => Date.now() + 600000 }), /expired/);
  assert.deepEqual(h.broker.cancelled, []);
});

test("recon resolves uncertain thesis to absent, partial or filled by tag and placing client", async () => {
  for (const resolution of ["absent", "partial", "filled"]) {
    const state = ledger(); const id = "old-uncertain";
    state.intents.set(id, { status: "uncertain", action: "place", claimedAt: new Date().toISOString(), orderRef: ref(), result: { status: "uncertain", intentId: id } });
    state.placements.push({ intentId: id, orderRef: ref(), desk: "j", symbol: "AAPL", status: "uncertain", side: "BUY", quantity: 2, day: newYorkDay(), reservedAt: new Date().toISOString() });
    const executions = resolution === "absent" ? [] : [fill({ shares: resolution === "filled" ? 2 : 1 })];
    const h = harness({ executions, positions: executions.length ? [{ ...contract(), position: executions[0].execution.shares }] : [] });
    const result = await h.run(intent("recon"), state);
    assert.equal(result.status, "ok"); assert.equal(state.intents.get(id).resolution.status, resolution);
    assert.equal(state.intents.get(id).status, resolution === "partial" ? "uncertain" : "done");
  }
});

test("executeIntent enforces per-desk daily and concurrent brakes", async () => {
  const h = harness(); const state = ledger();
  state.placements = [1, 2].map(() => ({ desk: "j", day: newYorkDay(), riskEur: 1, status: "submitted", reservedAt: new Date().toISOString() }));
  await assert.rejects(h.run(intent(), state), /daily new-order/);
  assert.equal(h.broker.placed.length, 0);
  const crowded = ["MSFT", "NVDA", "META"].map((symbol, index) => ({ contract: contract(symbol, index + 2), execution: { ...fill().execution, execId: `crowd${index}.1`, shares: 1 } }));
  const other = harness({ history: crowded, positions: crowded.map((row) => ({ ...row.contract, position: 1 })) });
  await assert.rejects(other.run(intent()), /desk concurrent/);
  assert.equal(other.broker.placed.length, 0);
});

// Explicitly exercise the exported flatten entry point with the same fake IB
// transport; no stub replaces executeIntent, flattenOwned or order submission.
test("flattenOwned independently refuses unknown ownership when history is missing", async () => {
  const h = harness({ missingHistory: true });
  await assert.rejects(flattenOwned({ desk: "j", clientId: 705, reconClientId: 700, ownershipClientIds: [702], stateExecutions: [], ownershipLedgerFile: h.config.ownershipLedger, intent: intent("flatten"), connect: h.connect, readHistory: h.readHistory }), /ownership/);
  assert.deepEqual(h.broker.connections, [700]);
  assert.equal(h.broker.live.size, 0);
});


test("cancel resolves the contract and refuses missing unfilled evidence", async () => {
  for (const options of [{ resolve: () => contract("AAPL", 99) }, { resolve: () => contract("TSLA", 1) }, { noOrderEvidence: true }]) {
    const h = harness({ orders: [order()], ...options });
    await assert.rejects(h.run(intent("cancel", { orderId: 30 })), /mismatch|KEEP|evidence/);
    assert.deepEqual(h.broker.cancelled, []);
  }
});

test("aggregate ownership cannot flatten another desk's shares", async () => {
  const other = fill({ execId: "other.1", clientId: 705, orderRef: ref("joe"), shares: 2 });
  const h = harness({ history: [fill({ clientId: 700 }), other], positions: [{ ...contract(), position: 3 }], orders: [order()] });
  await assert.rejects(h.run(intent("flatten")), /aggregate desk ownership/);
  assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
});

test("symbol flatten closes KO despite unrelated mismatches and leaves unrelated orders and positions alone", async () => {
  for (const unrelatedDesk of ["j", "joe"]) {
    const ko = { ...fill({ execId: "ko.1", shares: 1, orderRef: ref("joe") }), contract: contract("KO", 2) };
    const unrelated = fill({ orderRef: ref(unrelatedDesk), shares: 7 });
    const h = harness({ history: [ko, unrelated], positions: [{ ...ko.contract, position: 1 }], orders: [order({ ...ko.contract, orderRef: ref("joe"), action: "SELL", orderType: "STP" }), order({ orderId: 31, orderRef: ref("joe") })] });
    const result = await h.run(intent("flatten", { desk: "joe", symbol: "KO" }));
    assert.equal(result.status, "ok");
    assert.deepEqual(h.broker.cancelled, [30]);
    assert.equal(h.broker.placed.length, 1);
    assert.equal(h.broker.placed[0].contract.symbol, "KO");
    assert.equal(h.broker.placed[0].order.totalQuantity, 1);
    assert.equal(h.broker.placed[0].order.action, "SELL");
    assert.deepEqual(h.broker.orders.map((row) => row.orderId), [31]);
    assert.equal(h.broker.live.size, 0);
  }
});

test("symbol flatten refuses missing or opposite-sign target broker positions before any mutation", async () => {
  const ko = { ...fill({ execId: "ko.1", shares: 1, orderRef: ref("joe") }), contract: contract("KO", 2) };
  for (const position of [undefined, 0, -1]) {
    const h = harness({ history: [ko], positions: position === undefined ? [] : [{ ...ko.contract, position }], orders: [order({ ...ko.contract, orderRef: ref("joe") })] });
    await assert.rejects(h.run(intent("flatten", { desk: "joe", symbol: "KO" })), /desk ownership does not reconcile with broker position for KO/);
    assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
  }
});

test("flatten-all retains strict reconciliation of unrelated mismatches", async () => {
  const ko = { ...fill({ execId: "ko.1", shares: 1, orderRef: ref("joe") }), contract: contract("KO", 2) };
  const h = harness({ history: [ko, fill()], positions: [{ ...ko.contract, position: 1 }], orders: [order({ ...ko.contract, orderRef: ref("joe") })] });
  await assert.rejects(h.run(intent("flatten", { desk: "joe" })), /desk ownership does not reconcile with broker position for AAPL/);
  assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
});

test("symbol flatten retains aggregate ownership checks across all desks on the target conId", async () => {
  const own = { ...fill({ execId: "ko-own.1", shares: 1, orderRef: ref("joe") }), contract: contract("KO", 2) };
  const other = { ...fill({ execId: "ko-other.1", clientId: 700, shares: 1 }), contract: own.contract };
  const h = harness({ history: [own, other], positions: [{ ...own.contract, position: 1 }], orders: [order({ ...own.contract, orderRef: ref("joe") })] });
  await assert.rejects(h.run(intent("flatten", { desk: "joe", symbol: "KO" })), /aggregate desk ownership exceeds broker position for KO/);
  assert.deepEqual(h.broker.cancelled, []); assert.deepEqual(h.broker.placed, []);
});

test("symbol legacy cancel scopes reconciliation and refuses a mismatched symbol selector", async () => {
  const ko = { ...fill({ execId: "ko.1", clientId: 700, shares: 1, orderRef: ref("joe") }), contract: contract("KO", 2) };
  const h = harness({ history: [ko, fill()], positions: [{ ...ko.contract, position: 1 }], orders: [order({ ...ko.contract, clientId: 700, orderRef: ref("joe") })] });
  await assert.rejects(h.run(intent("cancel", { desk: "joe", orderId: 30, symbol: "AAPL" })), /cancel target/);
  assert.deepEqual(h.broker.cancelled, []);
  assert.equal((await h.run(intent("cancel", { desk: "joe", orderId: 30, symbol: "KO" }))).status, "ok");
  assert.deepEqual(h.broker.cancelled, [30]); assert.deepEqual(h.broker.placed, []);
});

test("CLI carries optional flatten/cancel symbol into the validated intent", async () => {
  for (const action of ["flatten", "cancel"]) {
    let received;
    const code = await runClient([action, "--desk", "joe", "--intent-id", "joe-scope-test", "--symbol", "ko", ...(action === "cancel" ? ["--order-id", "30"] : [])], {
      fetch: async (_url, request) => { received = parseIntent(JSON.parse(request.body)); return { ok: true, text: async () => JSON.stringify({ status: "ok" }) }; },
      write: () => {},
    });
    assert.equal(code, 0); assert.equal(received.symbol, "KO");
  }
});

test("flatten partial/missing fills and expiry after cancellation stay uncertain", async () => {
  for (const options of [{ noAck: true }, { partial: true }, { badQuantity: true }]) {
    const h = harness({ history: [fill({ clientId: 700 })], positions: [{ ...contract(), position: 2 }], ...options });
    await assert.rejects(h.run(intent("flatten")), { code: "uncertain" });
  }
  let expired = false;
  const h = harness({ history: [fill({ clientId: 700 })], positions: [{ ...contract(), position: 2 }], orders: [order({ action: "SELL", orderType: "STP" })], afterCancel: () => { expired = true; } });
  await assert.rejects(h.run(intent("flatten"), ledger(), { now: () => Date.now() + (expired ? 600000 : 0) }), { code: "uncertain" });
  assert.deepEqual(h.broker.cancelled, [30]); assert.deepEqual(h.broker.placed, []);
});

test("recon includes tagged positions, order legs, FX time, executions and desk PnL", async () => {
  const bought = fill(); const sold = fill({ execId: "sold.1", side: "SLD", shares: 1, price: 102 });
  const h = harness({ history: [bought, sold], executions: [bought, sold], commissions: [ { execId: "fill.1", commission: 0.1, currency: "USD" }, { execId: "sold.1", commission: 0.1, currency: "USD" } ], positions: [{ ...contract(), position: 1 }, { ...contract("TSLA", 3), position: 1 }], orders: [order(), order({ orderId: 31, parentId: 30, orderType: "STP", action: "SELL" })] });
  const result = await h.run(intent("recon"));
  assert.ok(result.fxObservedAt); assert.equal(result.positions[1].keep, true);
  assert.deepEqual(result.deskPositions[0].orderRefs, [ref()]);
  assert.equal(result.openOrders[0].legs.length, 1); assert.equal(result.executions[0].desk, "j");
  assert.equal(result.pnlPerDesk.j.realized, 1.8); assert.equal(result.pnlPerDesk.j.unrealized, 1);
});

test("OPS-318 a confirmed flat retires the lots of desk PnL like those of desk positions", async () => {
  const tagged = (execId, desk, side, shares, price, hour) => fill({ execId, orderRef: ref(desk), side, shares, price, time: `${newYorkDay().replaceAll("-", "")} ${hour}:00:00` });
  // joe's sale closes j's last share: the account is flat, but no desk sold its own lot.
  const closed = [tagged("a.1", "j", "BOT", 2, 100, "10"), tagged("b.1", "j", "SLD", 1, 102, "11"), tagged("c.1", "joe", "SLD", 1, 103, "12")];
  const reopened = [...closed, tagged("d.1", "joe", "BOT", 3, 100, "13")];
  const recon = (rows, position) => harness({ history: rows, executions: rows, commissions: rows.map((row) => ({ execId: row.execution.execId, commission: 0.1, currency: "USD" })), positions: position ? [{ ...contract(), position }] : [] }).run(intent("recon"));
  const book = ({ grossRealized, unrealized, status }) => [grossRealized, unrealized, status];

  const flat = await recon(closed, 0);
  assert.deepEqual(flat.deskPositions, []);
  // The three dollars between j's lot and joe's sale are in no desk, so neither figure is complete.
  assert.deepEqual([book(flat.pnlPerDesk.j), book(flat.pnlPerDesk.joe)], [[2, 0, "unavailable"], [0, 0, "unavailable"]]);
  assert.match(flat.pnlPerDesk.j.reason, /closed outside its desk/);

  const held = await recon(reopened, 3);
  assert.deepEqual(held.deskPositions.map((row) => [row.desk, row.quantity]), [["joe", 3]]);
  assert.deepEqual([book(held.pnlPerDesk.j), book(held.pnlPerDesk.joe)], [[2, 0, "unavailable"], [0, 3, "unavailable"]]);

  // Without the broker's confirmation the full history stays for positions; the P&L is not known.
  const unconfirmed = await recon(reopened, 2);
  assert.deepEqual(unconfirmed.deskPositions.map((row) => [row.desk, row.quantity]), [["j", 1], ["joe", 2]]);
  assert.deepEqual([book(unconfirmed.pnlPerDesk.j), book(unconfirmed.pnlPerDesk.joe)], [[null, null, "unavailable"], [null, null, "unavailable"]]);
});

test("OPS-318 every confirmed flat starts a new FIFO book, not only the latest", () => {
  const compact = (day) => day.replaceAll("-", "");
  const today = compact(newYorkDay()), earlier = compact(newYorkDay(Date.now() - 3 * 86_400_000));
  const pnl = (trades, position = 0) => {
    const rows = trades.map(([desk, side, price, day = today], index) => fill({ execId: `flat${index}.1`, orderRef: ref(desk), side, shares: 1, price, time: `${day} ${10 + index}:00:00` }));
    const { j, joe } = pnlPerDesk(rows, rows.map((row) => ({ execId: row.execution.execId, commission: 0, currency: "USD" })), { [contract().conId]: { price: 115 } }, { j: [], joe: [] }, 705, true, {}, { account: ACCOUNT, positions: position ? [{ ...contract(), position }] : [] });
    return [j, joe].map(({ realized, unrealized, status }) => [realized, unrealized, status]);
  };
  const reopened = [["j", "BOT", 110], ["j", "SLD", 112]];
  // joe closes j's lot at 103; j's next trade earns 2, not 12. The 3 in between are in no desk.
  assert.deepEqual(pnl([["j", "BOT", 100], ["joe", "SLD", 103], ...reopened]), [[2, 0, "unavailable"], [0, 0, "unavailable"]]);
  // Two such flats in a row: neither j's lots nor joe's sales meet a later fill.
  assert.deepEqual(pnl([["j", "BOT", 100], ["joe", "SLD", 103], ["j", "BOT", 104], ["joe", "SLD", 109], ...reopened]), [[2, 0, "unavailable"], [0, 0, "unavailable"]]);
  assert.deepEqual(pnl([["j", "BOT", 100], ["joe", "SLD", 103], ["joe", "BOT", 104], ["joe", "SLD", 109]]), [[0, 0, "unavailable"], [5, 0, "unavailable"]]);
  // Realized covers today only, so a lot closed that way on an earlier day leaves no gap in it.
  assert.deepEqual(pnl([["j", "BOT", 100, earlier], ["joe", "SLD", 103, earlier], ...reopened]), [[2, 0, "complete"], [0, 0, "complete"]]);
  // The broker's position contradicts the flat of the fills: 2 or 12, nobody can tell. Also for a lot that is still open.
  const unknown = [[null, null, "unavailable"], [null, null, "unavailable"]];
  assert.deepEqual(pnl([["j", "BOT", 100, earlier], ["joe", "SLD", 103, earlier], ...reopened], 1), unknown);
  assert.deepEqual(pnl([["j", "BOT", 100], ["joe", "SLD", 103]], 1), unknown);
  // A position callback behind the last fill changes nothing for desks that close their own lots.
  assert.deepEqual(pnl([["j", "BOT", 100], ["j", "SLD", 102], ["joe", "SLD", 109], ["joe", "BOT", 108], ["j", "BOT", 110]]), [[2, 5, "complete"], [1, 0, "complete"]]);
  assert.deepEqual(pnl([["j", "BOT", 100], ["j", "SLD", 102]], 1), [[2, 0, "complete"], [0, 0, "complete"]]);
});

test("OPS-318 FIFO follows the instants of the fills, not the text of their times", (t) => {
  // 19:30 in New York, already the next day in UTC.
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse("2026-12-16T00:30:00Z") });
  const rowsOf = (trades) => trades.map(([execId, side, price, time]) => fill({ execId, side, shares: 1, price, time }));
  const pnl = (trades) => {
    const rows = rowsOf(trades);
    const { realized, unrealized, status, reason } = pnlPerDesk(rows, rows.map((row) => ({ execId: row.execution.execId, commission: 0, currency: "USD" })), { [contract().conId]: { price: 104 } }, { j: [] }, 705).j;
    return [realized, unrealized, status, reason];
  };
  // A retained broker fill, then a corrected pusher fill: the share at 100 is sold first.
  const retained = ["b.1", "BOT", 100, "20261215 10:00:00 US/Eastern"], sold = ["c.1", "SLD", 103, "20261215-17:00:00"];
  for (const time of ["2026-12-15T16:00:00Z", "20261215-16:00:00", "20261215 11:00:00", "2026-12-15T11:00:00-05:00"]) {
    assert.deepEqual(pnl([retained, ["a.2", "BOT", 101, time], sold]), [3, 3, "complete", null], time);
  }
  // Within one second the execution ID decides, whatever the format or the order of delivery.
  const second = [["a.1", "BOT", 100, "20261215 10:00:00"], ["b.1", "BOT", 101, "2026-12-15T15:00:00.900Z"], sold];
  for (const trades of [second, [...second].reverse()]) assert.deepEqual(pnl(trades), [3, 3, "complete", null]);
  // An evening fill belongs to its New York day, also when its text shows the next UTC day.
  const evening = [["a.1", "BOT", 100, "20261215-15:00:00"], ["b.1", "SLD", 103, "20261216-00:10:00.123"]];
  assert.deepEqual(pnl(evening), [3, 0, "complete", null]);
  // The recon answer lists it as today's, and a fill without a readable time too, marked as such.
  const listed = [...evening, ["c.1", "BOT", 100, "20261214 11:00:00 Nowhere/Zone"], ["d.1", "BOT", 100, "20261214 11:00:00 US/Eastern"], ["e.1", "BOT", 100, "2026-12-16T00:10:00Z"], ["f.1", "BOT", 100, "2026-12-15T00:10:00Z"]];
  const snapshot = publicSnapshot({ account: ACCOUNT, positions: [], openOrders: [], errors: [], executions: rowsOf(listed) });
  assert.deepEqual(snapshot.executions.map((row) => [row.execution.execId, row.timeUnreadable]), [["a.1", undefined], ["b.1", undefined], ["c.1", true], ["e.1", undefined]]);
  // Without a readable time nobody knows which lot a sale closed.
  assert.deepEqual(pnl([retained, ["a.1", "BOT", 101, "20261215 11:00:00 Nowhere/Zone"], sold]), [null, null, "unavailable", "execution times unavailable"]);
});

function executorHttp(t, h) {
  const stateDir = tempDir("ops266-real-http-");
  const app = createServer({ testMode: true, listenHost: "127.0.0.1", listenPort: 0, gatewayPort: 4002, gatewayHost: "100.64.0.6", allowlist: ["127.0.0.1"], stateDir, execute: (value, state, context) => executeIntent(value, state, context, h.runtime) });
  t.after(() => app.close().catch(() => {}));
  t.after(() => rmSync(stateDir, { recursive: true, force: true }));
  async function request(method, url, body) {
    const req = Readable.from(body ? [Buffer.from(JSON.stringify(body))] : []);
    req.method = method; req.url = url; req.socket = { remoteAddress: "127.0.0.1" };
    let status; let result;
    await app.handle(req, { writeHead(code) { status = code; }, end(value) { result = JSON.parse(value); } });
    return { status, result };
  }
  return { app, request };
}

function replayRows(fills) {
  return fills.map(({ contract, execution, attribution, foreignAlertReceipt }) => ({
    contract, execution: { ...execution, acctNumber: ACCOUNT }, attribution, foreignAlertReceipt,
  }));
}

function replayHistory(flat, today, target) {
  // Repeat whole, flat trading days so scaling history never changes today's lots.
  const history = replayRows(flat.foreignExecutions);
  let bytes = Buffer.byteLength(JSON.stringify([...history, ...today]));
  for (let days = 1; bytes < target; days++) {
    const date = new Date(Date.now() - days * 86_400_000);
    const day = date.toISOString().slice(0, 10).replaceAll("-", "");
    if ([0, 6].includes(date.getUTCDay()) || day === "20261126") continue;
    const prior = replayRows(flat.executions);
    for (const { execution } of prior) {
      execution.time = day + execution.time.slice(8);
      execution.orderRef = execution.orderRef.replace("|261217|", `|${day.slice(2)}|`);
      execution.execId = `${day}.${execution.execId}`;
      execution.orderId += days * 100_000;
      execution.permId += days * 100_000;
    }
    history.push(...prior);
    bytes += Buffer.byteLength(JSON.stringify(prior));
  }
  return history;
}

// Private recon snapshots: git ignores this folder, CI does not have it.
const reconDir = new URL("./private-recon/", import.meta.url);
test("recon and full flatten on a doubled paper ledger over loopback", {
  skip: !fs.existsSync(reconDir) && "copy the two 2026-12-17 recon snapshots into private-recon/ next to this file",
}, async (t) => {
  const snapshot = (name) => JSON.parse(readFileSync(new URL(name, reconDir), "utf8"));
  const open = snapshot("amy-recon-jcheck-2146.json");
  const flat = snapshot("amy-recon-clear-2218.json");
  t.mock.timers.enable({ apis: ["Date"], now: Date.parse(flat.observedAt) });
  const today = replayRows(open.executions);
  const closing = replayRows(flat.executions).filter(row => !today.some(prior => prior.execution.execId === row.execution.execId));
  assert.deepEqual([today.length, closing.length, flat.foreignExecutions.length, open.positions.length], [94, 8, 388, 42]);
  const target = 2 * 1_747_040;
  const history = replayHistory(flat, today, target);
  const positions = open.positions.map(row => ({ ...row, account: ACCOUNT }));
  let session;
  const h = harness({
    history, positions, executions: today, orders: open.openOrders.map(row => ({ ...row, account: ACCOUNT })),
    coverage: { status: "complete", gaps: [], target: { fromInclusive: "2026-09-01T04:00:00Z", toExclusive: open.observedAt } },
    resolve: ({ symbol }) => positions.find(row => row.symbol === symbol),
    onSnapshot: (current) => { session = current; },
    afterPlace() {
      const { id, contract, order } = h.broker.placed.at(-1);
      const fill = closing.find(row => row.contract.conId === contract.conId);
      assert.equal(order.action, "SELL");
      assert.equal(order.totalQuantity, fill.execution.shares);
      session.api.emit(events.execDetails, -1, contract, { ...fill.execution, orderId: id, orderRef: order.orderRef });
      session.api.emit(events.position, ACCOUNT, contract, 0, 0);
    },
  });
  h.config.ownership = liveOwnership;
  const { app } = executorHttp(t, h);
  const state = app.ledger.load();
  state.executions = [...history, ...today];
  state.ownershipSnapshot = { account: ACCOUNT, positions, ownershipComplete: true };
  for (const [id, resolution] of Object.entries(open.resolutions)) {
    state.intents.set(id, { action: resolution.action, status: "done", finishedAt: resolution.observedAt, resolution });
  }
  app.ledger.save(state);
  const size = app.ledger.usage().ledgerBytes;
  assert.ok(size >= target && size < target * 1.05);
  assert.equal(app.ledger.load().executions.length, state.executions.length);
  t.diagnostic(`${size} bytes, ${state.executions.length} executions`);

  const { port } = await app.listen();
  const times = {};
  async function post(action) {
    const body = JSON.stringify(intent(action, { intentId: `j-replay-${action}` }));
    const start = performance.now();
    const response = await fetch(`http://127.0.0.1:${port}/v1/intents`, {
      method: "POST", headers: { "content-type": "application/json" }, body, redirect: "error",
    });
    const result = await response.json();
    times[action] = performance.now() - start;
    t.diagnostic(`${action} ${times[action].toFixed(0)} ms, result SHA-256 ${digest(result)}`);
    assert.equal(response.status, 200);
    assert.equal(result.status, "ok");
    assert.equal(result.ownershipComplete, true);
    return result;
  }
  const recon = await post("recon");
  const quantities = list => list.map(({ conId, position }) => [conId, position]);
  assert.deepEqual(quantities(recon.positions), quantities(open.positions));
  assert.deepEqual(recon.deskPositions, open.deskPositions);
  assert.deepEqual(recon.resolutions, open.resolutions);
  assert.equal(recon.foreignExecutions.length, 388);
  const flatten = await post("flatten");
  assert.equal(flatten.cancelled.length, 8);
  assert.equal(flatten.flattened.length, 8);
  assert.deepEqual(flatten.statuses.map(row => row.status), Array(8).fill("Filled"));
  assert.deepEqual(quantities(session.state.positions), quantities(flat.positions));
  assert.deepEqual(app.ledger.load().deskPositions, flat.deskPositions);
  for (const [action, ms] of Object.entries(times)) {
    assert.ok(ms < 10_000, `${action} exceeded 10 s (${ms.toFixed(0)} ms)`);
  }
});

const bracketIds = { parentOrderId: 100, stopOrderId: 101, clientId: 705 };

test("a partially filled place retains both bracket IDs through filled recon for pusher attribution", async (t) => {
  t.mock.method(console, "error", () => {});
  const value = intent();
  const h = harness({ partial: true });
  h.broker.afterPlace = () => { h.broker.partial = false; }; // Only the entry is partially filled.
  const { app, request } = executorHttp(t, h);
  const readLedger = () => JSON.parse(readFileSync(app.ledger.statePath, "utf8"));
  let atWait;
  h.broker.wait = async (ms) => {
    if (ms === 3_000) atWait = readLedger().intents[value.intentId];
  };
  const response = await request("POST", "/v1/intents", value);
  assert.equal(response.status, 409);
  assert.equal(response.result.status, "uncertain");
  const stored = readLedger();
  assert.equal(stored.intents[value.intentId].status, "uncertain");
  assert.deepEqual(stored.intents[value.intentId].result.bracket, bracketIds);
  assert.equal(stored.placements[0].orderIds, undefined);
  assert.equal(atWait.status, "claimed");
  assert.deepEqual(atWait.brokerPlan.placedBracket, bracketIds);

  const entry = fill({ execId: "entry.1", orderId: 100, orderRef: value.orderRef, shares: 1 });
  const stop = fill({ execId: "stop.1", orderId: 101, orderRef: value.orderRef, side: "SLD" });
  const assertAttributed = (ledger) => {
    const attribution = createExecutorAttribution({ ledger, account: ACCOUNT });
    for (const row of [entry, stop]) assert.equal(attribution.resolve(row.execution), value.desk);
  };
  assertAttributed(stored);
  h.broker.executions = [entry, fill({ execId: "remaining.1", orderId: 100, orderRef: value.orderRef, shares: 1 })];
  h.broker.positions = [{ ...contract(), position: 2 }];
  assert.equal((await request("POST", "/v1/intents", intent("recon", { intentId: "j-place-recon" }))).status, 200);
  const ledger = readLedger();
  const resolved = ledger.intents[value.intentId];
  assert.equal(resolved.status, "done");
  assert.equal(resolved.result.resolution.status, "filled");
  assert.deepEqual(resolved.result.bracket, bracketIds);
  assertAttributed(ledger);
  delete resolved.result.bracket;
  const withoutIds = createExecutorAttribution({ ledger, account: ACCOUNT });
  for (const row of [entry, stop]) assert.throws(() => withoutIds.resolve(row.execution), { executorCause: "intent_unmatched" });
});

test("absent recon releases both bracket IDs for a subsequent successful place", async (t) => {
  t.mock.method(console, "error", () => {});
  const h = harness({ noAck: true });
  const { app, request } = executorHttp(t, h);
  const value = intent();
  assert.equal((await request("POST", "/v1/intents", value)).result.status, "uncertain");
  const stored = app.ledger.load();
  assert.equal(stored.intents.get(value.intentId).status, "uncertain"); assert.equal(stored.placements[0].status, "uncertain");
  assert.deepEqual(stored.intents.get(value.intentId).result.bracket, bracketIds);
  h.broker.noAck = false;
  assert.equal((await request("POST", "/v1/intents", intent("recon", { intentId: "j-real-http-recon" }))).status, 200);
  const lookup = await request("GET", `/v1/intents/${value.intentId}`);
  assert.equal(lookup.status, 200); assert.equal(lookup.result.resolution.status, "absent");
  assert.equal(Object.hasOwn(lookup.result, "bracket"), false);
  assert.deepEqual(app.ledger.load().intents.get(value.intentId).brokerPlan.placedBracket, bracketIds);

  h.broker.placed.length = 0; // Reissue both IDs to a different desk.
  const next = intent("place", { intentId: "joe-reused-ids", desk: "joe", orderRef: ref("joe") });
  const response = await request("POST", "/v1/intents", next);
  assert.equal(response.status, 200);
  assert.deepEqual(response.result.bracket, {
    ...bracketIds, orderRef: next.orderRef, errors: [],
    statuses: [100, 101].map(orderId => ({ orderId, clientId: 705, status: "Submitted", filled: 0, remaining: 2, averageFillPrice: 100 })),
  });
  const ledger = JSON.parse(readFileSync(app.ledger.statePath, "utf8"));
  assert.deepEqual(ledger.placements[1].orderIds, [100, 101]);
  assert.deepEqual(ledger.intents[next.intentId].result, response.result);
  const attribution = createExecutorAttribution({ ledger, account: ACCOUNT });
  for (const orderId of [100, 101]) assert.equal(attribution.resolve({ clientId: 705, orderId }), next.desk);
});

for (const published of [false, true]) {
  async function placeWithFailedPlanSave(t, { noAck = false } = {}) {
    const logged = t.mock.method(console, "error", () => {});
    const value = intent();
    const h = harness({ noAck, ackModification: true });
    const { app, request } = executorHttp(t, h);
    let atWait;
    h.broker.wait = async (ms) => {
      if (ms === 3_000) atWait = h.broker.placed.map(row => [row.id, row.order.transmit]);
    };
    const savingBracket = () => h.broker.placed.length === 2 && !atWait;
    const fault = publishedSaveFault(t, app.ledger, () => published && savingBracket());
    const save = app.ledger.save;
    t.mock.method(app.ledger, "save", (state) => {
      if (!published && savingBracket()) throw new Error("bracket save failed");
      save(state);
    });
    const response = await request("POST", "/v1/intents", value);
    assert.deepEqual(atWait, [[100, false], [101, true]]);
    assert.equal(h.broker.live.size, 0);
    assert.equal(response.status, 409);
    assert.equal(response.result.status, "uncertain");
    assert.equal(response.result.code, "uncertain");
    assert.deepEqual(response.result.bracket, bracketIds);
    const ledger = app.ledger.load();
    const stored = ledger.intents.get(value.intentId);
    assert.deepEqual(stored.brokerPlan.placedBracket, bracketIds);
    const error = logged.mock.calls.at(-1).arguments[0];
    if (published) {
      assert.equal(error, fault.error);
      assert.equal(error.published, true);
      assert.equal(stored.status, "claimed");
      assert.equal(stored.result, undefined);
      if (noAck) assert.equal(readFileSync(app.ledger.statePath, "utf8"), fault.body);
    } else {
      assert.match(error.message, /bracket save failed/);
      assert.equal(stored.status, "uncertain");
      assert.deepEqual(stored.result.bracket, bracketIds);
    }
    const body = readFileSync(app.ledger.statePath, "utf8");
    const lookup = await request("GET", `/v1/intents/${value.intentId}`);
    const replay = await request("POST", "/v1/intents", value);
    assert.equal(lookup.status, 409);
    assert.equal(lookup.result.status, "uncertain");
    assert.equal(replay.status, 409);
    assert.equal(replay.result.status, "uncertain");
    assert.equal(replay.result.idempotentReplay, true);
    assert.equal(h.broker.placed.length, 2);
    assert.equal(readFileSync(app.ledger.statePath, "utf8"), body);
    return { h, app, request, value, placement: ledger.placements[0] };
  }

  test(`acknowledged place permits modify-stop after a bracket plan save failure (published=${published})`, async (t) => {
    const { h, app, request, placement } = await placeWithFailedPlanSave(t);
    // The parent filled and its original stop is working on the next snapshot.
    h.broker.executions = [fill({ orderId: 100 })];
    h.broker.positions = [{ ...contract(), position: 2 }];
    h.broker.orders = [order({ ...h.broker.placed[1].order, orderId: 101 })];
    const amend = intent("modify-stop", { intentId: "j-amend-after-save", symbol: "AAPL", orderId: 101, order: { stopPrice: 100 } });
    const modified = await request("POST", "/v1/intents", amend);
    assert.equal(modified.status, 200, modified.result.reason);
    assert.equal(placement.status, "submitted");
    assert.deepEqual(placement.orderIds, [100, 101]);
    assert.deepEqual(h.broker.placed.map(row => row.id), [100, 101, 101]);
    assert.equal(app.ledger.load().placements[0].currentStopPrice, 100);
  });

  test(`place transmits and waits despite a bracket save failure (published=${published})`, async (t) => {
    // A missing acknowledgement must not mask a published error.
    const { h, app, request, value, placement } = await placeWithFailedPlanSave(t, { noAck: published });
    if (published) {
      assert.equal(placement.status, "uncertain");
      assert.equal(placement.orderIds, undefined);
    }
    h.broker.executions = [fill({ orderId: 100, shares: 1, orderRef: value.orderRef })];
    h.broker.positions = [{ ...contract(), position: 1 }];
    assert.equal((await request("POST", "/v1/intents", intent("recon", { intentId: "j-partial-recon" }))).status, 200);
    const partial = app.ledger.load().intents.get(value.intentId);
    assert.equal(partial.status, "uncertain");
    assert.equal(partial.result.resolution.status, "partial");
    assert.deepEqual(partial.result.bracket, bracketIds);
  });
}

for (const failure of ["execution sync", "receipt save", "acknowledgement save"]) {
  test(`a published plan still saves acknowledged bracket IDs after a failed ${failure}`, async t => {
    const logged = t.mock.method(console, "error", () => {});
    const h = harness(), value = intent();
    const { app, request } = executorHttp(t, h);
    const fault = publishedSaveFault(t, app.ledger, () => h.broker.placed.length === 2);
    // Introduce a malformed execution or a new foreign receipt only after transmission.
    let placingSession;
    h.broker.onSnapshot = session => { if (session.api.clientId === 705) placingSession = session; };
    h.broker.afterPlace = count => {
      if (count === 2 && failure === "execution sync") placingSession.state.executions.push({});
      if (count === 2 && failure === "receipt save") placingSession.state.executions.push(
        fill({ execId: "foreign.01", clientId: 28, orderRef: "", time: new Date().toISOString() }));
    };
    let attempts = 0;
    const save = app.ledger.save;
    t.mock.method(app.ledger, "save", state => {
      if (state.placements[0]?.orderIds) attempts++;
      if (state.foreignAlerts?.length && failure === "receipt save") {
        throw Object.assign(new Error("private receipt details"), { errorClass: "ENOSPC", published: false });
      }
      if (attempts === 1 && failure === "acknowledgement save") {
        throw Object.assign(new Error("acknowledgement write failed"), { published: false });
      }
      save(state);
    });
    const response = await request("POST", "/v1/intents", value);
    assert.equal(fault.error.published, true);
    assert.equal(logged.mock.calls.at(-1).arguments[0], fault.error);
    assert.equal(JSON.parse(fault.body).placements[0].orderIds, undefined);
    const ledger = app.ledger.load();
    if (failure === "receipt save") {
      assert.deepEqual(JSON.parse(logged.mock.calls.at(-2).arguments[0]), {
        event: "place_save_failed", intentId: value.intentId, stage: "receipt", code: "ENOSPC", published: false,
      });
      assert.equal(ledger.foreignAlerts?.length ?? 0, 0);
    }
    assert.deepEqual(ledger.placements[0].orderIds, [100, 101]);
    assert.equal(ledger.placements[0].status, "submitted");
    assert.equal(attempts, failure === "execution sync" ? 1 : 2);
    assert.equal(ledger.intents.get(value.intentId).status, "claimed");
    assert.equal(ledger.intents.get(value.intentId).result, undefined);
    assert.equal(response.status, 409);
    assert.deepEqual(response.result.bracket, bracketIds);
    assert.equal(h.broker.placed.length, 2);
  });
}

test("a published plan cannot hide failed acknowledgement writes from the log", async t => {
  const logged = t.mock.method(console, "error", message => {
    if (typeof message === "string") throw new Error("diagnostic logger failed");
  });
  const h = harness(), value = intent();
  const { app, request } = executorHttp(t, h);
  const fault = publishedSaveFault(t, app.ledger, () => h.broker.placed.length === 2);
  const save = app.ledger.save;
  t.mock.method(app.ledger, "save", state => {
    if (state.placements[0]?.orderIds) {
      throw Object.assign(new Error("private write details"), { code: "ENOSPC", errorClass: "ENOSPC", published: false });
    }
    save(state);
  });
  const response = await request("POST", "/v1/intents", value);
  assert.equal(response.status, 409);
  assert.equal(response.result.code, "uncertain");
  assert.deepEqual(response.result.bracket, bracketIds);
  assert.equal(readFileSync(app.ledger.statePath, "utf8"), fault.body);
  assert.equal(logged.mock.calls.at(-1).arguments[0], fault.error);
  assert.deepEqual(logged.mock.calls.slice(0, -1).map(call => JSON.parse(call.arguments[0])), [
    { event: "place_save_failed", intentId: value.intentId, stage: "plan", code: "EIO", published: true },
    { event: "place_save_failed", intentId: value.intentId, stage: "acknowledgement", code: "ENOSPC", published: false },
    { event: "place_save_failed", intentId: value.intentId, stage: "acknowledgement_retry", code: "ENOSPC", published: false },
  ]);
});

test("a failed uncertainty save cannot turn a transmitted place into a rejection", async (t) => {
  t.mock.method(console, "error", () => {});
  const h = harness({ noAck: true });
  const { app, request } = executorHttp(t, h);
  const value = intent();
  const save = app.ledger.save;
  let failed = false;
  t.mock.method(app.ledger, "save", (state) => {
    // Fail the executor's catch write once. The server's result write can succeed.
    if (!failed && state.placements[0]?.status === "uncertain" && state.placements[0].error) {
      failed = true;
      throw Object.assign(new Error("uncertainty save failed"), { code: "EIO", published: false });
    }
    save(state);
  });
  const response = await request("POST", "/v1/intents", value);
  assert.equal(failed, true);
  assert.equal(h.broker.placed[1].order.transmit, true);
  const stored = app.ledger.load();
  const record = stored.intents.get(value.intentId);
  assert.equal(record.status, "uncertain");
  assert.equal(record.result.status, "uncertain");
  assert.deepEqual(record.result.bracket, bracketIds);
  assert.equal(stored.placements[0].status, "uncertain");
  assert.equal(stored.placements[0].orderIds, undefined);
  assert.equal(response.status, 409);
  assert.equal(response.result.code, "uncertain");
  assert.equal((await request("POST", "/v1/intents", value)).status, 409);
  assert.equal(h.broker.placed.length, 2);

  h.broker.executions = [fill({ orderId: 100 })];
  h.broker.positions = [{ ...contract(), position: 2 }];
  assert.equal((await request("POST", "/v1/intents", intent("recon", { intentId: "j-recon-after-save" }))).status, 200);
  assert.equal(app.ledger.load().intents.get(value.intentId).resolution.status, "filled");
});

test("an unconfirmed flatten retains exact closing IDs through recon for pusher attribution", async (t) => {
  t.mock.method(console, "error", () => {});
  const value = intent("flatten");
  const h = harness({ noAck: true, history: [fill()], positions: [{ ...contract(), position: 2 }] });
  const { app, request } = executorHttp(t, h);
  const readLedger = () => JSON.parse(readFileSync(app.ledger.statePath, "utf8"));
  let atWait;
  h.broker.wait = async (ms) => {
    if (ms === 4_000) atWait = readLedger().intents[value.intentId];
  };
  const response = await request("POST", "/v1/intents", value);
  assert.equal(response.status, 409);
  assert.equal(response.result.status, "uncertain");
  const flattened = [{ orderId: 100, symbol: "AAPL", quantity: 2, clientId: 705 }];
  assert.equal(atWait.status, "claimed");
  assert.deepEqual(atWait.brokerPlan.placedClosing, flattened);
  const stored = readLedger().intents[value.intentId];
  assert.equal(stored.status, "uncertain");
  assert.deepEqual(stored.result.flattened, flattened);

  const closing = fill({ execId: "closing.1", orderId: 100, orderRef: value.orderRef, side: "SLD" });
  h.broker.executions = [closing];
  h.broker.positions = [];
  assert.equal((await request("POST", "/v1/intents", intent("recon", { intentId: "j-flatten-recon" }))).status, 200);
  const ledger = readLedger();
  const resolved = ledger.intents[value.intentId];
  assert.equal(resolved.status, "done");
  assert.equal(resolved.result.resolution.status, "filled");
  assert.deepEqual(resolved.result.flattened, flattened);
  const attribute = () => createExecutorAttribution({ ledger, account: ACCOUNT }).resolve(closing.execution);
  assert.equal(attribute(), value.desk);
  delete resolved.result.flattened;
  assert.throws(attribute, { executorCause: "intent_unmatched" });
});

test("absent recon releases an uncertain flatten's closing ID for reuse", async (t) => {
  t.mock.method(console, "error", () => {});
  const value = intent("flatten");
  const h = harness({ noAck: true, history: [fill()], positions: [{ ...contract(), position: 2 }] });
  const { app, request } = executorHttp(t, h);
  const response = await request("POST", "/v1/intents", value);
  assert.equal(response.result.status, "uncertain");
  const placed = [{ orderId: 100, symbol: "AAPL", quantity: 2, clientId: 705 }];
  assert.deepEqual(app.ledger.load().intents.get(value.intentId).result.flattened, placed);

  assert.equal((await request("POST", "/v1/intents", intent("recon", { intentId: "j-absent-recon" }))).status, 200);
  const resolved = app.ledger.load().intents.get(value.intentId);
  assert.equal(resolved.result.resolution.status, "absent");
  assert.equal(Object.hasOwn(resolved.result, "flattened"), false);
  assert.deepEqual(resolved.brokerPlan.placedClosing, placed);

  h.broker.noAck = false;
  h.broker.placed.length = 0; // The fake gateway will issue order ID 100 again.
  const next = intent("flatten", { intentId: "j-reused-id" });
  assert.equal((await request("POST", "/v1/intents", next)).status, 200);
  const ledger = JSON.parse(readFileSync(app.ledger.statePath, "utf8"));
  const closing = fill({ execId: "reused.1", orderId: 100, orderRef: next.orderRef, side: "SLD" });
  assert.equal(createExecutorAttribution({ ledger, account: ACCOUNT }).resolve(closing.execution), next.desk);
});

function twoLegFlatten() {
  const short = { ...fill({ execId: "short.1", orderId: 21, side: "SLD", shares: 3 }), contract: contract("MSFT", 2) };
  return harness({ history: [fill(), short], positions: [{ ...contract(), position: 2 }, { ...short.contract, position: -3 }] });
}

for (const faults of [["rename"], ["fsync"], ["rename", "rename"], ["rename", "fsync"]]) {
  test(`flatten places both legs and waits despite a live save failure (${faults.join(" then ")})`, async (t) => {
    const logged = t.mock.method(console, "error", () => {});
    const value = intent("flatten");
    const h = twoLegFlatten();
    h.broker.orders = [order({ action: "SELL", orderType: "STP" }), order({ ...contract("MSFT", 2), orderId: 31, orderType: "STP", quantity: 3 })];
    const { app, request } = executorHttp(t, h);
    const fault = () => h.broker.live.has(705) && faults[h.broker.placed.length - 1];
    const rename = fs.renameSync;
    let failedRenames = 0;
    t.mock.method(fs, "renameSync", (from, to) => {
      if (to === app.ledger.statePath && fault() === "rename") {
        failedRenames++;
        throw new Error(`rename failed on leg ${h.broker.placed.length}`);
      }
      return rename(from, to);
    });
    const published = publishedSaveFault(t, app.ledger, () => fault() === "fsync");
    // A missing acknowledgement must not mask the published error either.
    h.broker.noAck = faults[0] === "fsync";
    let atWait;
    h.broker.wait = async (ms) => {
      if (ms === 4_000) atWait = h.broker.placed.map(row => row.id);
    };
    const response = await request("POST", "/v1/intents", value);
    assert.deepEqual(h.broker.cancelled, [30, 31]);
    assert.deepEqual(atWait, [100, 101]);
    assert.equal(h.broker.live.size, 0);
    assert.equal(failedRenames, faults.filter(name => name === "rename").length);
    const placed = [{ orderId: 100, symbol: "AAPL", quantity: 2, clientId: 705 }, { orderId: 101, symbol: "MSFT", quantity: 3, clientId: 705 }];
    const stored = app.ledger.load().intents.get(value.intentId);
    assert.deepEqual(stored.brokerPlan.placedClosing, placed);
    assert.equal(response.status, 409);
    assert.equal(response.result.status, "uncertain");
    assert.equal(response.result.code, "uncertain");
    assert.deepEqual(response.result.flattened, placed);
    const error = logged.mock.calls[0].arguments[0];
    if (faults.includes("fsync")) {
      assert.equal(error, published.error);
      assert.equal(error.published, true);
      assert.equal(stored.status, "claimed");
    } else {
      assert.match(error.message, /rename failed on leg 1/);
      assert.equal(stored.status, "uncertain");
      assert.deepEqual(stored.result.flattened, placed);
    }
  });
}

test("a flatten saves each close and retains both IDs when post-processing fails", async (t) => {
  t.mock.method(console, "error", () => {});
  const value = intent("flatten");
  const h = twoLegFlatten();
  const { app, request } = executorHttp(t, h);
  let firstClose;
  h.broker.afterPlace = (count) => {
    if (count === 2) firstClose = app.ledger.load().intents.get(value.intentId).brokerPlan.placedClosing;
  };
  const save = app.ledger.save;
  t.mock.method(app.ledger, "save", (state) => {
    if (h.broker.placed.length && !h.broker.live.size && state.intents.get(value.intentId).status === "claimed") throw new Error("post-processing save failed");
    save(state);
  });
  assert.equal((await request("POST", "/v1/intents", value)).status, 409);
  const stored = app.ledger.load().intents.get(value.intentId);
  assert.equal(stored.status, "uncertain");
  assert.deepEqual(firstClose, [{ orderId: 100, symbol: "AAPL", quantity: 2, clientId: 705 }]);
  assert.deepEqual(stored.result.flattened, [...firstClose, { orderId: 101, symbol: "MSFT", quantity: 3, clientId: 705 }]);
});

test("a later contract mismatch refuses the entire cancellation batch", async () => {
  const h = harness({ orders: [order(), order({ orderId: 31, conId: 999 })] });
  await assert.rejects(h.run(intent("cancel", { orderRef: ref() })), /mismatch/);
  assert.deepEqual(h.broker.cancelled, []);
});

test("placement re-evaluates account brakes on the placing client's fresh snapshot", async () => {
  const h = harness();
  h.broker.onFx = () => { h.broker.positions = [{ ...contract(), position: 1 }]; };
  await assert.rejects(h.run(intent()), /piling/);
  assert.deepEqual(h.broker.placed, []);
});

test("first-day paper place uses broker reconciliation and conservative concurrency when history is incomplete", async () => {
  const h = harness({ missingHistory: true });
  const result = await h.run(intent());
  assert.equal(result.status, "ok"); assert.equal(result.ownershipHistory.status, "unavailable");
  assert.equal(h.broker.placed.length, 2);
  const crowded = harness({ coverage: { status: "known", gaps: [{}] }, positions: ["MSFT", "NVDA", "META"].map((symbol, index) => ({ ...contract(symbol, index + 2), position: 1 })) });
  await assert.rejects(crowded.run(intent()), /desk concurrent/);
  assert.deepEqual(crowded.broker.placed, []);
});

test("recon resolves uncertain cancellation and flatten plans to filled, partial or absent", async () => {
  for (const action of ["cancel", "flatten"]) for (const resolution of ["filled", "partial", "absent"]) {
    const state = ledger();
    const refs = ref("j", "uncertain-plan");
    const quantity = resolution === "filled" ? 2 : resolution === "partial" ? 1 : 0;
    const executions = quantity ? [fill({ execId: "outcome.1", orderRef: refs, side: action === "flatten" ? "SLD" : "BOT", shares: quantity, orderId: 30 })] : [];
    state.intents.set("uncertain-plan", { status: "uncertain", action, claimedAt: new Date().toISOString(), orderRef: refs, result: { status: "uncertain" }, brokerPlan: { clientId: 705, orderRef: refs, closing: action === "flatten" ? [{ conId: 1, quantity: 2, side: "SELL" }] : [], cancellationTargets: action === "cancel" ? [{ clientId: 705, orderId: 30, quantity: 2 }] : [] } });
    const record = state.intents.get("uncertain-plan");
    const placed = [{ orderId: 30, symbol: "AAPL", quantity: 2, clientId: 705 }];
    if (action === "flatten") {
      record.brokerPlan.placedClosing = placed;
      if (resolution === "partial") record.result.flattened = [];
      if (resolution === "filled") record.result.flattened = [{ ...placed[0], orderId: 31 }];
    }
    const expected = record.result.flattened?.length ? record.result.flattened : placed;
    const positions = quantity ? [{ ...contract(), position: action === "flatten" ? 2 - quantity : quantity }].filter((row) => row.position) : [];
    const h = harness({ executions, history: action === "flatten" ? [fill({ execId: "opening.1" })] : [], positions });
    await h.run(intent("recon"), state);
    assert.equal(state.intents.get("uncertain-plan").resolution.status, resolution);
    assert.equal(state.intents.get("uncertain-plan").status, resolution === "partial" ? "uncertain" : "done");
    assert.deepEqual(record.result.flattened, action === "flatten" && resolution !== "absent" ? expected : undefined);
  }
});

function modifyFixture(options = {}) {
  const short = options.short === true;
  const protective = order({ orderId: 21, parentId: 20, action: short ? "BUY" : "SELL", orderType: "STP", auxPrice: short ? 120 : 95, account: ACCOUNT, tif: "DAY", outsideRth: false, triggerMethod: 2, ...options.stop });
  const execution = fill({ side: short ? "SLD" : "BOT", ...options.fill });
  const state = ledger();
  state.placements.push({ intentId: "original-bracket", desk: "j", symbol: "AAPL", clientId: 705, orderRef: ref(), side: short ? "SELL" : "BUY", quantity: 2, orderIds: [20, 21], day: newYorkDay(), reservedAt: new Date().toISOString(), status: "submitted", riskEur: 1, notionalEur: 200 });
  const value = intent("modify-stop", { symbol: "AAPL", orderId: 21, order: { stopPrice: short ? 115 : 100 } });
  state.intents.set(value.intentId, { action: value.action, status: "claimed", orderId: 21, claimedAt: new Date().toISOString() });
  const h = harness({ orders: [protective], executions: [execution], positions: [{ ...contract(), position: short ? -2 : 2 }], mark: 110, ackModification: true, ...options });
  return { ...h, state, value };
}

test("modify-stop tightens long and short brackets with one same-ID update and durable history", async (t) => {
  for (const short of [false, true]) await t.test(short ? "BUY stop moves down" : "SELL stop moves up", async () => {
    const h = modifyFixture({ short }); const saved = []; const originalContract = { ...h.broker.orders[0] };
    const result = await h.run(h.value, h.state, { saveState: (state) => saved.push(structuredClone(state)) });
    assert.equal(result.status, "ok"); assert.deepEqual(h.broker.connections, [705]);
    assert.equal(h.broker.placed.length, 1); assert.deepEqual(h.broker.cancelled, []);
    const placed = h.broker.placed[0];
    assert.equal(placed.id, 21); assert.equal(placed.clientId, 705); assert.deepEqual(placed.contract, originalContract);
    assert.equal(placed.order.auxPrice, short ? 115 : 100);
    for (const [field, expected] of Object.entries({ totalQuantity: 2, parentId: 20, orderRef: ref(), action: short ? "BUY" : "SELL", account: ACCOUNT, tif: "DAY", orderType: "STP", outsideRth: false, triggerMethod: 2, transmit: true })) assert.equal(placed.order[field], expected);
    assert.equal(saved[0].placements[0].stopHistory[0].status, "reserved");
    assert.equal(saved[0].intents.get(h.value.intentId).brokerPlan.modification.to, h.value.order.stopPrice);
    const change = h.state.placements[0].stopHistory[0];
    assert.equal(change.from, short ? 120 : 95); assert.equal(change.to, short ? 115 : 100); assert.equal(change.intentId, h.value.intentId); assert.ok(change.at);
    assert.equal(change.status, "submitted"); assert.equal(h.state.intents.get(h.value.intentId).modification.status, "submitted");
    assert.equal(h.state.placements[0].currentStopPrice, h.value.order.stopPrice);
    assert.equal(h.state.activeOrders[0].auxPrice, h.value.order.stopPrice);
    assert.equal(h.state.placements.length, 1); assert.equal(brakeUsage(h.state).newToday, 1); assert.equal(h.broker.live.size, 0);
  });
});

test("modify-stop orderRef selects the child and preserves the original uppercase broker tag", async () => {
  const h = modifyFixture({ stop: { orderRef: ref("J") } });
  h.broker.orders.push(order({ orderId: 20, orderRef: ref("J") }));
  const result = await h.run(intent("modify-stop", { symbol: "AAPL", orderRef: ref("J"), order: { stopPrice: 100 } }), h.state);
  assert.equal(result.status, "ok"); assert.equal(h.broker.placed[0].id, 21); assert.equal(h.broker.placed[0].order.orderRef, ref("J"));
});

test("modify-stop uses recent delayed last despite subscription warnings and quote-cleanup 300", async (t) => {
  for (const warning of ["mark354", "mark10089", "mark10167"]) for (const short of [false, true]) await t.test(`${warning}: ${short ? "short" : "long"} tick 68`, async () => {
    const field = 68;
    const h = modifyFixture({ short, quotes: [[field, 110]], delayedLastTimestamp: Math.floor(Date.now() / 1000) - 900, [warning]: true, markCancel300: true });
    h.value.order.stopPrice = 110 * (short ? 1.005 : 0.995);
    const result = await h.run(h.value, h.state);
    assert.equal(result.status, "ok"); assert.equal(result.modification.mark.field, field);
    assert.equal(result.modification.mark.delayed, true);
    assert.equal(result.modification.mark.source, "delayed");
    assert.equal(result.modification.mark.symbol, "AAPL");
    assert.ok(result.modification.mark.dataAgeSeconds >= 900 && result.modification.mark.dataAgeSeconds < 902);
    assert.equal(result.modification.mark.receivedAt, result.modification.mark.observedAt);
    assert.equal(h.broker.placed.length, 1); assert.deepEqual(h.broker.marketDataTypes, [3]);
    assert.ok(result.modification.mark.observedAt);
  });
});

test("modify-stop refuses old or unknown delayed data ages before any broker side effect", async (t) => {
  const timestamp = Math.floor(Date.now() / 1000);
  for (const [name, options] of [
    ["last older than 20 minutes", { quotes: [[68, 110]], delayedLastTimestamp: timestamp - 1201 }],
    ["last without tick 88", { quotes: [[68, 110]] }],
    ["close only", { quotes: [[75, 110]] }],
    ["close cannot borrow last timestamp", { quotes: [[75, 110]], delayedLastTimestamp: timestamp - 900 }],
    ["invalid timestamp", { quotes: [[68, 110]], delayedLastTimestamp: "invalid" }],
    ["future timestamp", { quotes: [[68, 110]], delayedLastTimestamp: timestamp + 60 }],
    ["zero timestamp", { quotes: [[68, 110]], delayedLastTimestamp: 0 }],
    ["wrong request timestamp", { quotes: [[68, 110]], onMarkRequest: (api, id) => api.emit(events.tickString, id + 1, 88, String(timestamp - 900)) }],
    ["live timestamp is not delayed timestamp", { quotes: [[68, 110]], onMarkRequest: (api, id) => api.emit(events.tickString, id, 45, String(timestamp - 900)) }],
  ]) await t.test(name, async () => {
    const h = modifyFixture(options);
    await assert.rejects(h.run(h.value, h.state), (error) => error.publicCode === "modify_stop_refused" && /mark too old or age unknown/.test(error.publicReason));
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
    assert.equal(h.broker.live.size, 0);
  });
});

test("modify-stop supports tick 88 before the price and a configurable delayed-age limit", async (t) => {
  for (const maxAge of [899, 902]) await t.test(`limit ${maxAge}s`, async () => {
    const timestamp = Math.floor(Date.now() / 1000) - 900;
    const h = modifyFixture({ quotes: [[68, 110]], onMarkRequest: (api, id) => api.emit(events.tickString, id, 88, String(timestamp)) });
    h.config.maxDelayedMarkAgeSeconds = maxAge;
    if (maxAge < 900) {
      await assert.rejects(h.run(h.value, h.state), /mark too old or age unknown/);
      assert.deepEqual(h.broker.placed, []);
    } else assert.equal((await h.run(h.value, h.state)).status, "ok");
  });
});

test("modify-stop rechecks delayed data age immediately before submission", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: Math.floor(Date.now() / 1000) * 1000 });
  const h = modifyFixture({ quotes: [[68, 110]], delayedLastTimestamp: Math.floor(Date.now() / 1000) - 1199 });
  await assert.rejects(h.run(h.value, h.state, { saveState: () => t.mock.timers.tick(2000) }), /mark too old or age unknown/);
  assert.deepEqual(h.broker.placed, []);
});

test("live modify-stop behaviour and source reporting stay unchanged without tick 88", async (t) => {
  for (const field of [4, 9]) await t.test(`live tick ${field}`, async () => {
    const h = modifyFixture({ quotes: [[field, 110]] });
    const result = await h.run(h.value, h.state);
    assert.equal(result.status, "ok"); assert.equal(h.broker.placed.length, 1);
    assert.equal(result.modification.mark.source, "live");
    assert.equal(result.modification.mark.field, field);
    assert.equal(result.modification.mark.dataAgeSeconds, null);
    assert.ok(result.modification.mark.receivedAt);
  });
});

test("recon reports mark sources and known or unknown ages without enforcing an age limit", async (t) => {
  for (const [name, quotes, age, source, field] of [
    ["recent delayed last", [[68, 110]], 900, "delayed", 68],
    ["old delayed last", [[68, 110]], 3600, "delayed", 68],
    ["unknown delayed last", [[68, 110]], null, "delayed", 68],
    ["delayed close", [[75, 110]], null, "delayed", 75],
    ["delayed midpoint", [[66, 109], [67, 111]], null, "delayed", "midpoint"],
    ["live last", [[4, 110]], null, "live", 4],
    ["live midpoint", [[1, 109], [2, 111]], null, "live", "midpoint"],
  ]) await t.test(name, async () => {
    const h = harness({ positions: [{ ...contract(), position: 2 }, ...keptPositions()], quotes, ...(age === null ? {} : { delayedLastTimestamp: Math.floor(Date.now() / 1000) - age }), ...(source === "delayed" ? { mark10167: true } : {}) });
    const result = await h.run(intent("recon"));
    assert.equal(result.status, "ok"); assert.equal(result.marks.length, 1);
    const mark = result.marks[0];
    assert.equal(mark.symbol, "AAPL"); assert.equal(mark.conId, 1); assert.equal(mark.price, 110);
    assert.equal(mark.source, source); assert.equal(mark.field, field);
    assert.ok(Number.isFinite(Date.parse(mark.receivedAt)));
    if (age === null) assert.equal(mark.dataAgeSeconds, null);
    else assert.ok(mark.dataAgeSeconds >= age && mark.dataAgeSeconds < age + 2);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
  });
});

test("delayed modify-stop retains the 0.5% distance and blocks target mark errors without delayed evidence", async (t) => {
  for (const [name, options, price, reason] of [
    ["distance unchanged", { quotes: [[68, 110]], delayedLastTimestamp: Math.floor(Date.now() / 1000) - 900 }, 109.5, /at least 0.5%/],
    ["no delayed quote", { noMark: true, mark354: true }, 100, /reconciliation|fresh last\/close/],
    ["354 plus live tick only", { quotes: [[4, 110]], mark354: true }, 100, /reconciliation/],
    ["10167 without delayed quote", { noMark: true, mark10167: true }, 100, /reconciliation|fresh last\/close/],
    ["10167 plus live tick only", { quotes: [[4, 110]], mark10167: true }, 100, /reconciliation/],
    ["10089 without delayed quote", { noMark: true, mark10089: true }, 100, /reconciliation|fresh last\/close/],
    ["10168 stays blocking even with delayed quote", { quotes: [[68, 110]], onMarkRequest: (api, id) => api.emit(events.error, new Error("delayed data not enabled"), 10168, id) }, 100, /reconciliation/],
    ["another target quote error", { quotes: [[68, 110]], onMarkRequest: (api, id) => api.emit(events.error, new Error("quote failed"), 200, id) }, 100, /reconciliation/],
  ]) await t.test(name, async () => {
    const h = modifyFixture(options); h.value.order.stopPrice = price;
    await assert.rejects(h.run(h.value, h.state), reason);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
  });
});

test("a failed non-desk KO mark does not block AAPL modify-stop; order reconciliation stays strict", async (t) => {
  for (const orderError of [false, true]) await t.test(orderError ? "order errors block" : "unrelated mark errors do not block", async () => {
    const h = modifyFixture({
      positions: [{ ...contract(), position: 2 }, { ...contract("KO", 2), position: 10 }],
      quotes: [[68, 110]], delayedLastTimestamp: Math.floor(Date.now() / 1000) - 900, noMarkSymbols: ["KO"], markCancel300: true,
      onMarkRequest: (api, id, c) => { if (c.symbol === "KO") api.emit(events.error, new Error("KO live data unsubscribed"), 354, id); },
      onSnapshot: async (session) => {
        await freshMarks(session, { conId: 2 });
        assert.equal(session.state.errors[0].scope, "mark"); assert.equal(session.state.errors[0].symbol, "KO");
        if (orderError) session.api.emit(events.error, new Error("order reconciliation failed"), 201, 882000);
      },
    });
    if (orderError) { await assert.rejects(h.run(h.value, h.state), /reconciliation/); assert.deepEqual(h.broker.placed, []); }
    else {
      assert.equal((await h.run(h.value, h.state)).status, "ok");
      assert.deepEqual(h.broker.markRequests.map((row) => row.id), [882000, 882001]);
    }
  });
});

test("fresh marks accept delayed bid/ask and close and never request KEEP symbols", async () => {
  for (const quotes of [[[66, 109], [67, 111]], [[75, 110]]]) {
    const h = harness({ positions: [{ ...contract(), position: 2 }, ...keptPositions()], quotes, mark354: true });
    const session = await h.connect(700);
    try {
      await freshMarks(session);
      assert.equal(session.state.marks[1].price, 110); assert.equal(session.state.marks[1].delayed, true);
      assert.equal(session.state.errors[0].informational, true);
      assert.deepEqual(h.broker.markRequests.map((row) => row.contract.symbol), ["AAPL"]);
    } finally { session.close(); }
  }
});

test("modify-stop refuses unsafe requests before any placeOrder or cancellation", async (t) => {
  const cases = [
    ["equal long stop", {}, (h) => { h.value.order.stopPrice = 95; }, /strictly tighten/],
    ["looser long stop", {}, (h) => { h.value.order.stopPrice = 94; }, /strictly tighten/],
    ["equal short stop", { short: true }, (h) => { h.value.order.stopPrice = 120; }, /strictly tighten/],
    ["looser short stop", { short: true }, (h) => { h.value.order.stopPrice = 121; }, /strictly tighten/],
    ["long inside mark distance", {}, (h) => { h.value.order.stopPrice = 109.5; }, /at least 0.5%/],
    ["long crosses mark", {}, (h) => { h.value.order.stopPrice = 111; }, /at least 0.5%/],
    ["short inside mark distance", { short: true }, (h) => { h.value.order.stopPrice = 110.5; }, /at least 0.5%/],
    ["short crosses mark", { short: true }, (h) => { h.value.order.stopPrice = 109; }, /at least 0.5%/],
    ["no fresh quote", { noMark: true }, () => {}, /fresh last\/close mark/],
    ["bid/ask cannot replace last/close", { quotes: [[1, 109], [2, 111]] }, () => {}, /fresh last\/close mark/],
    ["legacy client 27", { stop: { clientId: 27 } }, () => {}, /executor client/],
    ["unmapped client 229", { stop: { clientId: 229 } }, () => {}, /executor client/],
    ["another desk tag", { stop: { orderRef: ref("joe") } }, () => {}, /requesting desk/],
    ["missing desk tag", { stop: { orderRef: "legacy" } }, () => {}, /requesting desk/],
    ["filled stop", { stop: { status: "Filled" } }, () => {}, /working stop/],
    ["cancelled stop", { stop: { status: "Cancelled" } }, () => {}, /working stop/],
    ["inactive stop", { stop: { status: "Inactive" } }, () => {}, /working stop/],
    ["pending cancellation", { stop: { status: "PendingCancel" } }, () => {}, /working stop/],
    ["non-STP", { stop: { orderType: "LMT" } }, () => {}, /not an STP/],
    ["standalone stop", { stop: { parentId: 0 } }, () => {}, /not a bracket child/],
    ["unrecorded parent", { stop: { parentId: 999 } }, () => {}, /recorded executor protective bracket/],
    ["wrong bracket side", {}, (h) => { h.state.placements[0].side = "SELL"; }, /recorded executor protective bracket/],
    ["wrong bracket ID", {}, (h) => { h.state.placements[0].orderIds = [20, 22]; }, /recorded executor protective bracket/],
    ["KEEP TSLA", { stop: { symbol: "TSLA" } }, () => {}, /KEEP/],
    ["KEEP SXR8", { stop: { symbol: "SXR8" } }, () => {}, /KEEP/],
    ["symbol mismatch", { stop: { symbol: "KO" } }, () => {}, /symbol\/conId mismatch/],
    ["resolved conId mismatch", { resolve: () => contract("AAPL", 999) }, () => {}, /resolved contract does not match/],
    ["wrong account", { stop: { account: "other" } }, () => {}, /paper account/],
    ["missing tif", { stop: { tif: "" } }, () => {}, /stop fields/],
    ["missing stop price", { stop: { auxPrice: undefined } }, () => {}, /stop fields/],
    ["noninteger stop quantity", { stop: { quantity: 1.5 } }, () => {}, /stop fields/],
    ["missing zero-fill status", { noOrderEvidence: true }, () => {}, /explicit evidence/],
    ["partially filled stop", { stop: { filled: 1 } }, () => {}, /explicit evidence/],
    ["missing history", { missingHistory: true }, () => {}, /ownership history/],
    ["unknown coverage", { coverage: { status: "unknown", gaps: [] } }, () => {}, /ownership history/],
    ["no owned position", { executions: [] }, () => {}, /no owned position/],
    ["opposite owned sign", { fill: { side: "SLD" }, positions: [{ ...contract(), position: -2 }] }, () => {}, /stop side/],
    ["quantity exceeds owned shares", { fill: { shares: 1 }, positions: [{ ...contract(), position: 1 }] }, () => {}, /exceeds the desk/],
    ["missing broker position", { positions: [] }, () => {}, /does not reconcile/],
    ["opposite broker sign", { positions: [{ ...contract(), position: -2 }] }, () => {}, /does not reconcile/],
    ["missing order", { orders: [] }, () => {}, /target order is missing/],
    ["already expired", {}, (h) => { h.value.expiresAt = new Date(Date.now() - 1).toISOString(); }, /expired/],
  ];
  for (const [name, options, prepare, reason] of cases) await t.test(name, async () => {
    const h = modifyFixture(options); prepare(h);
    await assert.rejects(h.run(h.value, h.state), reason);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []); assert.equal(h.broker.live.size, 0);
  });
});

test("modify-stop accepts the exact mark-distance boundary and fresh close ticks", async (t) => {
  for (const short of [false, true]) for (const field of [4, 9]) await t.test(`${short ? "BUY" : "SELL"}, tick ${field}`, async () => {
    const h = modifyFixture({ short, quotes: [[field, 110]] });
    h.value.order.stopPrice = 110 * (short ? 1.005 : 0.995);
    assert.equal((await h.run(h.value, h.state)).status, "ok");
  });
});

test("modify-stop uses complete intraday ownership and refuses stale, cached-only or conflicting evidence", async (t) => {
  const coverage = intradayCoverage(); coverage.target.fromInclusive = new Date(Date.now() - 40 * 86400000).toISOString();
  const covered = modifyFixture({ coverage });
  assert.equal((await covered.run(covered.value, covered.state)).status, "ok");
  for (const kind of ["missing-receipt", "stale-receipt", "execution-error", "invalid-execution-date", "cached-only", "attribution-missing", "aggregate-exceeds-position", "older-gap"]) await t.test(kind, async () => {
    const options = kind === "execution-error" ? { executionError: true } : kind === "older-gap" ? { coverage: { status: "known", gaps: [{ fromInclusive: new Date(Date.now() - 86400000).toISOString(), toExclusive: new Date(Date.now() - 86390000).toISOString() }], target: { fromInclusive: new Date(Date.now() - 172800000).toISOString(), toExclusive: new Date().toISOString() } } } : {};
    const h = modifyFixture({ ...options, onSnapshot: (session) => {
      if (kind === "missing-receipt") session.state.executionSnapshot = null;
      if (kind === "stale-receipt") session.state.executionSnapshot.completedAt = new Date(Date.now() - 180000).toISOString();
      if (kind === "invalid-execution-date") session.state.executions[0].execution.time = "invalid";
      if (kind === "cached-only") session.state.executions = [];
      if (kind === "attribution-missing") { session.state.executions[0].execution.orderRef = ""; session.state.executions[0].execution.orderId = 999; }
      if (kind === "aggregate-exceeds-position") session.state.executions.push(fill({ execId: "other-desk.1", clientId: 705, orderRef: ref("joe"), shares: 1 }));
    } });
    if (kind === "cached-only") h.state.executions = [fill()];
    await assert.rejects(h.run(h.value, h.state), /ownership|no owned position|broker reconciliation/);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
  });
});

test("modify-stop rechecks price, working status, position, ownership and expiry after fetching the mark", async (t) => {
  for (const race of ["tightened-elsewhere", "filled", "position-gone", "new-close", "expired"]) await t.test(race, async () => {
    let expired = false;
    const h = modifyFixture({ onMark: (api) => {
      const stop = h.broker.orders[0];
      if (race === "tightened-elsewhere") api.emit(events.openOrder, 21, contract(), { ...stop, totalQuantity: 2, auxPrice: 101 }, { status: "Submitted" });
      if (race === "filled") api.emit(events.orderStatus, 21, "Filled", 2, 0, 100);
      if (race === "position-gone") api.emit(events.position, ACCOUNT, contract(), 0, 100);
      if (race === "new-close") api.emit(events.execDetails, -1, contract(), fill({ execId: "closing.1", side: "SLD", shares: 1 }).execution);
      if (race === "expired") expired = true;
    } });
    await assert.rejects(h.run(h.value, h.state, { now: () => Date.now() + (expired ? 600000 : 0) }), /tighten|unfilled|reconcile|quantity|expired/);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
  });
});

test("modify-stop accepts HALT while place is refused", async () => {
  const h = modifyFixture(); const context = { getHalt: () => ({ active: true }) };
  assert.equal((await h.run(h.value, h.state, context)).status, "ok");
  const placing = harness();
  await assert.rejects(placing.run(intent(), ledger(), context), /HALT/);
  assert.deepEqual(placing.broker.placed, []);
});

test("modify-stop missing, partial, mismatched-price or errored acknowledgements persist uncertain", async (t) => {
  for (const [name, options] of [
    ["no acknowledgement", { noAck: true }], ["status without price", { noPriceAck: true }], ["price without new status", { noStatusAck: true }],
    ["partial", { partial: true }], ["bad quantity", { badQuantity: true }], ["broker error", { errorOnPlace: true }],
    ["old price", { modificationAck: { auxPrice: 95 } }], ["wrong parent", { modificationAck: { parentId: 999 } }],
    ["wrong desk", { modificationAck: { orderRef: ref("joe") } }], ["wrong quantity", { modificationAck: { totalQuantity: 3 } }],
    ["wrong placing client", { modificationAck: { clientId: 27 } }], ["wrong account", { modificationAck: { account: "other" } }],
    ["changed tif", { modificationAck: { tif: "GTC" } }], ["changed type", { modificationAck: { orderType: "LMT" } }],
  ]) await t.test(name, async () => {
    const h = modifyFixture(options);
    await assert.rejects(h.run(h.value, h.state), { code: "uncertain" });
    assert.equal(h.broker.placed.length, 1); assert.equal(h.state.placements[0].stopHistory[0].status, "uncertain");
    assert.equal(h.state.intents.get(h.value.intentId).modification.status, "uncertain"); assert.equal(h.broker.live.size, 0);
    assert.deepEqual(h.broker.cancelled, []);
  });
});

test("modify-stop recon reports the updated auxPrice and resolves only the exact same live order", async (t) => {
  for (const observed of [100, 95, 101, "absent", "other-client", "other-parent", "other-desk", "partial"]) await t.test(String(observed), async () => {
    const h = modifyFixture({ noPriceAck: true });
    await assert.rejects(h.run(h.value, h.state), { code: "uncertain" });
    h.state.intents.get(h.value.intentId).status = "uncertain";
    if (typeof observed === "number") h.broker.orders[0].auxPrice = observed;
    if (observed === "absent") h.broker.orders = [];
    if (observed === "other-client") h.broker.orders[0].clientId = 27;
    if (observed === "other-parent") h.broker.orders[0].parentId = 999;
    if (observed === "other-desk") h.broker.orders[0].orderRef = ref("joe");
    if (observed === "partial") h.broker.orders[0].filled = 1;
    const result = await h.run(intent("recon", { intentId: "j-modify-recon" }), h.state);
    if (observed === 100) {
      assert.equal(result.openOrders[0].auxPrice, 100); assert.equal(h.state.intents.get(h.value.intentId).resolution.status, "modified");
      assert.equal(h.state.placements[0].stopHistory[0].status, "submitted");
    } else assert.equal(h.state.intents.get(h.value.intentId).status, "uncertain");
  });
});

test("modify-stop blocks another intent while the same stop has an unresolved modification", async () => {
  const h = modifyFixture({ noPriceAck: true });
  await assert.rejects(h.run(h.value, h.state), { code: "uncertain" });
  h.state.intents.get(h.value.intentId).status = "uncertain";
  await assert.rejects(h.run({ ...h.value, intentId: "j-second-modify", order: { stopPrice: 101 } }, h.state), /unresolved modification/);
  assert.equal(h.broker.placed.length, 1);
});

test("HTTP modify-stop stores the result, replays once, conflicts on changed content and permits a new ID", async (t) => {
  const h = modifyFixture();
  const app = createServer({ testMode: true, listenHost: "127.0.0.1", listenPort: 0, gatewayPort: 4002, gatewayHost: "100.64.0.6", allowlist: ["127.0.0.1"], stateDir: tempDir("ops266-modify-http-"), execute: (value, state, context) => executeIntent(value, state, context, h.runtime) });
  const stored = app.ledger.load(); stored.placements = h.state.placements; app.ledger.save(stored);
  async function request(method, url, body) {
    const req = Readable.from(body ? [Buffer.from(JSON.stringify(body))] : []);
    req.method = method; req.url = url; req.socket = { remoteAddress: "127.0.0.1" };
    let status; let result;
    await app.handle(req, { writeHead(code) { status = code; }, end(value) { result = JSON.parse(value); } });
    return { status, result };
  }
  t.mock.method(console, "error", () => {});
  app.ledger.setHalt("operator stop");
  const first = await request("POST", "/v1/intents", h.value);
  const replay = await request("POST", "/v1/intents", h.value);
  assert.equal(first.status, 200); assert.equal(replay.result.idempotentReplay, true); assert.equal(h.broker.placed.length, 1);
  assert.equal((await request("POST", "/v1/intents", { ...h.value, order: { stopPrice: 101 } })).status, 409);
  const again = await request("POST", "/v1/intents", { ...h.value, intentId: "j-next-modify", order: { stopPrice: 101 } });
  assert.equal(again.status, 200); assert.equal(h.broker.placed.length, 2);
  const state = app.ledger.load();
  assert.equal(state.intents.get(h.value.intentId).status, "done"); assert.equal(state.intents.get(h.value.intentId).modification.to, 100);
  assert.deepEqual(state.placements[0].stopHistory.map((row) => [row.from, row.to, row.status]), [[95, 100, "submitted"], [100, 101, "submitted"]]);
  assert.equal((await request("GET", `/v1/intents/${h.value.intentId}`)).result.modification.to, 100);
  const denied = await request("POST", "/v1/intents", { ...h.value, intentId: "j-loose-modify", order: { stopPrice: 99 } });
  assert.equal(denied.status, 422); assert.equal(denied.result.code, "modify_stop_refused"); assert.match(denied.result.reason, /strictly tighten/);
  assert.equal(h.broker.placed.length, 2);
  h.broker.noPriceAck = true;
  const uncertain = { ...h.value, intentId: "j-uncertain-modify", order: { stopPrice: 102 } };
  assert.equal((await request("POST", "/v1/intents", uncertain)).result.status, "uncertain");
  assert.equal(app.ledger.load().intents.get(uncertain.intentId).status, "uncertain");
  assert.equal((await request("POST", "/v1/intents", uncertain)).result.idempotentReplay, true);
  assert.equal(h.broker.placed.length, 3);
  assert.equal((await request("POST", "/v1/intents", intent("recon", { intentId: "j-http-stop-recon" }))).status, 200);
  const reconciled = await request("GET", `/v1/intents/${uncertain.intentId}`);
  assert.equal(reconciled.result.status, "ok"); assert.equal(reconciled.result.resolution.status, "modified");
  assert.equal(app.ledger.load().placements[0].stopHistory[2].status, "submitted");
});

test("modify-stop refuses stale cached marks, invalid ticks and incomplete market snapshots", async (t) => {
  for (const [name, options] of [
    ["cached-only mark", { noMark: true, onSnapshot: (session) => { session.state.marks[1] = { price: 110, field: 4, currency: "USD", observedAt: new Date().toISOString() }; } }],
    ["zero mark", { quotes: [[4, 0]] }], ["non-finite mark", { quotes: [[4, Infinity]] }],
    ["snapshot not completed", { noMarkEnd: true }],
  ]) await t.test(name, async () => {
    const h = modifyFixture(options);
    await assert.rejects(h.run(h.value, h.state), /fresh last\/close mark/);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
  });
});

test("modify-stop attributes complete earlier-day history from cached fills without using their quantities", async () => {
  const known = fill({ time: new Date(Date.now() - 86400000).toISOString() });
  const history = { ...known, execution: { ...known.execution, orderRef: undefined, orderId: undefined, shares: 1 } };
  const h = modifyFixture({ history: [history], executions: [], stop: { quantity: 1 }, positions: [{ ...contract(), position: 1 }] });
  h.state.executions = [known]; h.state.placements[0].quantity = 1;
  assert.equal((await h.run(h.value, h.state)).status, "ok");
  assert.equal(h.broker.placed[0].order.totalQuantity, 1); assert.equal(h.state.deskPositions[0].quantity, 1);
});

test("modify-stop fails closed on reservation failure and retains uncertainty on post-send persistence failure", async () => {
  const before = modifyFixture(); let saves = 0;
  await assert.rejects(before.run(before.value, before.state, { saveState: () => { if (++saves === 1) throw new Error("reservation save failed"); } }), /reservation save failed/);
  assert.deepEqual(before.broker.placed, []); assert.equal(before.state.placements[0].stopHistory[0].status, "rejected");
  const after = modifyFixture(); saves = 0;
  await assert.rejects(after.run(after.value, after.state, { saveState: () => { if (++saves === 2) throw new Error("ack save failed"); } }), { code: "uncertain" });
  assert.equal(after.broker.placed.length, 1); assert.equal(after.state.placements[0].stopHistory[0].status, "uncertain");
});

test("HTTP modify-stop validation explains missing selector, extra order fields and expiry", async (t) => {
  t.mock.method(console, "error", () => {});
  const h = modifyFixture();
  const app = createServer({ testMode: true, listenHost: "127.0.0.1", listenPort: 0, gatewayPort: 4002, gatewayHost: "100.64.0.6", allowlist: ["127.0.0.1"], stateDir: tempDir("ops266-stop-validation-"), execute: () => assert.fail("invalid intent reached executor") });
  for (const [body, reason] of [
    [{ ...h.value, orderId: undefined }, /exactly one/],
    [{ ...h.value, order: { stopPrice: 100, quantity: 3 } }, /unsupported field/],
    [{ ...h.value, expiresAt: new Date(Date.now() - 1000).toISOString() }, /expired/],
  ]) {
    const req = Readable.from([Buffer.from(JSON.stringify(body))]);
    req.method = "POST"; req.url = "/v1/intents"; req.socket = { remoteAddress: "127.0.0.1" };
    let result; let status;
    await app.handle(req, { writeHead(code) { status = code; }, end(value) { result = JSON.parse(value); } });
    assert.equal(status, 400); assert.equal(result.code, "modify_stop_refused"); assert.match(result.reason, reason);
  }
});

test('capture OFF reconciliation and placement save no capture-only executor state or ledger fields', async () => {
  for (const action of ['recon', 'place']) {
    const h = harness(); h.config.resultsCaptureEnabled = false;
    const root = tempDir('joed20-capture-off-');
    const store = openLedger(root), state = store.load();
    // Also remove prior additive capture metadata when capture is switched off.
    Object.assign(state, { resultsFx: {}, resultsHistoryCoverage: null, resultsFxSampler: {} });
    await h.run(intent(action), state, { saveState: store.save });
    const disk = JSON.parse(readFileSync(path.join(root, 'ledger.json'), 'utf8'));
    for (const value of [state, disk]) {
      for (const key of ['resultsFx', 'resultsHistoryCoverage', 'resultsFxSampler']) assert.equal(Object.hasOwn(value, key), false, key);
      assert.equal(Object.hasOwn(value.ownershipSnapshot, 'observedAt'), false);
    }
    const allKeys = JSON.stringify(disk);
    for (const key of ['resultsFx', 'resultsHistoryCoverage', 'resultsFxSampler', 'positionsObservedAt']) assert.equal(allKeys.includes(`"${key}"`), false, key);
  }
});

// A one-shot directory fault leaves the real ledger visible and makes any
// mistaken recovery save succeed. Inspect both disk and live runner state.
function publishedSaveFault(t, store, when) {
  const directories = new Set(), open = fs.openSync, close = fs.closeSync, sync = fs.fsyncSync;
  let fired = 0, publishedBody, failure;
  t.mock.method(fs, "openSync", (file, flags, ...args) => {
    const fd = open(file, flags, ...args);
    if (file === store.root && (flags & fs.constants.O_DIRECTORY)) directories.add(fd);
    return fd;
  });
  t.mock.method(fs, "closeSync", fd => { directories.delete(fd); return close(fd); });
  t.mock.method(fs, "fsyncSync", fd => {
    if (!fired && directories.has(fd) && when()) {
      fired++;
      publishedBody = readFileSync(store.statePath, "utf8");
      failure = Object.assign(new Error("synthetic directory fsync failure"), { code: "EIO" });
      throw failure;
    }
    return sync(fd);
  });
  syncBuiltinESMExports();
  t.after(() => { t.mock.restoreAll(); syncBuiltinESMExports(); });
  return { get fired() { return fired; }, get body() { return publishedBody; }, get error() { return failure; } };
}

for (const action of ["place", "modify-stop", "cancel", "flatten"]) {
  for (const phase of ["reservation", "acknowledgement"]) test(`real runner publication: ${action} / ${phase} never saves a failure over visible state`, async t => {
    t.mock.method(console, "error", () => {});
    const h = action === "modify-stop" ? modifyFixture() : harness({
      ...(action === "place" ? {} : { history: [fill()], executions: [fill()], positions: [{ ...contract(), position: 2 }], orders: [order({ action: "SELL", orderType: "STP" })] }),
    });
    const value = h.value || intent(action, action === "cancel" ? { orderId: 30 } : {});
    const root = tempDir("joed43-runner-publication-");
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const app = createServer({ testMode: true, listenHost: "127.0.0.1", listenPort: 0,
      allowlist: ["127.0.0.1"], stateDir: root, mailboxSocket: "", beforePrune() {},
      execute: (value, state, context) => executeIntent(value, state, context, h.runtime) });
    t.after(() => app.close().catch(() => {}));
    const store = app.ledger, state = store.load();
    if (h.state) state.placements = h.state.placements;
    store.save(state);
    const effects = () => h.broker.placed.length + h.broker.cancelled.length;
    const faults = publishedSaveFault(t, store, () => {
      const disk = JSON.parse(readFileSync(store.statePath));
      if (phase === "acknowledgement") return action === "place" ? disk.placements.some(row => row.status === "submitted") : effects() > 0;
      if (action === "place") return disk.placements.some(row => row.status === "reserved");
      return !!disk.intents[value.intentId]?.brokerPlan;
    });
    async function post() {
      const req = Readable.from([Buffer.from(JSON.stringify(value))]);
      Object.assign(req, { method: "POST", url: "/v1/intents", socket: { remoteAddress: "127.0.0.1" } });
      let status, body;
      await app.handle(req, { writeHead(code) { status = code; }, end(raw) { body = JSON.parse(raw); } });
      return { status, body };
    }
    const first = await post();
    assert.equal(faults.fired, 1, "the real intermediate save must hit the directory fault");
    if (phase === "acknowledgement") {
      assert.equal(first.status, 409);
      assert.equal(first.body.status, "uncertain");
      assert.equal(first.body.code, "uncertain");
      if (action === "place") assert.deepEqual(first.body.bracket, bracketIds);
      if (action === "flatten") assert.equal(first.body.flattened, undefined, "only the cancellation has been sent");
    } else assert.equal(first.status, 500);
    assert.equal(faults.error.code, "EIO", "publication error must retain its type");
    assert.equal(readFileSync(store.statePath, "utf8"), faults.body, "no catch may re-save the published body as failed");
    const disk = JSON.parse(faults.body);
    assert.equal(disk.intents[value.intentId].status, "claimed");
    const count = effects();
    if (phase === "reservation") assert.equal(count, 0, "reservation durability uncertainty must fail closed");
    else assert.ok(count > 0);
    const replay = await post();
    assert.equal(replay.status, 409);
    assert.equal(replay.body.idempotentReplay, true);
    assert.equal(effects(), count);
    assert.equal(readFileSync(store.statePath, "utf8"), faults.body);
    assert.equal(h.broker.live.size, 0);
  });
}

test("real runner publication: flatten preserves the error from a closing plan after cancellation", async t => {
  const h = harness({ history: [fill()], executions: [fill()], positions: [{ ...contract(), position: 2 }], orders: [order({ action: "SELL", orderType: "STP" })] });
  const root = tempDir("joed43-closing-plan-");
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const store = openLedger(root), state = store.load(), value = intent("flatten");
  state.intents.set(value.intentId, { action: "flatten", status: "claimed", claimedAt: new Date().toISOString() });
  store.save(state);
  const faults = publishedSaveFault(t, store, () => h.broker.cancelled.length > 0 && h.broker.placed.length === 0);
  await assert.rejects(h.run(value, state, { saveState: store.save }), error => {
    assert.equal(error, faults.error, "broker uncertainty wrappers must preserve a published ledger error");
    assert.equal(error.published, true);
    assert.equal(error.code, "EIO");
    return true;
  });
  assert.equal(faults.fired, 1);
  assert.equal(readFileSync(store.statePath, "utf8"), faults.body);
  assert.equal(h.broker.cancelled.length, 1);
  assert.equal(h.broker.placed.length, 0);
  assert.equal(h.broker.live.size, 0);
});

test("real runner publication: legacy recon replay propagates a published attribution save", async t => {
  const foreign = { contract: contract("AMD", 2), execution: fill({ execId: "legacy-replay-foreign.01", clientId: 28, orderRef: "" }).execution };
  const h = harness({ onSnapshot(session) { if (session.api.clientId === 28) session.state.executions.push(foreign); } });
  const root = tempDir("joed43-legacy-replay-");
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const store = openLedger(root), state = store.load();
  state.intents.set("pending-legacy-cancel", { action: "cancel", status: "uncertain", claimedAt: new Date().toISOString(),
    brokerPlan: { cancellationTargets: [{ clientId: 28, orderId: 30, quantity: 2 }] } });
  store.save(state);
  const faults = publishedSaveFault(t, store, () => JSON.parse(readFileSync(store.statePath)).foreignAlerts?.length > 0);
  await assert.rejects(h.run(intent("recon"), state, { saveState: store.save, alertForeign() {} }), error => error === faults.error && error.published === true);
  assert.equal(faults.fired, 1);
  assert.equal(readFileSync(store.statePath, "utf8"), faults.body);
  assert.deepEqual(state.foreignAlerts, JSON.parse(faults.body).foreignAlerts);
  assert.equal(h.broker.live.size, 0);
});


function stpLimitIntent(short = false) {
  return intent("place", { order: { symbol: "AAPL", side: short ? "SELL" : "BUY", quantity: 2, entryType: "STP_LMT", triggerPrice: 100, limitPrice: short ? 99 : 101, stopPrice: short ? 101 : 99, currency: "USD" } });
}

test("STP-LMT BUY/SELL parents preserve protective children, ledger fields and attribution", async (t) => {
  for (const short of [false, true]) await t.test(short ? "SELL" : "BUY", async () => {
    const h = harness({ positions: keptPositions() }), state = ledger(), value = stpLimitIntent(short);
    const result = await h.run(value, state);
    assert.equal(result.status, "ok");
    const [parent, child] = h.broker.placed;
    assert.equal(parent.order.orderType, "STP LMT"); assert.equal(parent.order.auxPrice, 100);
    assert.equal(parent.order.lmtPrice, short ? 99 : 101); assert.equal(parent.order.action, short ? "SELL" : "BUY");
    assert.equal(parent.order.transmit, false);
    assert.equal(child.order.orderType, "STP"); assert.equal(child.order.auxPrice, short ? 101 : 99);
    assert.equal(child.order.parentId, parent.id); assert.equal(child.order.action, short ? "BUY" : "SELL"); assert.equal(child.order.transmit, true);
    for (const leg of [parent, child]) { assert.equal(leg.contract.symbol, "AAPL"); assert.equal(leg.order.account, ACCOUNT); assert.equal(leg.order.orderRef, value.orderRef); }
    assert.equal(state.placements[0].entryType, "STP_LMT"); assert.equal(state.placements[0].triggerPrice, 100);
    assert.equal(state.placements[0].limitPrice, short ? 99 : 101); assert.equal(state.placements[0].riskEur, 3.68);
    assert.deepEqual(h.broker.positions, keptPositions()); assert.deepEqual(h.broker.cancelled, []);
  });
});

test("filled STP-LMT parent with working child reconciles and attributes to its desk", async (t) => {
  for (const short of [false, true]) await t.test(short ? "SELL" : "BUY", async () => {
    const h = harness(), state = ledger(), value = stpLimitIntent(short);
    await h.run(value, state);
    const [parent, child] = h.broker.placed;
    state.placements[0].status = "uncertain";
    state.intents.set(value.intentId, { action: "place", desk: "j", status: "uncertain", orderRef: value.orderRef, claimedAt: new Date().toISOString(), result: { status: "uncertain" } });
    h.broker.executions = [fill({ orderId: parent.id, side: short ? "SLD" : "BOT", price: short ? 99.5 : 100.5 })];
    h.broker.positions = [{ ...contract(), position: short ? -2 : 2 }];
    h.broker.orders = [order({ ...child.order, orderId: child.id, clientId: child.clientId, quantity: 2 })];
    const result = await h.run(intent("recon"), state);
    assert.equal(result.resolutions[value.intentId].status, "filled"); assert.equal(state.placements[0].status, "filled");
    assert.equal(result.openOrders[0].orderType, "STP"); assert.equal(result.openOrders[0].desk, "j");
    assert.equal(result.deskPositions[0].quantity, short ? -2 : 2); assert.equal(result.executions[0].desk, "j");
    assert.equal(h.broker.placed.length, 2); assert.deepEqual(h.broker.cancelled, []);
  });
});

test("unfilled STP-LMT bracket remains cancellable with no ownership history or KEEP effects", async (t) => {
  for (const short of [false, true]) await t.test(short ? "SELL" : "BUY", async () => {
    const h = harness({ positions: keptPositions() }), state = ledger(), value = stpLimitIntent(short);
    await h.run(value, state);
    h.broker.orders = h.broker.placed.map((leg) => order({ ...leg.order, orderId: leg.id, clientId: leg.clientId, quantity: 2 }));
    const result = await executeIntent(intent("cancel", { orderRef: value.orderRef }), state, {}, { ...h.runtime, readHistory: () => assert.fail("own unfilled cancellation needs no history") });
    assert.equal(result.status, "ok"); assert.deepEqual(h.broker.cancelled, [100, 101]);
    assert.equal(h.broker.placed.length, 2); assert.deepEqual(h.broker.positions, keptPositions());
  });
});

test("STP-LMT refuses every non-paper port at the broker side-effect boundary", () => {
  const script = `
    import { placeProtectiveBracket } from "./ib.mjs";
    let called = false;
    const session = { state: { nextId: 1 }, api: { placeOrder() { called = true; } } };
    try { await placeProtectiveBracket(session, { order: { entryType: "STP_LMT" } }, {}); throw new Error("unexpected acceptance"); }
    catch (error) { if (error.message !== "runner refuses any non-paper port" || called) throw error; }
  `;
  for (const port of [4001, 4003, 0, -1, "invalid"]) {
    const child = spawnSync(process.execPath, ["--input-type=module", "-e", script], { cwd: new URL(".", import.meta.url), encoding: "utf8", env: { ...process.env, IB_DESK_GATEWAY_PORT: String(port) } });
    assert.equal(child.status, 0, child.stderr);
  }
});

test("breakeven accepts exact numeric stops and server-selected stops for long and short brackets", async (t) => {
  for (const short of [false, true]) for (const auto of [false, true]) await t.test(`${short ? "BUY" : "SELL"} stop, auto=${auto}`, async () => {
    const h = modifyFixture({ short, mark: short ? 99.8 : 100.2 });
    h.value.order = auto ? { breakeven: true } : { stopPrice: 100 };
    const saves = [];
    const result = await h.run(h.value, h.state, { saveState: (state) => saves.push(structuredClone(state)), getHalt: () => ({ active: true }) });
    assert.equal(result.modification.to, 100); assert.equal(h.broker.placed[0].order.auxPrice, 100);
    assert.equal(result.modification.breakeven.averageEntryFillPrice, 100);
    assert.equal(result.modification.breakeven.tickSize, 0.01);
    assert.deepEqual(result.modification.breakeven.execIds, ["fill.1"]);
    assert.equal(saves[0].placements[0].stopHistory[0].breakeven.normalizedPrice, 100);
    assert.equal(h.state.placements[0].currentStopPrice, 100); assert.deepEqual(h.broker.cancelled, []);
  });
});

test("breakeven derives the weighted average of corrected parent fills and normalizes to contract ticks", async (t) => {
  for (const short of [false, true]) for (const minTick of [0.01, 0.05]) await t.test(`${short ? "short" : "long"}, tick=${minTick}`, async () => {
    const rows = [fill({ execId: "first.1", shares: 1, price: 90, side: short ? "SLD" : "BOT" }), fill({ execId: "first.2", shares: 1, price: 100.012, side: short ? "SLD" : "BOT" }), fill({ execId: "second.1", shares: 1, price: 100.022, side: short ? "SLD" : "BOT" })];
    const h = modifyFixture({ short, minTick, executions: rows, mark: short ? 99.8 : 100.2 });
    h.value.order = { breakeven: true };
    const result = await h.run(h.value, h.state);
    assert.ok(Math.abs(result.modification.breakeven.averageEntryFillPrice - 100.017) < 1e-9);
    assert.equal(result.modification.to, minTick === 0.01 ? 100.02 : 100);
    assert.deepEqual(result.modification.breakeven.execIds, ["first.2", "second.1"]);
  });
});

test("breakeven refuses unsafe prices, missing fills, missing ticks and quotes for BUY and SELL", async (t) => {
  for (const short of [false, true]) {
    const options = { short, mark: short ? 99.8 : 100.2 };
    const cases = [
      ["marketable equal mark", { mark: 100 }, () => {}],
      ["marketable beyond mark", { mark: short ? 100.1 : 99.9 }, () => {}],
      ["already at breakeven", { stop: { auxPrice: 100 } }, () => {}],
      ["looser than current", { stop: { auxPrice: short ? 99 : 101 } }, () => {}],
      ["past breakeven inside distance", {}, (h) => { h.value.order = { stopPrice: short ? 99.9 : 100.1 }; }],
      ["near breakeven is not exact", {}, (h) => { h.value.order = { stopPrice: short ? 100.000001 : 99.999999 }; }],
      ["missing quote", { noMark: true }, () => {}],
      ["bid/ask only", { quotes: [[1, 99.8], [2, 100.2]] }, () => {}],
      ["missing authoritative fills", { executions: [] }, (h) => { h.state.executions = [fill({ side: short ? "SLD" : "BOT" })]; }],
      ["other parent's fill", { fill: { orderId: 99 } }, () => {}],
      ["fill lacks parent ID", { fill: { orderId: undefined } }, () => {}],
      ["missing fill price", { fill: { price: undefined } }, () => {}],
      ["invalid fill price", { fill: { price: 0 } }, () => {}],
      ["partial parent fill", { fill: { shares: 1 }, positions: [{ ...contract(), position: short ? -1 : 1 }] }, () => {}],
      ["excess parent fills", { fill: { shares: 3 }, positions: [{ ...contract(), position: short ? -3 : 3 }] }, () => {}],
      ["missing contract tick", { minTick: undefined }, () => {}],
      ["zero contract tick", { minTick: 0 }, () => {}],
      ["invalid contract tick", { minTick: NaN }, () => {}],
      ["missing history", { missingHistory: true }, () => {}],
      ["other desk", { stop: { orderRef: ref("joe") } }, () => {}],
      ["KEEP", { stop: { symbol: "TSLA" } }, () => {}],
    ];
    for (const [label, overrides, prepare] of cases) await t.test(`${short ? "BUY" : "SELL"}: ${label}`, async () => {
      const h = modifyFixture({ ...options, ...overrides }); h.value.order = { breakeven: true }; prepare(h);
      await assert.rejects(h.run(h.value, h.state), (error) => { assert.equal(error.publicCode, "modify_stop_refused"); assert.doesNotMatch(error.publicReason, /100\.2|99\.8/); return true; });
      assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []); assert.equal(h.broker.live.size, 0);
    });
  }
});

test("breakeven is revalidated after quotes and immediately after the durable plan", async (t) => {
  for (const short of [false, true]) for (const phase of ["quote", "plan"]) await t.test(`${short ? "BUY" : "SELL"}: ${phase}`, async () => {
    const h = modifyFixture({ short, mark: short ? 99.8 : 100.2 }); h.value.order = { breakeven: true };
    const change = (session) => { session.state.marks[1].price = 100; };
    let activeSession;
    if (phase === "quote") h.broker.onMark = () => { activeSession.state.executions[0].execution.price = short ? 99 : 101; };
    h.broker.onSnapshot = (session) => { activeSession = session; };
    await assert.rejects(h.run(h.value, h.state, { saveState: () => { if (phase === "plan") change(activeSession); } }), /non-marketable/);
    assert.deepEqual(h.broker.placed, []); assert.deepEqual(h.broker.cancelled, []);
  });
});


test("breakeven restores historical parent identity from cache while using authoritative corrected prices", async (t) => {
  for (const short of [false, true]) for (const mode of ["valid", "missing-price", "conflicting-parent"]) await t.test(`${short ? "short" : "long"}: ${mode}`, async () => {
    const time = new Date(Date.now() - 86400000).toISOString(), orderRef = ref("j", "historic", Date.now() - 86400000);
    const historical = fill({ execId: "historic.2", orderId: undefined, orderRef: undefined, time, side: short ? "SLD" : "BOT", price: mode === "missing-price" ? undefined : 100.2 });
    const h = modifyFixture({ short, executions: [], history: [historical], stop: { orderRef }, mark: short ? 100 : 100.4 });
    h.state.placements[0].orderRef = orderRef;
    h.state.executions = [fill({ execId: "historic.1", orderRef, time, side: short ? "SLD" : "BOT", price: 999 })];
    if (mode === "conflicting-parent") h.state.executions.push(fill({ execId: "historic.2", orderId: 99, orderRef, time, side: short ? "SLD" : "BOT", price: 999 }));
    h.value.order = { breakeven: true };
    if (mode === "valid") {
      const result = await h.run(h.value, h.state);
      assert.equal(result.modification.to, 100.2); assert.deepEqual(result.modification.breakeven.execIds, ["historic.2"]);
    } else {
      await assert.rejects(h.run(h.value, h.state), /parent fill evidence/);
      assert.deepEqual(h.broker.placed, []);
    }
    assert.deepEqual(h.broker.cancelled, []);
  });
});

test("STP-LMT rechecks HALT and expiry between parent and protective child", async (t) => {
  for (const short of [false, true]) for (const guard of ["halt", "expiry"]) await t.test(`${short ? "SELL" : "BUY"}: ${guard}`, async () => {
    const h = harness(), state = ledger(); let sent = false;
    h.broker.afterPlace = () => { sent = true; };
    await assert.rejects(h.run(stpLimitIntent(short), state, { getHalt: () => ({ active: guard === "halt" && sent }), now: () => Date.now() + (guard === "expiry" && sent ? 600000 : 0) }), { code: "uncertain" });
    assert.equal(h.broker.placed.length, 1); assert.equal(h.broker.placed[0].order.orderType, "STP LMT");
    assert.equal(state.placements[0].status, "uncertain"); assert.deepEqual(h.broker.cancelled, []);
  });
});

test("HTTP breakeven replay preserves one stop modification and conflicts with a numeric replacement", async (t) => {
  const h = modifyFixture({ mark: 100.2 });
  h.value.order = { breakeven: true };
  const app = createServer({ testMode: true, listenHost: "127.0.0.1", listenPort: 0, gatewayPort: 4002, gatewayHost: "100.64.0.6", allowlist: ["127.0.0.1"], stateDir: tempDir("ops441-breakeven-http-"), execute: (value, state, context) => executeIntent(value, state, context, h.runtime) });
  const stored = app.ledger.load(); stored.placements = h.state.placements; app.ledger.save(stored);
  const request = async (body) => {
    const req = Readable.from([Buffer.from(JSON.stringify(body))]); req.method = "POST"; req.url = "/v1/intents"; req.socket = { remoteAddress: "127.0.0.1" };
    let status, result;
    await app.handle(req, { writeHead(code) { status = code; }, end(value) { result = JSON.parse(value); } });
    return { status, result };
  };
  t.mock.method(console, "error", () => {});
  const first = await request(h.value), replay = await request(h.value);
  assert.equal(first.status, 200); assert.equal(first.result.modification.to, 100);
  assert.equal(replay.result.idempotentReplay, true); assert.equal(h.broker.placed.length, 1);
  assert.equal((await request({ ...h.value, order: { stopPrice: 100 } })).status, 409);
  assert.equal(app.ledger.load().placements[0].stopHistory[0].breakeven.averageEntryFillPrice, 100);
  assert.deepEqual(h.broker.cancelled, []);
});
