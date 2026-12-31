import "../../tests/paper-desk-account-fixture.mjs";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  ACCOUNT,
  DESKS,
  LIMITS,
  activeHalt,
  activityAttribution,
  belongsToDesk,
  brakeUsage,
  evaluatePlacement,
  executionTimeMs,
  loadBrakeOverrides,
  newYorkDay,
  mergeExecutions,
  ownedPositions,
  ownershipSinceFlat,
  parseIntent,
  placementBudget,
  thesisKey,
} from "./policy.mjs";

function valid(overrides = {}) {
  const now = Date.now();
  return {
    schema: "barta.paper-desk-intent.v2",
    intentId: "j-20261005-001",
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

// EUR 25 risk and the 0.5% stop end every parsed order near EUR 5000, so only an
// intent with a closer stop than parseIntent admits reaches the notional cap.
const tooLarge = () => ({ ...parseIntent(valid()), order: { ...valid().order, quantity: 200, stopPrice: 99.9 } });

const emptySnapshot = { positions: [], openOrders: [] };
const emptyState = () => ({ initializedAt: new Date(Date.now() - 48 * 60 * 60_000).toISOString(), placements: [] });

test("accepts a bounded protective paper bracket", () => {
  const intent = parseIntent(valid());
  assert.deepEqual(placementBudget(intent.order, 0.9), { riskEur: 1.84, notionalEur: 183.6 });
  assert.equal(evaluatePlacement(intent, emptySnapshot, emptyState(), { stockType: "COMMON", usdToEur: 0.9 }).riskEur, 1.84);
});

test("desk identity normalizes any case without changing date or thesis", () => {
  for (const desk of ["J", "J2", "J3", "J4", "J5", "JoE", "JoEl"]) {
    const parsed = parseIntent(valid({ desk, orderRef: `${desk}|261006|S1-AVGO` }));
    assert.equal(parsed.desk, desk.toLowerCase());
    assert.equal(parsed.orderRef, `${desk.toLowerCase()}|261006|S1-AVGO`);
    assert.ok(parseIntent(valid({ desk })).orderRef.startsWith(`${desk.toLowerCase()}|`));
  }
  assert.equal(parseIntent(valid({ desk: "J", orderRef: "j|261006|S1-AVGO" })).orderRef, "j|261006|S1-AVGO");
  assert.equal(parseIntent(valid({ desk: "j", orderRef: "J|261006|S1-AVGO" })).desk, "j");
  assert.throws(() => parseIntent(valid({ desk: "UNKNOWN" })), /not authorized/);
  assert.throws(() => parseIntent(valid({ orderRef: "UNKNOWN|261006|S1-AVGO" })), /invalid/);
  assert.throws(() => parseIntent(valid({ orderRef: "JOE|261006|S1-AVGO" })), /another desk/);
  assert.equal(thesisKey("J|261006|S1-AVGO"), "j|S1-AVGO");
  assert.notEqual(thesisKey("J|261006|S1-AVGO"), thesisKey("j|261006|s1-avgo"));
});

test("legacy client 229 tags remain case-insensitive hints without granting executor ownership", () => {
  for (const prefix of ["J", "j"]) {
    const orderRef = `${prefix}|261006|synthetic`;
    assert.equal(parseIntent(valid({ desk: "j", orderRef })).orderRef, "j|261006|synthetic");
    for (const time of ["2026-10-06T13:40:46Z", "2026-10-06T13:40:47Z", "2026-10-20T13:40:47Z"]) {
      const row = { execution: { clientId: 229, time, orderRef } };
      const result = activityAttribution(row, { ownership: { j: [229] }, executorClientId: 705 });
      assert.equal(result.desk, null);
      assert.equal(result.suggestedDesk, "j");
      assert.equal(result.needsAttribution, true);
      assert.equal(belongsToDesk(row, "j", [229], 705), false);
      assert.equal(belongsToDesk(row, "joe", [229], 705), false);
    }
  }
});

test("uppercase broker tags preserve desk and client ownership boundaries", () => {
  for (const clientId of [700, 705]) {
    const row = { clientId, orderRef: "J|261006|S1-AVGO" };
    assert.equal(belongsToDesk(row, "j", [702], 705), true);
    assert.equal(belongsToDesk(row, "joe", [702], 705), false);
    assert.equal(belongsToDesk({ ...row, orderRef: "UNKNOWN|261006|S1-AVGO" }, "j", [702], 705), false);
  }
  assert.equal(belongsToDesk({ clientId: 999, orderRef: "J|261006|S1-AVGO" }, "j", [702], 705), false);
  assert.equal(belongsToDesk({ clientId: 702, orderRef: "J|261006|S1-AVGO" }, "j", [702], 705), false);
  assert.equal(belongsToDesk({ clientId: 702, orderRef: "UNKNOWN|261006|S1-AVGO" }, "unknown", [702], 705), false);
  assert.equal(belongsToDesk({ clientId: 702 }, "unknown", [702], 705), false);
});

test("j2, j3 and j4 receive independent daily and concurrent brakes", () => {
  const opts = { stockType: "COMMON", usdToEur: 0.9 };
  for (const desk of ["j2", "j3", "j4"]) {
    const parsed = parseIntent(valid({ desk: desk.toUpperCase() }));
    const state = { ...emptyState(), placements: [1, 2].map(() => ({ desk, day: newYorkDay(), riskEur: 1, status: "submitted" })) };
    assert.throws(() => evaluatePlacement(parsed, emptySnapshot, state, opts), /daily new-order/);
    assert.equal(brakeUsage(state).perDesk[desk].newToday, 2);
    assert.equal(evaluatePlacement(parseIntent(valid()), emptySnapshot, state, opts).riskEur, 1.84);
    const deskPositions = ["MSFT", "NVDA", "META"].map((symbol) => ({ desk, symbol, quantity: 1 }));
    assert.throws(() => evaluatePlacement(parsed, { ...emptySnapshot, deskPositions }, emptyState(), opts), /desk concurrent/);
  }
});

test("KEEP, stale, live-like, and weak-stop intents fail closed", () => {
  assert.throws(() => parseIntent(valid({ order: { ...valid().order, symbol: "TSLA" } })), /KEEP/);
  assert.throws(() => parseIntent(valid({ order: { ...valid().order, symbol: "SXR8" } })), /KEEP/);
  assert.throws(() => parseIntent(valid({ order: { ...valid().order, currency: "EUR" } })), /only USD/);
  assert.throws(() => parseIntent(valid({ order: { ...valid().order, stopPrice: 99.75 } })), /at least 0.5%/);
  assert.throws(() => parseIntent(valid({ expiresAt: new Date(Date.now() - 1_000).toISOString() })), /expired/);
  assert.throws(() => parseIntent(valid({ schema: "barta.paper-desk-intent.v1" })), /schema must be/);
});

test("optional symbol is bounded to flatten/cancel and cannot select KEEP", () => {
  for (const action of ["flatten", "cancel"]) {
    const request = valid({ action, order: undefined, ...(action === "cancel" ? { orderId: 30 } : {}) });
    assert.equal(parseIntent({ ...request, symbol: "KO" }).symbol, "KO");
    assert.equal(parseIntent(request).symbol, undefined);
    for (const symbol of ["TSLA", "SXR8", "ko", "", "bad/symbol"]) assert.throws(() => parseIntent({ ...request, symbol }), /KEEP|invalid/);
  }
  for (const action of ["place", "recon"]) assert.throws(() => parseIntent(valid({ action, order: action === "place" ? valid().order : undefined, symbol: "KO" })), /symbol is allowed only/);
});

test("host-side Stage-0 brakes reject HALT, ETF, risk, notional, daily and concurrent overflow", () => {
  const intent = parseIntent(valid());
  assert.throws(() => evaluatePlacement(intent, emptySnapshot, { initializedAt: new Date().toISOString(), placements: [] }, { stockType: "COMMON", usdToEur: 0.9, blockOnInitDay: true }), /initialization day/);
  assert.throws(() => evaluatePlacement(intent, emptySnapshot, emptyState(), { halt: true, stockType: "COMMON", usdToEur: 0.9 }), /HALT/);
  assert.throws(() => evaluatePlacement(intent, emptySnapshot, emptyState(), { stockType: "ETF", usdToEur: 0.9 }), /non-ETF/);
  const highRisk = parseIntent(valid({ order: { ...valid().order, quantity: 30 } }));
  assert.throws(() => evaluatePlacement(highRisk, emptySnapshot, emptyState(), { stockType: "COMMON", usdToEur: 0.9 }), /per-name risk|notional/);
  assert.throws(() => evaluatePlacement(tooLarge(), emptySnapshot, emptyState(), { stockType: "COMMON", usdToEur: 0.9 }), /notional/);
  const day = newYorkDay();
  const placements = [
    { day, desk: "j", riskEur: 20, status: "submitted" },
    { day, desk: "j", riskEur: 20, status: "submitted" },
  ];
  assert.throws(() => evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements }, { stockType: "COMMON", usdToEur: 0.9 }), /daily new-order/);
  const nearDailyCap = [{ day, riskEur: 49, status: "submitted" }];
  assert.throws(() => evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: nearDailyCap }, { stockType: "COMMON", usdToEur: 0.9 }), /daily risk/);
  const crowded = {
    positions: [
      { symbol: "MSFT", position: 1 },
      { symbol: "NVDA", position: 1 },
      { symbol: "META", position: 1 },
      { symbol: "SXR8", position: 1401 },
    ],
    openOrders: [],
    deskPositions: ["MSFT", "NVDA", "META"].map((symbol) => ({ desk: "j", symbol, quantity: 1 })),
  };
  assert.throws(() => evaluatePlacement(intent, crowded, emptyState(), { stockType: "COMMON", usdToEur: 0.9 }), /concurrent-name/);
  const piled = { positions: [{ symbol: "AAPL", position: 1 }], openOrders: [] };
  assert.throws(() => evaluatePlacement(intent, piled, emptyState(), { stockType: "ADR", usdToEur: 0.9 }), /piling/);
  const rejectedOnly = [
    { day, riskEur: 25, status: "rejected" },
    { day, riskEur: 25, status: "rejected" },
  ];
  assert.equal(
    evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: rejectedOnly }, { stockType: "COMMON", usdToEur: 0.9 }).riskEur,
    1.84,
  );
});

test("OPS-816 every refusal names its rule and numbers, and no other data", () => {
  const day = newYorkDay();
  const order = (change) => valid({ order: { ...valid().order, ...change } });
  const at = (snapshot = {}, state = {}, options = {}, change = {}) => () => evaluatePlacement(parseIntent(order(change)), { ...emptySnapshot, ...snapshot }, { ...emptyState(), ...state }, { stockType: "COMMON", usdToEur: 0.9, ...options });
  const placed = (count, desk, riskEur) => ({ placements: Array(count).fill({ day, desk, riskEur, status: "submitted" }) });
  const ref = parseIntent(valid()).orderRef;
  // OPS-816: SELL STP_LMT 18 x 60.87 at 0.9205 was refused with the generic text only.
  const incident = { side: "SELL", quantity: 18, entryType: "STP_LMT", triggerPrice: 60.87, limitPrice: 60.8, stopPrice: 61.3 };
  const cases = [
    ["side", {}, () => parseIntent(order({ side: "HOLD" }))],
    ["quantity", { quantity: 1.5 }, () => parseIntent(order({ quantity: 1.5 }))],
    ["quantity", {}, () => parseIntent(order({ quantity: { note: "not a number" } }))],
    ["trigger_side", { triggerPrice: 101, limitPrice: 100 }, () => parseIntent(order({ entryType: "STP_LMT", triggerPrice: 101 }))],
    ["stop_side", { stopPrice: 101, entryPrice: 100 }, () => parseIntent(order({ stopPrice: 101 }))],
    ["stop_side", { stopPrice: 60, entryPrice: 60.87 }, () => parseIntent(order({ ...incident, stopPrice: 60 }))],
    ["min_stop_fraction", { value: 0.004, limit: 0.005 }, () => parseIntent(order({ stopPrice: 99.6 }))],
    ["fx_rate", {}, at({}, {}, { usdToEur: undefined })],
    ["halt", {}, at({}, {}, { halt: true })],
    ["contract_type", {}, at({}, {}, { stockType: "ETF" })],
    ["per_name_risk_eur", { value: 27.55, limit: 25, quantity: 30 }, at({}, {}, {}, { quantity: 30 })],
    ["notional_eur", { value: 18360, limit: 15000, quantity: 200 }, () => evaluatePlacement(tooLarge(), emptySnapshot, emptyState(), { stockType: "COMMON", usdToEur: 0.9 })],
    ["init_day", {}, at({}, { initializedAt: new Date().toISOString() }, { blockOnInitDay: true })],
    ["new_per_day", { value: 2, limit: 2 }, at({}, placed(2, "j", 1))],
    ["desk_daily_risk_eur", { value: 50.84, limit: 50, quantity: 2 }, at({}, placed(1, "j", 49))],
    ["fleet_daily_risk_eur", { value: 50.84, limit: 50, quantity: 2 }, at({}, placed(1, "joe", 49))],
    ["piling", {}, at({ positions: [{ symbol: "AAPL", position: 1 }] })],
    ["desk_concurrent", { value: 3, limit: 3 }, at({ deskPositions: ["MSFT", "NVDA", "META"].map((symbol) => ({ desk: "j", symbol, quantity: 1 })) })],
    ["fleet_concurrent", { value: 6, limit: 6 }, at({ positions: ["A", "B", "C", "D", "E", "F"].map((symbol) => ({ symbol, position: 1 })) })],
    ["thesis_unresolved", {}, at({}, { intents: new Map([["j-other-intent", { orderRef: ref, status: "uncertain" }]]) })],
  ];
  for (const [rule, numbers, refused] of cases) assert.throws(refused, (error) => {
    assert.equal(error.publicCode, "invalid_intent");
    assert.deepEqual(error.publicRule, { rule, detail: error.message, ...numbers });
    return true;
  }, rule);
  const named = readFileSync(new URL("policy.mjs", import.meta.url), "utf8").matchAll(/refuse\("([a-z_]+)"/g);
  assert.deepEqual([...new Set([...named].map((match) => match[1]))].sort(), [...new Set(cases.map(([rule]) => rule))].sort(), "each named rule has a case");
});

test("owned flatten derives quantities from client IDs and always excludes KEEP", () => {
  const executions = [
    { contract: { conId: 1, symbol: "AAPL", secType: "STK", currency: "USD" }, execution: { execId: "a.1", acctNumber: ACCOUNT, clientId: 702, side: "BOT", shares: 3 } },
    { contract: { conId: 1, symbol: "AAPL", secType: "STK", currency: "USD" }, execution: { execId: "b.1", acctNumber: ACCOUNT, clientId: 702, side: "SLD", shares: 1 } },
    { contract: { conId: 2, symbol: "SXR8", secType: "STK", currency: "EUR" }, execution: { execId: "c.1", acctNumber: ACCOUNT, clientId: 702, side: "BOT", shares: 1401 } },
    { contract: { conId: 3, symbol: "NVDA", secType: "STK", currency: "USD" }, execution: { execId: "d.1", acctNumber: ACCOUNT, clientId: 999, side: "BOT", shares: 10 } },
  ];
  assert.deepEqual(ownedPositions(executions, [702]), [{ conId: 1, symbol: "AAPL", currency: "USD", secType: "STK", quantity: 2 }]);
});

const ownershipFill = (execId, clientId, side, shares, time, extra = {}) => ({ contract: { conId: 1, symbol: "AAPL", secType: "STK", currency: "USD" }, execution: { execId, acctNumber: ACCOUNT, clientId, orderRef: [701, 702, 705].includes(clientId) ? `${clientId === 701 ? "joe" : "j"}|261005|ownership-test` : undefined, side, shares, time, ...extra } });
const ownershipSnapshot = (position = 0) => ({ account: ACCOUNT, positions: position ? [{ conId: 1, symbol: "AAPL", position }] : [] });
const crossDeskClose = () => [ownershipFill("opening.1", 702, "BUY", 1, "2026-10-05T15:00:00Z"), ownershipFill("closing.1", 701, "SELL", 1, "2026-10-06T15:00:00Z")];
const ownedBy = (rows, desk, snapshot) => ownedPositions(rows, desk === "j" ? [702] : [701], ACCOUNT, desk, 705, snapshot);

test("account-flat ownership clears cross-desk closes and counts only the new tagged executor fill", () => {
  const rows = crossDeskClose();
  for (const desk of ["j", "joe"]) assert.deepEqual(ownedBy(rows, desk, ownershipSnapshot()), []);
  rows.push(ownershipFill("new.1", 705, "BOT", 2, "2026-10-07T15:00:00Z", { orderRef: "J|261007|new" }));
  assert.equal(ownedBy(rows, "j", ownershipSnapshot(2))[0].quantity, 2);
  assert.deepEqual(ownedBy(rows, "joe", ownershipSnapshot(2)), []);
});

test("account-net mismatch, incomplete ownership and absent snapshot retain full-history ownership", () => {
  const rows = crossDeskClose();
  for (const snapshot of [undefined, ownershipSnapshot(1), { ...ownershipSnapshot(), ownershipComplete: false }, { ...ownershipSnapshot(), account: "other" }]) {
    assert.equal(ownedBy(rows, "j", snapshot)[0].quantity, 1);
    assert.equal(ownedBy(rows, "joe", snapshot)[0].quantity, -1);
  }
});

test("flat is evaluated only at timestamp-group boundaries, independent of fill ordering", () => {
  const bought = ownershipFill("initial.1", 702, "BUY", 1, "2026-10-05T15:00:00Z");
  const sold = ownershipFill("same-sale.1", 701, "SELL", 1, "20261006-15:00:00");
  const newBuy = ownershipFill("same-buy.1", 702, "BUY", 2, "2026-10-06T11:00:00.999-04:00");
  for (const rows of [[bought, sold, newBuy], [newBuy, sold, bought]]) {
    assert.equal(ownedBy(rows, "j", ownershipSnapshot(2))[0].quantity, 3);
    assert.equal(ownedBy(rows, "joe", ownershipSnapshot(2))[0].quantity, -1);
  }
  assert.deepEqual(ownedBy([bought, { ...sold, execution: { ...sold.execution, time: bought.execution.time } }], "j", ownershipSnapshot()), []);
});

test("ownership stays unchanged when the account never goes flat after the initial buy", () => {
  const rows = [ownershipFill("initial.1", 702, "BUY", 2, "2026-10-05T15:00:00Z"), ownershipFill("more.1", 702, "BUY", 1, "2026-10-06T15:00:00Z")];
  assert.equal(ownedBy(rows, "j", ownershipSnapshot(3))[0].quantity, 3);
});

test("foreign accounts and KEEP executions do not change flat ownership boundaries", () => {
  const rows = crossDeskClose();
  rows.push(ownershipFill("foreign.1", 702, "BUY", 9, "2026-10-07T15:00:00Z", { acctNumber: "other" }));
  assert.deepEqual(ownedBy(rows, "j", ownershipSnapshot()), []);
  for (const symbol of ["TSLA", "SXR8"]) {
    const kept = crossDeskClose().map((row) => ({ ...row, contract: { ...row.contract, symbol } }));
    assert.deepEqual(ownershipSinceFlat(kept, ownershipSnapshot()), kept);
    assert.deepEqual(ownedBy(kept, "j", ownershipSnapshot()), []);
  }
});

test("malformed unmapped fills cannot prove a reset or hide owned history", () => {
  for (const extra of [{ time: undefined }, { time: "invalid" }, { shares: 0 }, { shares: NaN }, { side: "invalid" }]) {
    const rows = crossDeskClose();
    rows.push(ownershipFill("unknown.1", 229, "BUY", 1, "2026-10-07T15:00:00Z", extra));
    assert.equal(ownedBy(rows, "j", ownershipSnapshot())[0].quantity, 1);
  }
});

test("a reset can increase current desk ownership by removing a historical offset", () => {
  const rows = [...crossDeskClose(), ownershipFill("new.1", 701, "BUY", 2, "2026-10-07T15:00:00Z")];
  assert.equal(ownedBy(rows, "joe")[0].quantity, 1);
  assert.equal(ownedBy(rows, "joe", ownershipSnapshot(2))[0].quantity, 2);
  assert.deepEqual(ownedBy(rows, "j", ownershipSnapshot(2)), []);
});

test("an existing local HALT is active even when empty and there is no remote halt", () => {
  assert.deepEqual(activeHalt("STOP"), { active: true, source: "local" });
  assert.deepEqual(activeHalt("  halt desks  "), { active: true, source: "local" });
  assert.deepEqual(activeHalt(""), { active: true, source: "local" });
  assert.deepEqual(activeHalt("   "), { active: true, source: "local" });
  assert.deepEqual(activeHalt(null), { active: false, source: null });
  assert.deepEqual(activeHalt(undefined), { active: false, source: null });
});

test("corrections use numeric revisions and conflicting duplicates refuse", () => {
  const row = (execId, shares) => ({ contract: { conId: 1, symbol: "AAPL", secType: "STK", currency: "USD" }, execution: { execId, shares, acctNumber: ACCOUNT, clientId: 702, side: "BOT" } });
  const one = row("fill.1", 10);
  const ten = row("fill.10", 2);
  assert.deepEqual(mergeExecutions([one, ten, row("fill.2", 5)]), [ten]);
  assert.deepEqual(mergeExecutions([ten, one]), [ten]);
  assert.deepEqual(mergeExecutions([ten, ten]), [ten]);
  assert.throws(() => mergeExecutions([ten, row("fill.10", 3)]), /conflicting duplicate/);
  assert.equal(ownedPositions([one, ten], [702])[0].quantity, 2);
});

const pusherFill = () => ({
  contract: { conId: 15124833, symbol: "NFLX", secType: "STK", currency: "USD", multiplier: 1 },
  execution: { execId: "00025b45.6ac62f7e.01.01", time: "2026-10-06T15:41:49.000Z", clientId: 55, side: "SELL", shares: 14, price: 68.14 },
});
const liveFill = () => ({
  contract: { conId: 15124833, symbol: "NFLX", secType: "STK", currency: "USD", exchange: "SMART" },
  execution: { ...pusherFill().execution, time: "20261006  11:41:49 US/Eastern", side: "SLD", shares: "14", price: "68.1400001", clientId: "55", orderRef: "j|261006|test", permId: 100, orderId: 20, acctNumber: ACCOUNT, exchange: "ISLAND", cumQty: 14, avgPrice: 68.14, liquidation: 0, commission: 1 },
});

test("pusher and live duplicates merge economic identity and retain live ownership fields", () => {
  const history = pusherFill(), live = liveFill();
  const [merged] = mergeExecutions([history], [live]);
  assert.deepEqual(merged, { contract: { ...history.contract, ...live.contract }, execution: live.execution });
  assert.equal(ownedPositions([merged], [55])[0].quantity, -14);
  assert.equal(history.execution.orderRef, undefined, "input history is not mutated");
  assert.equal(mergeExecutions([live], [history])[0].execution.orderRef, live.execution.orderRef);
  assert.equal(mergeExecutions([history], [live], [live]).length, 1);
});

test("duplicate times normalize ISO offsets, fractional seconds and IB UTC formats", () => {
  for (const time of ["2026-10-06T11:41:49-04:00", "2026-10-06T15:41:49.999Z", "20261006-15:41:49", "20261006-15:41:49.123", "20261006 15:41:49 UTC", "20261006 11:41:49"]) {
    const live = liveFill(); live.execution.time = time;
    assert.equal(mergeExecutions([pusherFill()], [live]).length, 1, time);
  }
});

test("execution seconds agree across fresh caller caches, including DST gaps and overlaps", () => {
  const winter = Date.UTC(2026, 11, 17, 14, 55, 38);
  const cases = [
    ["2026-12-17T14:55:38.999Z", winter],
    ["2026-12-17T09:55:38-05:00", winter],
    [new Date(winter + 123), winter],
    [new Date(0), 0],
    [new Date(-1), -1000],
    ["20261217-14:55:38", winter],
    ["20261217 14:55:38 UTC", winter],
    ["20261217-14:55:38.999", winter],
    ["20261217 09:55:38.5 US/Eastern", winter],
    ["20261217-14:55:38.", NaN],
    ["  20261217  09:55:38 US/Eastern\t", winter],
    ["20261217 09:55:38 America/New_York", winter],
    ["20261217 09:55:38", winter],
    ["20261217 20:40:38 Asia/Kathmandu", winter],
    ["20260307 02:30:00", Date.UTC(2026, 2, 7, 7, 30)],
    ["20260308 01:59:59 US/Eastern", Date.UTC(2026, 2, 8, 6, 59, 59)],
    ["20260308 02:30:00 US/Eastern", NaN],
    ["20260308 03:00:00", Date.UTC(2026, 2, 8, 7)],
    ["20260309 02:30:00", Date.UTC(2026, 2, 9, 6, 30)],
    ["20261031 01:30:00", Date.UTC(2026, 9, 31, 5, 30)],
    ["20261101 01:30:00 America/New_York", NaN],
    ["20261101 01:30:00", NaN],
    ["2026-11-01T01:30:00-04:00", Date.UTC(2026, 10, 1, 5, 30)],
    ["2026-11-01T01:30:00-05:00", Date.UTC(2026, 10, 1, 6, 30)],
    ["20261102 01:30:00", Date.UTC(2026, 10, 2, 6, 30)],
    ["20260230 12:00:00 UTC", NaN],
    ["20261217 25:00:00", NaN],
    ["20261217 09:55:38 Unknown/Zone", NaN],
    ["garbage", NaN], [" ", NaN], [new Date(NaN), NaN], [null, NaN], [undefined, NaN],
  ];
  for (const [value, expected] of cases) {
    assert.equal(executionTimeMs(value), expected, String(value));
    const cache = new Map();
    assert.equal(executionTimeMs(value, cache), expected, String(value));
    if (value == null) assert.equal(cache.size, 0);
    else {
      const source = value instanceof Date && Number.isFinite(value.getTime()) ? value.toISOString() : String(value).trim();
      assert.equal(cache.get(source), expected / 1000);
    }
  }
  // Missing times match one another in economic comparisons. Invalid times never do.
  const left = liveFill(), right = liveFill();
  left.execution.time = null;
  delete right.execution.time;
  assert.equal(mergeExecutions([left, right]).length, 1);
});

test("fresh callers reuse normalized zone searches without sharing caller overrides", (t) => {
  const parts = t.mock.method(Intl.DateTimeFormat.prototype, "formatToParts");
  for (const [source, expected] of [
    ["20261217 09:55:38 US/Eastern", Date.UTC(2026, 11, 17, 14, 55, 38)],
    ["20261101 01:45:00 US/Eastern", NaN],
  ]) {
    const before = parts.mock.callCount();
    assert.equal(executionTimeMs(`  ${source} `), expected);
    const after = parts.mock.callCount();
    assert.ok(after > before);
    assert.equal(executionTimeMs(source, new Map([[source, 42]])), 42_000);
    assert.equal(executionTimeMs(source), expected);
    assert.equal(parts.mock.callCount(), after);
  }
});

test("duplicate contract identity falls back to symbol, security type and currency", () => {
  for (const missing of ["history", "live"]) {
    const history = pusherFill(), live = liveFill();
    delete (missing === "history" ? history : live).contract.conId;
    delete history.execution.clientId;
    assert.equal(mergeExecutions([history], [live])[0].contract.conId, 15124833);
  }
});

test("economic conflicts fail closed and log field names without execution values", (t) => {
  const log = t.mock.method(console, "error", () => {});
  for (const [section, field, value] of [
    ["contract", "conId", 999], ["execution", "side", "BOT"], ["execution", "shares", 15],
    ["execution", "price", 68.140002], ["execution", "clientId", 56],
    ["execution", "time", "2026-10-06T15:41:50Z"], ["execution", "time", "invalid"],
  ]) {
    const live = liveFill(); live[section][field] = value;
    assert.throws(() => mergeExecutions([pusherFill()], [live]), /conflicting duplicate execution revision/);
    assert.deepEqual(log.mock.calls.at(-1).arguments, [`conflicting duplicate execution revision fields: ${field}`]);
  }
  for (const field of ["symbol", "secType", "currency"]) {
    const live = liveFill(); delete live.contract.conId; live.contract[field] = "OTHER";
    assert.throws(() => mergeExecutions([pusherFill()], [live]), /conflicting duplicate/);
    assert.deepEqual(log.mock.calls.at(-1).arguments, [`conflicting duplicate execution revision fields: ${field}`]);
  }
});

test("higher economic correction revision wins over richer old duplicates", () => {
  const correction = pusherFill();
  correction.execution.execId = "00025b45.6ac62f7e.01.02";
  correction.execution.shares = 12;
  assert.deepEqual(mergeExecutions([pusherFill(), liveFill(), correction]), [correction]);
  assert.deepEqual(mergeExecutions([correction, liveFill(), pusherFill()]), [correction]);
});

test("per-desk admission leaves fleet risk and concurrent caps intact", () => {
  const intent = parseIntent(valid());
  const opts = { stockType: "COMMON", usdToEur: 0.9 };
  const other = [{ day: newYorkDay(), desk: "joe", riskEur: 1, status: "submitted" }, { day: newYorkDay(), desk: "joe", riskEur: 1, status: "submitted" }];
  assert.equal(evaluatePlacement(intent, emptySnapshot, { initializedAt: new Date().toISOString(), placements: other }, opts).riskEur, 1.84);
  const fleet = { positions: ["MSFT", "NVDA", "META", "AMD", "INTC", "ORCL"].map((symbol) => ({ symbol, position: 1 })), openOrders: [] };
  assert.throws(() => evaluatePlacement(intent, fleet, emptyState(), opts), /fleet concurrent/);
  const unresolved = { ...emptyState(), placements: [{ orderRef: intent.orderRef, status: "uncertain", symbol: "AMD" }] };
  assert.throws(() => evaluatePlacement(intent, emptySnapshot, unresolved, opts), /unresolved/);
});

test("uncertain placement blocks its symbol and thesis across New York days", () => {
  const intent = parseIntent(valid({ orderRef: "j|261006|thesis-1" }));
  const state = { ...emptyState(), placements: [{ desk: "j", symbol: "AAPL", orderRef: "j|261005|different-thesis", status: "uncertain" }] };
  assert.throws(() => evaluatePlacement(intent, emptySnapshot, state, { stockType: "COMMON", usdToEur: 0.9 }), /piling/);
  state.placements[0].symbol = "AMD";
  state.placements[0].orderRef = "J|261005|thesis-1";
  assert.throws(() => evaluatePlacement(intent, emptySnapshot, state, { stockType: "COMMON", usdToEur: 0.9 }), /unresolved/);
});

test("modify-stop validates a required symbol, one selector and only a positive finite stopPrice", () => {
  const raw = valid({ action: "modify-stop", symbol: "AAPL", orderId: 21, order: { stopPrice: 100 } });
  assert.deepEqual(parseIntent(raw).order, { stopPrice: 100 });
  const byRef = { ...raw, desk: "J", orderId: undefined, orderRef: "J|261006|Trail-1" };
  assert.equal(parseIntent(byRef).orderRef, "j|261006|Trail-1");
  for (const body of [
    { ...raw, symbol: undefined }, { ...raw, symbol: "aapl" }, { ...raw, symbol: "TSLA" }, { ...raw, symbol: "SXR8" },
    { ...raw, orderId: undefined }, { ...raw, orderRef: "j|261006|trail" },
    ...[0, -1, 1.5, "21", NaN, Infinity].map((orderId) => ({ ...raw, orderId })),
    { ...raw, order: undefined }, { ...raw, order: {} }, { ...raw, order: [] },
    ...[0, -1, NaN, Infinity, "100"].map((stopPrice) => ({ ...raw, order: { stopPrice } })),
    ...["symbol", "side", "quantity", "limitPrice", "currency", "transmit", "parentId"].map((field) => ({ ...raw, order: { stopPrice: 100, [field]: "unsupported" } })),
    { ...byRef, orderRef: "joe|261006|trail" }, { ...raw, note: "unsupported" },
    { ...raw, expiresAt: new Date(Date.now() - 1000).toISOString() },
  ]) assert.throws(() => parseIntent(body));
});


test("STP-LMT validates BUY/SELL geometry and preserves the default LMT shape", () => {
  const original = parseIntent(valid()).order;
  assert.deepEqual(parseIntent(valid({ order: { ...original, entryType: "LMT" } })).order, original);
  for (const side of ["BUY", "SELL"]) {
    const order = { ...original, side, entryType: "STP_LMT", triggerPrice: 100, limitPrice: side === "BUY" ? 101 : 99, stopPrice: side === "BUY" ? 99 : 101 };
    assert.deepEqual(parseIntent(valid({ order })).order, order);
    assert.equal(parseIntent(valid({ order: { ...order, limitPrice: 100 } })).order.triggerPrice, 100);
    for (const triggerPrice of [undefined, 0, -1, "100", NaN, Infinity]) assert.throws(() => parseIntent(valid({ order: { ...order, triggerPrice } })));
    for (const stopPrice of [100, side === "BUY" ? 101 : 99]) assert.throws(() => parseIntent(valid({ order: { ...order, stopPrice } })), /protect the entry/);
    assert.throws(() => parseIntent(valid({ order: { ...order, limitPrice: side === "BUY" ? 99 : 101 } })), /triggerPrice/);
    assert.throws(() => parseIntent(valid({ order: { ...order, stopPrice: side === "BUY" ? 99.51 : 100.49 } })), /at least 0.5%/);
    assert.ok(parseIntent(valid({ order: { ...order, stopPrice: side === "BUY" ? 99.5 : 100.5 } })));
    for (const symbol of ["SXR8", "TSLA"]) assert.throws(() => parseIntent(valid({ order: { ...order, symbol } })), /KEEP/);
  }
  for (const entryType of ["STP", "MKT", "STP LMT", "", 1]) assert.throws(() => parseIntent(valid({ order: { ...original, entryType } })));
  assert.throws(() => parseIntent(valid({ order: { ...original, triggerPrice: 100 } })), /requires STP_LMT/);
});

test("STP-LMT budgets the worse fill and higher notional, retaining every placement brake", () => {
  const opts = { stockType: "COMMON", usdToEur: 1 };
  for (const side of ["BUY", "SELL"]) {
    const order = { ...valid().order, side, entryType: "STP_LMT", triggerPrice: 100, limitPrice: side === "BUY" ? 101 : 99, stopPrice: side === "BUY" ? 99 : 101 };
    const value = parseIntent(valid({ order }));
    const budget = placementBudget(value.order, 1);
    assert.equal(budget.riskEur, 4.08);
    assert.equal(budget.notionalEur, side === "BUY" ? 206.04 : 204);
    assert.deepEqual(evaluatePlacement(value, emptySnapshot, emptyState(), opts).riskEur, budget.riskEur);
    assert.throws(() => evaluatePlacement(value, emptySnapshot, emptyState(), { ...opts, halt: true }), /HALT/);
    assert.throws(() => evaluatePlacement(value, emptySnapshot, emptyState(), { ...opts, stockType: "ETF" }), /non-ETF/);
    assert.throws(() => evaluatePlacement(value, emptySnapshot, emptyState(), { ...opts, usdToEur: undefined }), /fresh IB/);
    assert.throws(() => evaluatePlacement({ ...value, order: { ...order, quantity: 13 } }, emptySnapshot, emptyState(), opts), /per-name risk/);
    assert.throws(() => evaluatePlacement({ ...value, order: { ...order, quantity: 160, limitPrice: 100, stopPrice: side === "BUY" ? 99.9 : 100.1 } }, emptySnapshot, emptyState(), opts), /notional/);
    assert.throws(() => evaluatePlacement(value, emptySnapshot, { ...emptyState(), placements: [{ day: newYorkDay(), riskEur: 49 }] }, opts), /daily risk/);
    assert.throws(() => evaluatePlacement(value, emptySnapshot, { ...emptyState(), placements: [1, 2].map(() => ({ day: newYorkDay(), desk: "j", riskEur: 1 })) }, opts), /daily new-order/);
    const positions = ["MSFT", "NVDA", "META", "AMD", "KO", "IBM"].map((symbol) => ({ symbol, position: 1, desk: "joe", quantity: 1 }));
    assert.throws(() => evaluatePlacement(value, { ...emptySnapshot, positions, deskPositions: positions }, emptyState(), opts), /fleet concurrent/);
    assert.throws(() => evaluatePlacement(value, { ...emptySnapshot, positions: positions.slice(0, 3), deskPositions: positions.slice(0, 3).map((row) => ({ ...row, desk: "j" })) }, emptyState(), opts), /desk concurrent/);
    assert.throws(() => evaluatePlacement(value, { ...emptySnapshot, positions: [{ symbol: "AAPL", position: 1 }] }, emptyState(), opts), /piling/);
    assert.throws(() => evaluatePlacement(value, emptySnapshot, { ...emptyState(), placements: [{ desk: "j", symbol: "AAPL", status: "uncertain" }] }, opts), /piling/);
  }
});

test("breakeven is an exclusive true-only modify-stop instruction", () => {
  const raw = valid({ action: "modify-stop", symbol: "AAPL", orderId: 21, order: { breakeven: true } });
  assert.deepEqual(parseIntent(raw).order, { breakeven: true });
  for (const order of [{ breakeven: false }, { breakeven: "true" }, { breakeven: 1 }, { breakeven: null }, { breakeven: true, stopPrice: 100 }, { breakeven: true, limitPrice: 100 }]) assert.throws(() => parseIntent({ ...raw, order }));
  assert.throws(() => parseIntent(valid({ order: { ...valid().order, breakeven: true } })), /unsupported/);
});

function withBrakes(raw, run) {
  try {
    loadBrakeOverrides(raw);
    return run();
  } finally {
    loadBrakeOverrides("");
  }
}

test("default brakes stay at the Stage-0 caps and the fleet ceiling preserves the EUR 50 daily sum", () => {
  const usage = brakeUsage(emptyState());
  assert.equal(usage.newPerDay, LIMITS.newPerDay);
  assert.equal(usage.concurrent, LIMITS.concurrent);
  assert.equal(usage.fleetConcurrent, 6);
  assert.equal(usage.dailyRiskEur, 0);
  assert.equal(usage.dailyRiskEurLimit, 50);
  assert.equal(usage.perNameRiskEur, 25);
  assert.equal(usage.notionalEur, 15000);
  for (const desk of DESKS) {
    assert.equal(usage.perDesk[desk].newPerDay, 2);
    assert.equal(usage.perDesk[desk].concurrentLimit, 3);
    assert.equal(usage.perDesk[desk].dailyRiskEur, 0);
    assert.equal(usage.perDesk[desk].dailyRiskEurLimit, 50);
  }
  const intent = parseIntent(valid());
  const opts = { stockType: "COMMON", usdToEur: 0.9 };
  const day = newYorkDay();
  assert.throws(
    () => evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: [{ day, desk: "j", riskEur: 49, status: "submitted" }] }, opts),
    /desk daily risk/,
  );
  assert.throws(
    () => evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: [{ day, desk: "joe", riskEur: 49, status: "submitted" }] }, opts),
    /fleet daily risk/,
  );
  assert.equal(
    evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: [{ day, desk: "joe", riskEur: 40, status: "submitted" }] }, opts).riskEur,
    1.84,
  );
});

test("OPS-1190 no order passes EUR 5000 and startup keeps every name together within EUR 400000", () => {
  const opts = { stockType: "COMMON", usdToEur: 1 / LIMITS.fxSafetyBuffer };
  const sized = (quantity, change = {}) => parseIntent(valid({ order: { ...valid().order, quantity, stopPrice: 99.5, ...change } }));
  const largest = evaluatePlacement(sized(50), emptySnapshot, emptyState(), opts);
  assert.deepEqual([largest.riskEur, largest.notionalEur], [25, 5000]);
  assert.throws(() => evaluatePlacement(sized(51), emptySnapshot, emptyState(), opts), (error) => error.publicRule.rule === "per_name_risk_eur");
  assert.throws(() => sized(50, { stopPrice: 99.51 }), (error) => error.publicRule.rule === "min_stop_fraction");
  assert.equal(80 * largest.notionalEur, LIMITS.possibleGrossEur);
  withBrakes('{"fleetConcurrent":80}', () => assert.equal(brakeUsage(emptyState()).fleetConcurrent, 80));
  assert.throws(() => loadBrakeOverrides('{"fleetConcurrent":81}'), /more than EUR 400000 in total/);
});

test("malformed brake overrides are rejected and leave the Stage-0 caps in force", () => {
  const bad = [
    "{",
    "null",
    "[]",
    "42",
    '{"perNameRiskEur":1}',
    '{"notionalEur":1}',
    '{"minStopFraction":0.001}',
    '{"fleetConcurrent":0}',
    '{"fleetConcurrent":1.5}',
    '{"fleetConcurrent":null}',
    '{"fleetConcurrent":81}',
    '{"fleetDailyRiskEur":0}',
    '{"desks":[]}',
    '{"desks":{"ghost":{"newPerDay":25}}}',
    '{"desks":{"j":{"newPerDay":0}}}',
    '{"desks":{"j":{"newPerDay":2.5}}}',
    '{"desks":{"j":{"concurrent":10}}}',
    '{"desks":{"j":{"dailyRiskEur":300}}}',
    '{"fleetDailyRiskEur":100,"desks":{"j":{"dailyRiskEur":300}}}',
    '{"fleetConcurrent":9,"desks":{"j":{"concurrent":10}}}',
    '{"desks":{"j":{"perNameRiskEur":100}}}',
    '{"__proto__":{"newPerDay":25}}',
    '{"desks":{"__proto__":{"newPerDay":25}}}',
  ];
  for (const raw of bad) {
    try {
      assert.throws(() => loadBrakeOverrides(raw), (error) => error.publicCode === "invalid_brakes", raw);
    } finally {
      loadBrakeOverrides("");
    }
  }
  const usage = brakeUsage(emptyState());
  assert.equal(usage.fleetConcurrent, 6);
  assert.equal(usage.dailyRiskEurLimit, 50);
  assert.equal(usage.perDesk.j.newPerDay, 2);
  assert.equal(usage.perDesk.j.dailyRiskEurLimit, 50);
});

test("raised desks admit 25 new orders, 10 names and EUR 300 while quiet desks and the fleet ceiling stay closed", () => {
  const active = { newPerDay: 25, concurrent: 10, dailyRiskEur: 300 };
  const raw = JSON.stringify({
    fleetConcurrent: 40,
    fleetDailyRiskEur: 1350,
    desks: Object.fromEntries(["j", "j2", "j5", "joe"].map((desk) => [desk, active])),
  });
  withBrakes(raw, () => {
    const opts = { stockType: "COMMON", usdToEur: 0.9 };
    const day = newYorkDay();
    const usage = brakeUsage({
      ...emptyState(),
      placements: [
        { day, desk: "j", riskEur: 10, status: "submitted" },
        { day, desk: "joe", riskEur: 20, status: "submitted" },
        { day, desk: "j3", riskEur: 5, status: "rejected" },
      ],
    });
    assert.equal(usage.newPerDay, 2);
    assert.equal(usage.concurrent, 3);
    assert.equal(usage.fleetConcurrent, 40);
    assert.equal(usage.dailyRiskEur, 30);
    assert.equal(usage.dailyRiskEurLimit, 1350);
    assert.equal(usage.perNameRiskEur, 25);
    assert.equal(usage.notionalEur, 15000);
    assert.equal(usage.minStopFraction, LIMITS.minStopFraction);
    assert.deepEqual(usage.keep, ["SXR8", "TSLA"]);
    for (const desk of ["j", "j2", "j5", "joe"]) {
      assert.equal(usage.perDesk[desk].newPerDay, 25);
      assert.equal(usage.perDesk[desk].concurrentLimit, 10);
      assert.equal(usage.perDesk[desk].dailyRiskEurLimit, 300);
    }
    for (const desk of ["j3", "j4", "joel"]) {
      assert.equal(usage.perDesk[desk].newPerDay, 2);
      assert.equal(usage.perDesk[desk].concurrentLimit, 3);
      assert.equal(usage.perDesk[desk].dailyRiskEurLimit, 50);
    }
    assert.equal(usage.perDesk.j.newToday, 1);
    assert.equal(usage.perDesk.j.dailyRiskEur, 10);
    assert.equal(usage.perDesk.joe.dailyRiskEur, 20);
    assert.equal(usage.perDesk.j3.newToday, 0);
    assert.equal(usage.perDesk.j3.dailyRiskEur, 0);

    const intent = parseIntent(valid());
    const quiet = parseIntent(valid({ desk: "j3", intentId: "j3-20261005-01" }));
    const many = Array.from({ length: 24 }, () => ({ day, desk: "j", riskEur: 1, status: "submitted" }));
    assert.equal(evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: many }, opts).riskEur, 1.84);
    assert.throws(
      () => evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: [...many, { day, desk: "j", riskEur: 1, status: "submitted" }] }, opts),
      /daily new-order limit 25/,
    );
    const quietFull = [1, 2].map(() => ({ day, desk: "j3", riskEur: 1, status: "submitted" }));
    assert.throws(() => evaluatePlacement(quiet, emptySnapshot, { ...emptyState(), placements: quietFull }, opts), /daily new-order limit 2/);
    assert.equal(evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: quietFull }, opts).riskEur, 1.84);
    assert.throws(
      () => evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: [{ day, desk: "j", riskEur: 299, status: "submitted" }] }, opts),
      /desk daily risk would exceed EUR 300/,
    );
    assert.equal(
      evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: [{ day, desk: "joe", riskEur: 300, status: "submitted" }] }, opts).riskEur,
      1.84,
    );
    const fleetRows = [
      { day, desk: "j", riskEur: 280, status: "submitted" },
      ...["j2", "j5", "joe"].map((desk) => ({ day, desk, riskEur: 300, status: "submitted" })),
      ...["j3", "j4", "joel"].map((desk) => ({ day, desk, riskEur: 50, status: "submitted" })),
      { day, desk: "ghost", riskEur: 20, status: "submitted" },
    ];
    assert.throws(
      () => evaluatePlacement(intent, emptySnapshot, { ...emptyState(), placements: fleetRows }, opts),
      /fleet daily risk would exceed EUR 1350/,
    );
    const names = ["MSFT", "NVDA", "META", "AMD", "INTC", "ORCL", "IBM", "KO", "DIS", "NFLX"];
    const deskPositions = names.map((symbol) => ({ desk: "j", symbol, quantity: 1 }));
    assert.throws(
      () => evaluatePlacement(intent, { positions: [], openOrders: [], deskPositions }, emptyState(), opts),
      /desk concurrent-name limit 10/,
    );
    assert.equal(
      evaluatePlacement(intent, { positions: [], openOrders: [], deskPositions: deskPositions.slice(0, 9) }, emptyState(), opts).riskEur,
      1.84,
    );
    const quietNames = ["MSFT", "NVDA", "META"].map((symbol) => ({ desk: "j3", symbol, quantity: 1 }));
    assert.throws(
      () => evaluatePlacement(quiet, { positions: [], openOrders: [], deskPositions: quietNames }, emptyState(), opts),
      /desk concurrent-name limit 3/,
    );
    const fleetNames = Array.from({ length: 40 }, (_, index) => ({ symbol: `S${index}`, position: 1 }));
    assert.throws(
      () => evaluatePlacement(intent, { positions: fleetNames, openOrders: [], deskPositions: [] }, emptyState(), opts),
      /fleet concurrent-name limit 40/,
    );
    assert.equal(
      evaluatePlacement(intent, { positions: fleetNames.slice(0, 39), openOrders: [], deskPositions: [] }, emptyState(), opts).riskEur,
      1.84,
    );
    assert.throws(() => evaluatePlacement(intent, emptySnapshot, emptyState(), { ...opts, halt: true }), /HALT/);
    assert.throws(() => parseIntent(valid({ order: { ...valid().order, symbol: "TSLA" } })), /KEEP/);
    assert.throws(() => parseIntent(valid({ order: { ...valid().order, symbol: "SXR8" } })), /KEEP/);
    const highRisk = parseIntent(valid({ order: { ...valid().order, quantity: 30 } }));
    assert.throws(() => evaluatePlacement(highRisk, emptySnapshot, emptyState(), opts), /per-name risk|notional/);
  });
  assert.equal(brakeUsage(emptyState()).fleetConcurrent, 6);
  assert.equal(brakeUsage(emptyState()).dailyRiskEurLimit, 50);
  assert.equal(brakeUsage(emptyState()).perDesk.j.newPerDay, 2);
});

test("a partial desk override inherits the Stage-0 caps it does not set", () => {
  withBrakes(JSON.stringify({ desks: { j: { newPerDay: 5 } } }), () => {
    const usage = brakeUsage(emptyState());
    assert.equal(usage.perDesk.j.newPerDay, 5);
    assert.equal(usage.perDesk.j.concurrentLimit, 3);
    assert.equal(usage.perDesk.j.dailyRiskEurLimit, 50);
    assert.equal(usage.perDesk.j2.newPerDay, 2);
    assert.equal(usage.fleetConcurrent, 6);
    assert.equal(usage.dailyRiskEurLimit, 50);
    assert.equal(usage.newPerDay, 2);
  });
});
