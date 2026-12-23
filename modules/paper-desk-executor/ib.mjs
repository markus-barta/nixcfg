import { createRequire } from "node:module";
import { readFileSync, statSync } from "node:fs";

import { ACCOUNT, KEEP, LIMITS, PAPER_PORT, DESKS, activityAttribution, executionTimeMs, newYorkDay, belongsToDesk, normalizeOrderRef, assertSideEffect, mergeExecutions, ownedPositions, confirmedFlats, ownershipSinceFlat } from "./policy.mjs";
import { confinedPath } from "./security.mjs";

// The runner deliberately reuses only the pinned pusher image's Node runtime and
// installed @stoqey/ib dependency. It does not invoke or modify the pusher.
const PACKAGE_JSON_PATH = confinedPath("/app", process.env.IB_DESK_PACKAGE_JSON || "/app/package.json", "package manifest path");
const require = createRequire(PACKAGE_JSON_PATH);
const activeClients = new Set();

export function assertBrokerRuntime() { paperGuard({ checkTarget: true }); const runtime = require("@stoqey/ib"); if (typeof runtime.IBApi !== "function" || !runtime.EventName) throw new Error("IB runtime is unavailable"); }

// Reuse the pinned dependency and paper-only guard for independent quote and
// book readers. The caller requests its own read-only snapshot after connecting.
export function marketDataRuntime(runtime = {}) {
  paperGuard({ checkTarget: !runtime.IBApi });
  return runtime.IBApi ? runtime : require("@stoqey/ib");
}

export async function openMarketDataSession(clientId, runtime = {}, signal) {
  const { IBApi, EventName } = marketDataRuntime(runtime);
  signal?.throwIfAborted();
  if (!Number.isSafeInteger(clientId) || clientId <= 0 || activeClients.has(clientId)) throw new Error("market data client ID is invalid or already connected");
  const api = new IBApi({ host: HOST, port: PORT, clientId });
  activeClients.add(clientId);
  // Keep error events handled between individual requests. Each request installs
  // its own scoped handler; broker messages are never logged by this session.
  api.on(EventName.error, () => {});
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    try { api.disconnect(); } catch { /* best effort */ }
    activeClients.delete(clientId);
  };
  try {
    await new Promise((resolve, reject) => {
      const finish = (error) => {
        api.off(EventName.nextValidId, onReady);
        api.off(EventName.error, onError);
        api.off(EventName.disconnected, onDisconnect);
        signal?.removeEventListener("abort", onAbort);
        if (error) reject(error); else resolve();
      };
      const onReady = () => finish();
      const onError = (_error, code) => { if (!INFORMATIONAL_CODES.has(Number(code))) finish(Object.assign(new Error("market data connection failed"), { ibCode: Number(code) })); };
      const onDisconnect = () => finish(new Error("market data connection closed"));
      const onAbort = () => finish(signal.reason);
      api.on(EventName.nextValidId, onReady);
      api.on(EventName.error, onError);
      api.on(EventName.disconnected, onDisconnect);
      signal?.addEventListener("abort", onAbort, { once: true });
      try { api.connect(); } catch (error) { finish(error); }
    });
    signal?.throwIfAborted();
    return { api, events: EventName, close };
  } catch (error) {
    close();
    throw error;
  }
}

const HOST = process.env.IB_DESK_GATEWAY_HOST || "100.64.0.6";
const PORT = Number(process.env.IB_DESK_GATEWAY_PORT || PAPER_PORT);
const INFORMATIONAL_CODES = new Set([202, 2100, 2104, 2106, 2107, 2108, 2119, 2158]);
// Matches the pusher writer cap (hosts/hsb0/docker/joe-board-pusher/family-history.mjs MAX_STATE_BYTES) and fits the 256m container.
const MAX_PUSHER_HISTORY_BYTES = 32 * 1024 * 1024;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function assertTargetAccount(account = process.env.IB_DESK_ACCOUNT) {
  if (typeof account !== "string" || !/^DU[A-Z0-9]+$/.test(account) || account !== ACCOUNT) throw new Error("runner refuses an account that does not match the configured paper account");
}

function paperGuard({ checkTarget = false } = {}) {
  if (PORT !== PAPER_PORT || PORT === 4001) throw new Error("runner refuses any non-paper port");
  if (!/^DU[A-Z0-9]+$/.test(ACCOUNT)) throw new Error("runner refuses any non-paper account");
  // Pin startup and real connections to the immutable configured account.
  if (checkTarget) assertTargetAccount();
  if (HOST !== "100.64.0.6") throw new Error("runner refuses an undeclared Gateway host");
}

function message(error) {
  return String(error?.message || error).slice(0, 240);
}

export async function openSession(clientId, timeoutMs = 20_000, runtime = {}) {
  paperGuard({ checkTarget: !runtime.IBApi });
  const { IBApi, EventName } = runtime.IBApi ? runtime : require("@stoqey/ib");
  const wait = runtime.wait || sleep;
  const ordersOnly = runtime.ordersOnly === true;
  if (!Number.isSafeInteger(clientId) || clientId <= 0) throw new Error("invalid client ID");
  if (activeClients.has(clientId)) throw new Error("client ID already has a live session");
  activeClients.add(clientId);
  const api = new IBApi({ host: HOST, port: PORT, clientId });
  const orderDetails = new Map();
  const state = {
    gateway: false,
    account: null,
    positions: [],
    openOrders: [],
    executions: [],
    statuses: [],
    errors: [],
    cancellations: [],
    markRequests: new Map(),
    nextId: null,
    commissions: [],
    marks: {},
    fxObservedAt: null,
    executionSnapshot: null,
  };
  let positionsEnd = false;
  let ordersEnd = false;
  let executionsEnd = false;
  let requested = false;
  const executionRequestId = 880000 + (clientId % 10000);

  api.on(EventName.error, (error, code, reqId) => {
    if (Number(code) === 202) {
      state.cancellations.push({ orderId: Number(reqId), clientId });
      return;
    }
    // Order rejection and connectivity errors remain strict even if IDs overlap.
    const markRequest = [201, 1100, 2110].includes(Number(code)) ? undefined : state.markRequests.get(Number(reqId));
    // Cancelling a finished/failed quote request can produce a harmless EId error.
    if (markRequest?.cancelling && Number(code) === 300) return;
    if (INFORMATIONAL_CODES.has(Number(code))) return;
    state.errors.push({ code: Number(code) || null, reqId: Number(reqId) || null, message: message(error), ...(markRequest ? { scope: "mark", symbol: markRequest.symbol, conId: markRequest.conId, informational: [354, 10089, 10167].includes(Number(code)) && markRequest.delayedReceived === true } : {}) });
  });
  api.on(EventName.connected, () => {
    state.gateway = true;
    api.reqManagedAccts();
  });
  api.on(EventName.managedAccounts, (accounts) => {
    if (requested) return;
    requested = true;
    const values = String(accounts || "").split(",").map((item) => item.trim()).filter(Boolean);
    if (values.length !== 1 || values[0] !== ACCOUNT) {
      state.errors.push({ code: null, reqId: null, message: "managed account is not exactly the paper account" });
      return;
    }
    state.account = ACCOUNT;
    if (!ordersOnly) api.reqPositions();
    api.reqAllOpenOrders();
    if (!ordersOnly) {
      state.executionSnapshot = { requestId: executionRequestId, account: ACCOUNT, requestedAt: new Date().toISOString(), completedAt: null };
      api.reqExecutions(executionRequestId, { acctCode: ACCOUNT });
    }
    api.reqIds(1);
  });
  api.on(EventName.position, (account, contract, position, averageCost) => {
    if (account !== ACCOUNT) return;
    // A streaming update after positionEnd is no longer the completed cut.
    // Results proof must wait for another complete position snapshot.
    if (positionsEnd) state.positionsObservedAt = null;
    const row = {
      account,
      conId: Number(contract.conId) || 0,
      symbol: String(contract.symbol || "").toUpperCase(),
      secType: String(contract.secType || ""),
      currency: String(contract.currency || ""),
      exchange: String(contract.exchange || ""),
      primaryExch: String(contract.primaryExch || ""),
      position: Number(position),
      averageCost: Number(averageCost),
    };
    const index = state.positions.findIndex((prior) => prior.conId === row.conId);
    if (index < 0) state.positions.push(row); else state.positions[index] = row;
  });
  api.on(EventName.positionEnd, () => { positionsEnd = true; state.positionsObservedAt = new Date().toISOString(); });
  api.on(EventName.openOrder, (orderId, contract, order, orderState) => {
    const row = {
      orderId: Number(orderId),
      permId: Number(order.permId) || null,
      conId: Number(contract.conId) || 0,
      symbol: String(contract.symbol || "").toUpperCase(),
      secType: String(contract.secType || ""),
      currency: String(contract.currency || ""),
      clientId: Number(order.clientId),
      action: String(order.action || ""),
      orderType: String(order.orderType || ""),
      quantity: Number(order.totalQuantity),
      parentId: Number(order.parentId) || 0,
      orderRef: String(order.orderRef || ""),
      auxPrice: Number(order.auxPrice),
      account: String(order.account || ""),
      tif: String(order.tif || ""),
      status: String(orderState?.status || ""),
    };
    orderDetails.set(`${row.clientId}:${row.orderId}`, { contract: { ...contract }, order: { ...order } });
    const index = state.openOrders.findIndex((prior) => prior.orderId === row.orderId && prior.clientId === row.clientId);
    if (index < 0) state.openOrders.push(row); else state.openOrders[index] = row;
  });
  api.on(EventName.openOrderEnd, () => { ordersEnd = true; });
  api.on(EventName.execDetails, (requestId, contract, execution) => {
    if (execution.acctNumber !== ACCOUNT || ![executionRequestId, -1].includes(Number(requestId))) return;
    state.executions.push({ contract: { ...contract }, execution: { ...execution } });
  });
  api.on(EventName.execDetailsEnd, (requestId) => {
    if (Number(requestId) !== executionRequestId || !state.executionSnapshot) return;
    executionsEnd = true;
    state.executionSnapshot.completedAt = new Date().toISOString();
  });
  api.on(EventName.nextValidId, (orderId) => {
    if (state.nextId === null) state.nextId = Number(orderId);
  });
  api.on(EventName.commissionReport, (report) => { state.commissions.push({ ...report }); });
  api.on(EventName.disconnected, () => { state.gateway = false; });
  api.on(EventName.orderStatus, (orderId, status, filled, remaining, averageFillPrice, _permId, _parentId, _lastFillPrice, statusClientId) => {
    state.statuses.push({
      orderId: Number(orderId),
      status: String(status || ""),
      filled: Number(filled),
      remaining: Number(remaining),
      averageFillPrice: Number(averageFillPrice),
      ...(Number.isSafeInteger(Number(statusClientId)) && Number(statusClientId) > 0 ? { clientId: Number(statusClientId) } : {}),
    });
  });

  try { api.connect(); } catch (error) { activeClients.delete(clientId); throw error; }
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (state.gateway && state.account === ACCOUNT && (ordersOnly || positionsEnd && executionsEnd) && ordersEnd && state.nextId !== null) {
      return {
        api,
        state,
        orderDetails,
        events: EventName,
        wait,
        close() {
          try { api.disconnect(); } catch { /* best effort */ }
          activeClients.delete(clientId);
        },
      };
    }
    await wait(100);
  }
  try { api.disconnect(); } catch { /* best effort */ }
  activeClients.delete(clientId);
  throw new Error(`paper Gateway snapshot timed out: ${state.errors.map((item) => item.message).join("; ") || "incomplete callbacks"}`);
}

export async function resolveStock(session, symbol, requestId = 881001, { readOnly = false, signal } = {}) {
  // Intentional order-path timing improvement too: place/cancel/modify-stop
  // use a real 10-second timer and fail fast on IB error 200, rather than
  // polling session.wait until a missing contract times out.
  const EventName = session.events;
  const details = [];
  const notFound = () => Object.assign(new Error("symbol does not resolve to exactly one USD stock contract"), { code: "contract_not_found" });
  signal?.throwIfAborted();
  await new Promise((resolve, reject) => {
    const finish = (error) => {
      clearTimeout(timer);
      session.api.off(EventName.contractDetails, onDetails);
      session.api.off(EventName.contractDetailsEnd, onEnd);
      session.api.off(EventName.error, onError);
      signal?.removeEventListener("abort", onAbort);
      if (error) reject(error); else resolve();
    };
    const onDetails = (id, value) => { if (Number(id) === requestId) details.push(value); };
    const onEnd = (id) => { if (id === undefined || Number(id) === requestId) finish(); };
    const onError = (_error, code, id) => {
      if (Number(id) === requestId && Number(code) === 200) finish(notFound());
      else if (readOnly && (Number(id) === requestId || [1100, 2110].includes(Number(code)))) finish(Object.assign(new Error("contract lookup failed"), { ibCode: Number(code) }));
    };
    const onAbort = () => finish(signal.reason);
    const timer = setTimeout(() => finish(Object.assign(new Error("contract lookup timed out"), { code: "market_data_timeout" })), 10_000);
    session.api.on(EventName.contractDetails, onDetails);
    session.api.on(EventName.contractDetailsEnd, onEnd);
    session.api.on(EventName.error, onError);
    signal?.addEventListener("abort", onAbort, { once: true });
    try { session.api.reqContractDetails(requestId, { symbol, secType: "STK", exchange: "SMART", currency: "USD" }); } catch (error) { finish(error); }
  });
  if (details.length !== 1) throw notFound();
  const detail = details[0];
  const contract = detail.contract;
  if (!contract || String(contract.secType || "").toUpperCase() !== "STK" || String(contract.currency || "").toUpperCase() !== "USD") {
    if (readOnly) throw notFound();
    throw new Error("contract is not a USD stock");
  }
  // KEEP is a side-effect guard, not a restriction on reading public prices.
  // The default order-path call still applies exactly the existing guard.
  if (readOnly) {
    if (String(contract.symbol || "").toUpperCase() !== symbol || !Number.isSafeInteger(Number(contract.conId)) || Number(contract.conId) <= 0) throw notFound();
  } else assertContract(contract, { symbol, conId: Number(contract.conId) });
  return {
    contract: {
      conId: Number(contract.conId),
      symbol: String(contract.symbol || "").toUpperCase(),
      secType: "STK",
      exchange: "SMART",
      currency: "USD",
      primaryExch: String(contract.primaryExch || ""),
    },
    stockType: String(detail.stockType || "").toUpperCase(),
    minTick: Number(detail.minTick),
    ...(readOnly ? { liquidHours: String(detail.liquidHours || ""), timeZoneId: String(detail.timeZoneId || "") } : {}),
  };
}

export async function freshUsdToEur(session, requestId = 881101) {
  const EventName = session.events;
  const rates = new Map();
  const exactRates = new Map();
  let ended = false;
  const onValue = (id, account, _model, key, value, currency) => {
    if (Number(id) !== requestId || account !== ACCOUNT || key !== "ExchangeRate") return;
    const rate = Number(value);
    const code = String(currency || "").toUpperCase();
    if (/^[A-Z]{3}$/.test(code) && Number.isFinite(rate) && rate > 0) {
      rates.set(code, rate);
      if (typeof value === "string" && /^(?:0\.[0-9]{1,8}|[1-9][0-9]*(?:\.[0-9]{1,8})?)$/.test(value)) exactRates.set(code, value);
    }
  };
  const onEnd = (id) => {
    if (Number(id) === requestId) ended = true;
  };
  session.api.on(EventName.accountUpdateMulti, onValue);
  session.api.on(EventName.accountUpdateMultiEnd, onEnd);
  session.api.reqAccountUpdatesMulti(requestId, ACCOUNT, "", true);
  const started = Date.now();
  while (!ended && Date.now() - started < 10_000) await session.wait(100);
  try { session.api.cancelAccountUpdatesMulti(requestId); } catch { /* best effort */ }
  session.api.off(EventName.accountUpdateMulti, onValue);
  session.api.off(EventName.accountUpdateMultiEnd, onEnd);
  if (!ended) throw new Error("IB account FX snapshot timed out");
  if (Math.abs(Number(rates.get("EUR")) - 1) > 1e-9) throw new Error("IB account base currency is not proven EUR");
  const usdToEur = rates.get("USD");
  if (!Number.isFinite(usdToEur) || usdToEur <= 0) throw new Error("IB USD/EUR exchange rate is unavailable");
  session.state.fxObservedAt = new Date().toISOString();
  session.state.resultsFx = Object.fromEntries([...exactRates].map(([base, rate]) => [base, { base, quote: "EUR", rate, source: "ib-account-exchange-rate", observedAt: session.state.fxObservedAt }]));
  return usdToEur;
}

export function assertContract(contract, expected) {
  const symbol = String(contract?.symbol || "").toUpperCase();
  const conId = Number(contract?.conId);
  if (KEEP.includes(symbol)) throw new Error(`${symbol} is KEEP; broker side effect refused`);
  if (!/^[A-Z][A-Z0-9.]{0,9}$/.test(symbol) || !Number.isSafeInteger(conId) || conId <= 0) throw new Error("contract symbol/conId is blank or unknown");
  if (symbol !== expected.symbol || conId !== Number(expected.conId)) throw new Error("resolved contract symbol/conId mismatch");
  if (String(contract.secType).toUpperCase() !== "STK" || !["USD", "EUR"].includes(String(contract.currency).toUpperCase())) throw new Error("contract is not a supported stock");
}

function blockingErrors(session, symbol) {
  return session.state.errors.filter((row) => !row.informational && (row.scope !== "mark" || row.symbol === symbol));
}

function cleanSnapshot(session, symbol) {
  if (!session.state.gateway || session.state.account !== ACCOUNT || blockingErrors(session, symbol).length) throw new Error("broker reconciliation is incomplete or has errors");
}

export function uncertain(error) {
  // Preserve a published ledger error so callers cannot overwrite the visible plan.
  if (error?.published === true) return error;
  const result = new Error(`broker outcome uncertain; reconcile before retry: ${message(error)}`);
  result.code = "uncertain";
  return result;
}

function acceptance(session, orderIds, { filledOnly = false, quantities = {}, clientId, symbol } = {}) {
  if (blockingErrors(session, symbol).length || !session.state.gateway) throw new Error("broker errors or disconnection after order submission");
  const latest = new Map(session.state.statuses.filter((row) => clientId === undefined || row.clientId === undefined || row.clientId === clientId).map((row) => [row.orderId, row]));
  for (const id of orderIds) {
    const row = latest.get(id);
    const accepted = filledOnly ? ["filled"] : ["presubmitted", "submitted", "filled"];
    if (!row || !accepted.includes(row.status.toLowerCase()) || !Number.isFinite(row.filled) || !Number.isFinite(row.remaining) || row.filled < 0 || row.remaining < 0 || (row.filled > 0 && row.remaining > 0) || row.filled + row.remaining !== quantities[id] || (filledOnly && (row.remaining !== 0 || row.filled !== quantities[id]))) throw new Error("missing, partial or rejected broker acknowledgement");
  }
  return orderIds.map((id) => latest.get(id));
}

function before(session, contract, expected, intent, guard) {
  cleanSnapshot(session, expected.symbol);
  assertContract(contract, expected);
  assertSideEffect(intent, guard);
}

export async function placeProtectiveBracket(session, intent, resolved, guard = {}, onPlaced = () => {}) {
  paperGuard();
  const parentId = session.state.nextId;
  const stopId = parentId + 1;
  if (!Number.isSafeInteger(parentId) || parentId <= 0 || parentId >= 2147483647) throw new Error("broker order ID unavailable");
  const expected = { symbol: intent.order.symbol, conId: resolved.contract.conId };
  const common = { account: ACCOUNT, totalQuantity: intent.order.quantity, tif: "DAY", outsideRth: false, orderRef: intent.orderRef };
  let sent = false;
  try {
    before(session, resolved.contract, expected, intent, guard);
    sent = true;
    session.sideEffects = true;
    session.api.placeOrder(parentId, resolved.contract, { ...common, action: intent.order.side, orderType: intent.order.entryType === "STP_LMT" ? "STP LMT" : "LMT", lmtPrice: intent.order.limitPrice, ...(intent.order.entryType === "STP_LMT" ? { auxPrice: intent.order.triggerPrice } : {}), transmit: false });
    before(session, resolved.contract, expected, intent, guard);
    session.api.placeOrder(stopId, resolved.contract, { ...common, action: intent.order.side === "BUY" ? "SELL" : "BUY", orderType: "STP", auxPrice: intent.order.stopPrice, parentId, transmit: true });
    // Only the stop transmits the bracket. Report both IDs before waiting.
    const bracket = { parentOrderId: parentId, stopOrderId: stopId, clientId: intent.clientId };
    onPlaced(bracket);
    await session.wait(3_000);
    const statuses = acceptance(session, [parentId, stopId], { quantities: { [parentId]: intent.order.quantity, [stopId]: intent.order.quantity }, symbol: expected.symbol });
    return { ...bracket, orderRef: intent.orderRef, statuses, errors: [] };
  } catch (error) {
    if (sent) throw uncertain(error);
    throw error;
  }
}

export function readPusherExecutions(filePath, now = Date.now(), readFile = readFileSync, { allowIntradayGaps = false } = {}) {
  const ledgerPath = confinedPath("/pusher-state", filePath, "ownership ledger path");
  let parsed;
  let body;
  try {
    if (readFile === readFileSync && statSync(ledgerPath).size > MAX_PUSHER_HISTORY_BYTES) throw new Error("ownership history exceeds size limit");
    body = readFile(ledgerPath, "utf8");
  } catch (error) { throw new Error(`durable ownership ledger unavailable: ${message(error)}`); }
  try { parsed = JSON.parse(body); } catch { throw new Error("durable ownership ledger JSON is invalid"); }
  if (parsed?.schema !== "inspr.joe.best-available-history.v1" || parsed?.version !== 1 || parsed?.account !== ACCOUNT || !Array.isArray(parsed.executions)) throw new Error("durable ownership ledger is invalid or not the paper account");
  const coverage = parsed.coverage;
  if (!Array.isArray(coverage?.gaps) || !(coverage.status === "complete" || allowIntradayGaps && coverage.status === "known" && coverage.gaps.length)) throw new Error("ownership history coverage is incomplete or unknown; no cancellation or order allowed");
  const end = Date.parse(coverage.target?.toExclusive);
  const start = Date.parse(coverage.target?.fromInclusive);
  if (!Number.isFinite(start) || !Number.isFinite(end) || start >= end || end > now || start > now || newYorkDay(end) !== newYorkDay(now)) throw new Error("ownership history target is stale or invalid on the host clock");
  for (const gap of coverage.gaps) {
    const from = Date.parse(gap?.fromInclusive);
    const to = Date.parse(gap?.toExclusive);
    if (!Number.isFinite(from) || !Number.isFinite(to) || from >= to || from < start || to > end) throw new Error("ownership history coverage gap is invalid");
    if (newYorkDay(from) !== newYorkDay(now) || newYorkDay(to - 1) !== newYorkDay(now)) throw new Error("ownership history gap is outside today's New York execution-report window; no cancellation or order allowed");
  }
  if (coverage.gaps.length && !allowIntradayGaps) throw new Error("ownership history gaps require a fresh same-session execution snapshot");
  const rows = mergeExecutions(parsed.executions);
  rows.coverage = coverage;
  rows.commissions = Array.isArray(parsed.commissions) ? parsed.commissions : [];
  return rows;
}

export function freshExecutionSnapshot(session, coverage, now = Date.now()) {
  cleanSnapshot(session);
  const receipt = session.state.executionSnapshot;
  const requested = Date.parse(receipt?.requestedAt);
  const completed = Date.parse(receipt?.completedAt);
  if (receipt?.account !== ACCOUNT || !Number.isSafeInteger(receipt?.requestId) || !Number.isFinite(requested) || !Number.isFinite(completed) || requested > completed || completed > now || now - completed > 120000 || newYorkDay(requested) !== newYorkDay(now) || newYorkDay(completed) !== newYorkDay(now)) throw new Error("fresh same-session paper-account execution snapshot is missing or stale");
  if (coverage) {
    const end = Date.parse(coverage.target?.toExclusive);
    // Pusher history may lag within today; the fresh same-session execution
    // request covers both today's declared gaps and the trailing [end, now).
    if (!Number.isFinite(end) || end > now || newYorkDay(end) !== newYorkDay(now)) throw new Error("ownership history target is stale or invalid on the host clock");
    if (coverage.gaps.some((gap) => newYorkDay(Date.parse(gap.fromInclusive)) !== newYorkDay(now) || newYorkDay(Date.parse(gap.toExclusive) - 1) !== newYorkDay(now))) throw new Error("ownership history gap is outside today's New York execution-report window");
  }
  if (coverage?.gaps.some((gap) => Date.parse(gap.toExclusive) > requested)) throw new Error("ownership history gap is not covered by the same-session execution snapshot");
}

function ownershipEvidence(session, history, options) {
  freshExecutionSnapshot(session, history.coverage);
  const { desk, clientId, ownershipClientIds, stateExecutions = [], statePlacements = [], firstOrders = new Map(), ownershipHistoryFrom, attribution = {} } = options;
  const today = newYorkDay();
  // A cached execution supplies attribution only. Each quantity must come from
  // complete pusher history or today's freshly completed execution request.
  if (session.state.executions.some((row) => !executionDay(row.execution.time))) throw new Error("same-session execution snapshot has an invalid execution date");
  const assignments = new Map(stateExecutions.filter((row) => ["admin", "external"].includes(row.attribution?.method)).map((row) => [row.execution.execId, row.attribution]));
  const rows = mergeExecutions(history, session.state.executions.filter((row) => executionDay(row.execution.time) === today)).map((row) => ({ ...row, attribution: assignments.get(row.execution.execId) }));
  const taggedDesk = (execution) => DESKS.find((name) => belongsToDesk(execution, name, [], clientId, attribution));
  // IB reuses order numbers (OPS-1142): the same number on two New York days is
  // two orders. A permId belongs to one order for all time, whatever its number.
  // Evidence without a readable day counts for every day, so it still conflicts.
  const refsByOrder = new Map();
  const timeCache = new Map();
  const permOwners = new Map();
  // Without a valid order number there is no numbered evidence.
  const key = ({ orderId }, identity) => Number.isSafeInteger(Number(orderId)) && Number(orderId) > 0 ? `${Number(orderId)}:${identity}` : null;
  const addRef = (orderKey, orderRef, day = null, permId = 0) => {
    if (!orderKey) return;
    const refs = refsByOrder.get(orderKey) || [];
    refs.push({ orderRef: normalizeOrderRef(orderRef), day, permId: Number(permId) || 0 }); refsByOrder.set(orderKey, refs);
  };
  for (const known of [...stateExecutions, ...rows]) {
    if (known.execution.acctNumber !== ACCOUNT || Number(known.execution.clientId) !== clientId || !taggedDesk(known.execution)) continue;
    addRef(key(known.execution, `conId:${Number(known.contract.conId)}`), known.execution.orderRef, newYorkExecutionDay(known.execution.time, timeCache), known.execution.permId);
    if (Number(known.execution.permId)) addRef(`permId:${Number(known.execution.permId)}`, known.execution.orderRef);
  }
  for (const placement of statePlacements) {
    if (taggedDesk({ clientId, orderRef: placement.orderRef })) for (const orderId of placement.orderIds || []) addRef(key({ orderId }, `symbol:${placement.symbol}`), placement.orderRef, newYorkExecutionDay(placement.reservedAt, timeCache) || placement.day);
  }
  // Pusher history rows carry no orderId/orderRef (OPS-266, 2026-10-07): an
  // earlier-day executor fill is attributed only through the executor's own
  // recorded execution with the same execId (correction revisions share it).
  const execKey = (execution) => { const match = String(execution.execId || "").match(/^(.*\.)\d+$/); return match ? `exec:${match[1]}` : null; };
  for (const known of stateExecutions) {
    const keyed = execKey(known.execution);
    if (keyed && known.execution.acctNumber === ACCOUNT && Number(known.execution.clientId) === clientId && taggedDesk(known.execution)) addRef(keyed, known.execution.orderRef);
  }
  const attributed = rows.map((row) => {
    const execution = row.execution;
    if (["admin", "external"].includes(row.attribution?.method)) return row;
    if (Number(execution.clientId) !== clientId || execution.acctNumber !== ACCOUNT || KEEP.includes(String(row.contract.symbol).toUpperCase())) return row;
    const day = newYorkExecutionDay(execution.time, timeCache);
    const permId = Number(execution.permId) || 0;
    const distinct = (known) => Boolean(permId && known.permId && known.permId !== permId);
    const numbered = [...(refsByOrder.get(key(execution, `conId:${Number(row.contract.conId)}`)) || []), ...(refsByOrder.get(key(execution, `symbol:${row.contract.symbol}`)) || [])];
    const sameDay = numbered.filter((known) => !day || !known.day || known.day === day);
    const named = [...(execution.orderRef ? [{ orderRef: normalizeOrderRef(execution.orderRef) }] : []), ...(refsByOrder.get(execKey(execution)) || []), ...(refsByOrder.get(`permId:${permId}`) || [])];
    // The fill's own orderRef, its execId or its permId names the owner on any day,
    // also when an order fills after its placement day. Without them only the order
    // number is left: the day of the fill decides, or all earlier days if no order is
    // dated on that day. Undated evidence counts in both. Then every reference must
    // agree, and a different permId proves that the number was reused, so it
    // refuses instead of being skipped.
    const evidence = named.length ? [...named, ...sameDay.filter((known) => !distinct(known))] : sameDay.some((known) => !day || known.day) ? sameDay : numbered.filter((known) => !known.day || known.day < day);
    const refs = new Set(evidence.map((known) => known.orderRef));
    if (refs.size > 1 || !named.length && evidence.some(distinct) || execution.orderRef && !taggedDesk(execution)) throw new Error("executor execution ownership attribution is unknown or conflicting");
    const orderRef = execution.orderRef || [...refs][0];
    if (!taggedDesk({ clientId, orderRef })) throw new Error("executor execution ownership attribution is missing");
    // Two inferred owners of one permId contradict each other as well.
    if (permId && (permOwners.get(permId) ?? normalizeOrderRef(orderRef)) !== normalizeOrderRef(orderRef)) throw new Error("executor execution ownership attribution is unknown or conflicting");
    permOwners.set(permId, normalizeOrderRef(orderRef));
    return orderRef === execution.orderRef ? row : { ...row, execution: { ...execution, orderRef } };
  });
  const start = Date.parse(history.coverage?.target?.fromInclusive);
  const end = Date.parse(history.coverage?.target?.toExclusive);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end > Date.now() || newYorkDay(end) !== today) throw new Error("ownership history target is stale or invalid on the host clock");
  const requireDay = (day, symbol) => {
    if (KEEP.includes(symbol)) return;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day || "") || !Number.isFinite(Date.parse(`${day}T12:00:00Z`)) || new Date(`${day}T12:00:00Z`).toISOString().slice(0, 10) !== day || day > today) throw new Error(`first-order ownership date is invalid for ${symbol}`);
    if (day < today && (newYorkDay(start) > day || newYorkDay(start) === day && newYorkDay(start - 1) === day)) throw new Error(`ownership history does not cover every day since first order for ${desk}/${symbol} (${day})`);
  };
  for (const [symbol, day] of firstOrders) requireDay(day, symbol);
  if (ownershipHistoryFrom !== undefined) {
    const initialized = Date.parse(ownershipHistoryFrom);
    if (!Number.isFinite(initialized)) throw new Error("first-order ownership history origin is invalid");
    requireDay(newYorkDay(initialized), "legacy executor ledger");
  }
  const requireRefDay = (orderRef, symbol) => {
    const date = String(orderRef).split("|")[1];
    if (/^\d{6}$/.test(date || "")) requireDay(`20${date.slice(0, 2)}-${date.slice(2, 4)}-${date.slice(4, 6)}`, symbol);
  };
  for (const row of [...stateExecutions, ...attributed]) {
    if (row.execution.acctNumber === ACCOUNT && belongsToDesk(row, desk, ownershipClientIds, clientId, attribution)) {
      const symbol = String(row.contract.symbol).toUpperCase();
      requireDay(executionDay(row.execution.time), symbol);
      requireRefDay(row.execution.orderRef, symbol);
    }
  }
  for (const order of session.state.openOrders) {
    if (!belongsToDesk(order, desk, ownershipClientIds, clientId, attribution)) continue;
    requireRefDay(order.orderRef, order.symbol);
  }
  // Preserve the broker rows verbatim for correction/conflict checks. Attribution
  // is a separate view used only for the ownership calculation.
  return { executions: rows, attributed };
}

export function deskPositions(executions, ownership, executorClientId, snapshot, attribution = {}) {
  const rows = ownershipSinceFlat(executions, snapshot, ACCOUNT, executorClientId, attribution);
  return DESKS.flatMap((desk) => ownedPositions(rows, ownership[desk] || [], ACCOUNT, desk, executorClientId, undefined, attribution));
}

export function reconcileDeskPositions(executions, snapshot, ownership, executorClientId, { capSingleDesk = false, conId, attribution = {} } = {}) {
  // Scope by resolved contract, retaining every desk's ownership of that conId.
  const attributed = deskPositions(conId === undefined ? executions : executions.filter((row) => Number(row.contract.conId) === conId), ownership, executorClientId, snapshot, attribution);
  const totals = new Map();
  for (const row of attributed) {
    const actual = snapshot.positions.find((position) => position.conId === row.conId);
    if (!actual || actual.symbol !== row.symbol || Math.sign(actual.position) !== Math.sign(row.quantity)) throw new Error(`desk ownership does not reconcile with broker position for ${row.symbol}`);
    totals.set(row.conId, (totals.get(row.conId) || 0) + Math.abs(row.quantity));
  }
  for (const [conId, quantity] of totals) {
    if (quantity > Math.abs(snapshot.positions.find((row) => row.conId === conId).position) + 1e-9 && !(capSingleDesk && attributed.filter((row) => row.conId === conId).length === 1)) throw new Error(`aggregate desk ownership exceeds broker position for ${attributed.find((row) => row.conId === conId).symbol}; no cancellation or order allowed`);
  }
}

function reconcileOwned(executions, snapshot, desk, ownershipClientIds, executorClientId, conId, attribution = {}) {
  const owned = ownedPositions(conId === undefined ? executions : executions.filter((row) => Number(row.contract.conId) === conId), ownershipClientIds, ACCOUNT, desk, executorClientId, snapshot, attribution);
  for (const row of owned) {
    const actual = snapshot.positions.find((position) => position.conId === row.conId);
    if (!actual || actual.symbol !== row.symbol || !Number.isFinite(actual.position) || Math.sign(actual.position) !== Math.sign(row.quantity)) throw new Error(`owned quantity does not reconcile with broker position for ${row.symbol}; no cancellation or order allowed`);
    row.quantity = Math.sign(row.quantity) * Math.min(Math.abs(row.quantity), Math.abs(actual.position));
  }
  return owned;
}

function working(order) { return !["cancelled", "filled", "inactive", "apicancelled"].includes(String(order.status).toLowerCase()); }

function stopRefusal(reason, cause) {
  const error = new Error(reason, cause ? { cause } : undefined);
  error.publicCode = "modify_stop_refused";
  error.publicReason = reason;
  throw error;
}

// Quantities/prices come only from authoritative history plus this session's
// replay. Cached executions may restore the parent identity, never its price.
function bracketBreakeven(evidence, stop, placement, options) {
  const { clientId, desk, stateExecutions = [], minTick, attribution = {} } = options;
  if (!Number.isFinite(minTick) || minTick <= 0) stopRefusal("modify-stop breakeven requires a valid contract tick");
  const prefix = (execution) => String(execution.execId || "").replace(/\d+$/, "");
  const fills = evidence.attributed.filter((row) => {
    const execution = row.execution;
    if (Number(execution.clientId) !== clientId || execution.acctNumber !== ACCOUNT || Number(row.contract.conId) !== stop.conId || row.contract.symbol !== stop.symbol || row.contract.currency !== stop.currency || row.contract.secType !== stop.secType || normalizeOrderRef(execution.orderRef) !== normalizeOrderRef(stop.orderRef) || !belongsToDesk(row, desk, [], clientId, attribution)) return false;
    if (Number(execution.orderId) > 0) return Number(execution.orderId) === stop.parentId;
    const ids = new Set(stateExecutions.filter((known) => prefix(known.execution) === prefix(execution) && Number(known.execution.clientId) === clientId && known.execution.acctNumber === ACCOUNT && Number(known.contract.conId) === stop.conId && normalizeOrderRef(known.execution.orderRef) === normalizeOrderRef(stop.orderRef)).map((known) => Number(known.execution.orderId)).filter((id) => id > 0));
    return ids.size === 1 && ids.has(stop.parentId);
  });
  const side = stop.action === "SELL" ? ["BOT", "BUY"] : ["SLD", "SELL"];
  if (!fills.length || fills.some(({ execution }) => !side.includes(execution.side) || !Number.isFinite(execution.shares) || execution.shares <= 0 || !Number.isFinite(execution.price) || execution.price <= 0)) stopRefusal("modify-stop breakeven requires complete parent fill evidence");
  const quantity = fills.reduce((sum, row) => sum + row.execution.shares, 0);
  if (quantity !== placement.quantity) stopRefusal("modify-stop breakeven requires complete parent fill evidence");
  const averageEntryFillPrice = fills.reduce((sum, row) => sum + row.execution.price * row.execution.shares, 0) / quantity;
  // Nearest contract tick, half up; canonicalize binary floating point noise.
  const ticks = Math.round(averageEntryFillPrice / minTick + Number.EPSILON * Math.abs(averageEntryFillPrice / minTick));
  const normalizedPrice = Number((ticks * minTick).toPrecision(15));
  if (!Number.isSafeInteger(ticks) || ticks <= 0 || !Number.isFinite(normalizedPrice) || normalizedPrice <= 0) stopRefusal("modify-stop breakeven fill price cannot be normalized to the contract tick");
  return { averageEntryFillPrice, tickSize: minTick, normalizedPrice, execIds: fills.map((row) => row.execution.execId) };
}

// A desk tag alone cannot prove this is an executor protective bracket.
function stopPreflight(session, history, options, { markRequired = false } = {}) {
  const { intent, clientId, desk, ownershipClientIds, ownership, statePlacements = [], intentRecords = new Map(), guard, attribution = {} } = options;
  try { cleanSnapshot(session, intent.symbol); }
  catch (error) { stopRefusal("modify-stop broker reconciliation is incomplete or has errors", error); }
  try { assertSideEffect(intent, guard); }
  catch (error) { stopRefusal(error.message === "intent is expired before broker side effect" ? error.message : "modify-stop side-effect guard is unavailable", error); }
  const targets = session.state.openOrders.filter((row) => intent.orderId ? row.orderId === intent.orderId : normalizeOrderRef(row.orderRef) === intent.orderRef);
  if (!targets.length) stopRefusal("modify-stop target order is missing");
  const stops = intent.orderId ? targets : targets.filter((row) => row.orderType === "STP");
  if (stops.length !== 1) stopRefusal("modify-stop requires exactly one protective STP target");
  const stop = stops[0];
  if (stop.clientId !== clientId) stopRefusal("modify-stop order was not placed by the executor client");
  if (!belongsToDesk(stop, desk, [], clientId, attribution)) stopRefusal("modify-stop orderRef does not belong to the requesting desk");
  try { assertContract(stop, { symbol: intent.symbol, conId: stop.conId }); }
  catch (error) { stopRefusal(error.message, error); }
  if (stop.orderType !== "STP") stopRefusal("modify-stop target is not an STP");
  if (!["submitted", "presubmitted"].includes(stop.status.toLowerCase())) stopRefusal("modify-stop target is not a working stop");
  const status = [...session.state.statuses].reverse().find((row) => row.orderId === stop.orderId && (row.clientId === undefined || row.clientId === clientId));
  if (!status || !["submitted", "presubmitted"].includes(status.status.toLowerCase()) || status.filled !== 0 || status.remaining !== stop.quantity) stopRefusal("modify-stop requires explicit evidence of a working unfilled stop");
  if (!Number.isSafeInteger(stop.orderId) || stop.orderId <= 0 || !Number.isSafeInteger(stop.parentId) || stop.parentId <= 0 || stop.parentId === stop.orderId) stopRefusal("modify-stop target is not a bracket child");
  if (!["SELL", "BUY"].includes(stop.action) || !Number.isSafeInteger(stop.quantity) || stop.quantity <= 0 || !Number.isFinite(stop.auxPrice) || stop.auxPrice <= 0 || stop.account !== ACCOUNT || stop.currency !== "USD" || !stop.tif) stopRefusal("modify-stop stop fields are invalid or not the paper account");
  const placement = statePlacements.find((row) => row.clientId === clientId && row.desk === desk && row.symbol === stop.symbol && normalizeOrderRef(row.orderRef) === normalizeOrderRef(stop.orderRef) && row.orderIds?.[0] === stop.parentId && row.orderIds?.[1] === stop.orderId && row.quantity === stop.quantity && row.side === (stop.action === "SELL" ? "BUY" : "SELL") && !["rejected", "absent"].includes(row.status));
  if (!placement) stopRefusal("modify-stop target is not a recorded executor protective bracket");
  if ([...intentRecords].some(([id, row]) => id !== intent.intentId && row.action === "modify-stop" && ["claimed", "uncertain"].includes(row.status) && (row.orderId === stop.orderId || normalizeOrderRef(row.orderRef) === normalizeOrderRef(stop.orderRef) || row.brokerPlan?.modification?.orderId === stop.orderId)) || (placement.stopHistory || []).some((row) => row.intentId !== intent.intentId && ["reserved", "uncertain"].includes(row.status))) stopRefusal("modify-stop order has an unresolved modification; reconcile before retry");
  let price = intent.order.stopPrice;
  if (intent.order.breakeven !== true) {
    if (!Number.isFinite(price) || price <= 0) stopRefusal("stopPrice must be positive");
    if (stop.action === "SELL" ? price <= stop.auxPrice : price >= stop.auxPrice) stopRefusal("modify-stop must strictly tighten the current stop");
  }
  let evidence; let owned;
  try {
    evidence = ownershipEvidence(session, history, options);
    owned = ownedPositions(evidence.attributed, ownershipClientIds, ACCOUNT, desk, clientId, session.state, attribution).find((row) => row.conId === stop.conId);
  } catch (error) { stopRefusal("modify-stop ownership evidence is incomplete or does not reconcile", error); }
  if (!owned) stopRefusal("modify-stop desk has no owned position in the stop contract");
  if (owned.symbol !== stop.symbol || owned.currency !== stop.currency) stopRefusal("modify-stop owned contract identity does not match the stop");
  if (Math.sign(owned.quantity) !== (stop.action === "SELL" ? 1 : -1)) stopRefusal("modify-stop stop side does not protect the desk's owned position");
  try {
    reconcileDeskPositions(evidence.attributed, session.state, ownership, clientId, { conId: stop.conId, attribution });
    owned = reconcileOwned(evidence.attributed, session.state, desk, ownershipClientIds, clientId, stop.conId, attribution)[0];
  } catch (error) { stopRefusal("modify-stop ownership evidence is incomplete or does not reconcile", error); }
  if (stop.quantity > Math.abs(owned.quantity)) stopRefusal("modify-stop stop quantity exceeds the desk's owned quantity");
  const mark = session.state.marks[stop.conId];
  let breakeven;
  if (markRequired) {
    const now = Date.now();
    const observed = Date.parse(mark?.observedAt);
    if (!mark || ![4, 9, 68, 75].includes(mark.field) || mark.currency !== stop.currency || !Number.isFinite(mark.price) || mark.price <= 0 || !Number.isFinite(observed) || observed > now || now - observed > 120000) stopRefusal("modify-stop requires a fresh last/close mark for the stop contract");
    mark.dataAgeSeconds = markDataAgeSeconds(mark, now);
    if ([68, 75].includes(mark.field)) {
      const maxAge = options.maxDelayedMarkAgeSeconds ?? LIMITS.maxDelayedMarkAgeSeconds;
      if (!Number.isFinite(maxAge) || maxAge <= 0 || mark.dataAgeSeconds === null || mark.dataAgeSeconds > maxAge) stopRefusal("modify-stop mark too old or age unknown");
    }
    const insideDistance = (candidate) => stop.action === "SELL" ? candidate > mark.price * (1 - LIMITS.minStopFraction) : candidate < mark.price * (1 + LIMITS.minStopFraction);
    if (intent.order.breakeven === true || insideDistance(price)) {
      // Missing evidence must never open the distance exception.
      breakeven = bracketBreakeven(evidence, stop, placement, options);
      if (intent.order.breakeven === true) price = breakeven.normalizedPrice;
      if (price !== breakeven.normalizedPrice) stopRefusal("modify-stop new stop must remain at least 0.5% beyond the fresh mark or equal proven breakeven");
    }
    if (stop.action === "SELL" ? price <= stop.auxPrice : price >= stop.auxPrice) stopRefusal("modify-stop must strictly tighten the current stop");
    if (stop.action === "SELL" ? price >= mark.price : price <= mark.price) stopRefusal("modify-stop new stop must remain at least 0.5% beyond the fresh mark or be non-marketable proven breakeven");
  }
  const details = session.orderDetails.get(`${clientId}:${stop.orderId}`);
  if (!details) stopRefusal("modify-stop original broker order fields are missing");
  return { stop, placement, details, evidence, mark, price, breakeven };
}

export async function modifyStopOwned(options) {
  paperGuard();
  const { intent, clientId, ownershipLedgerFile, guard = {}, connect = (id) => openSession(id), readHistory = readPusherExecutions, onPlan = () => {} } = options;
  let history;
  try { history = readHistory(ownershipLedgerFile, Date.now(), undefined, { allowIntradayGaps: true }); }
  catch (error) { stopRefusal("modify-stop ownership history is unavailable or incomplete", error); }
  let session;
  try { session = await connect(clientId); }
  catch (error) { stopRefusal("modify-stop executor broker session is unavailable", error); }
  const checkedOptions = { ...options, guard };
  let sent = false;
  let onOrder;
  try {
    let checked = stopPreflight(session, history, checkedOptions);
    let resolved;
    try { resolved = await resolveStock(session, intent.symbol); }
    catch (error) { stopRefusal("modify-stop stock contract lookup failed", error); }
    try { assertContract(resolved.contract, checked.stop); }
    catch (error) { stopRefusal("modify-stop resolved contract does not match the stop", error); }
    checkedOptions.minTick = resolved.minTick;
    try { await freshMarks(session, { conId: checked.stop.conId, lastOrCloseOnly: true }); }
    catch (error) { stopRefusal("modify-stop fresh last/close snapshot failed", error); }
    checked = stopPreflight(session, history, checkedOptions, { markRequired: true });
    const { stop, details, mark } = checked;
    const modification = { orderId: stop.orderId, clientId, conId: stop.conId, symbol: stop.symbol, parentId: stop.parentId, action: stop.action, quantity: stop.quantity, orderRef: stop.orderRef, account: stop.account, tif: stop.tif, from: stop.auxPrice, to: checked.price, mark, ...(checked.breakeven ? { breakeven: checked.breakeven } : {}) };
    onPlan(modification);
    // No await between final ownership/price/expiry checks and placeOrder.
    const final = stopPreflight(session, history, checkedOptions, { markRequired: true });
    if (final.stop !== stop || final.details !== details || final.price !== modification.to) stopRefusal("modify-stop order or breakeven changed during preflight");
    const acknowledgements = [];
    onOrder = (id, contract, order, state) => {
      if (Number(id) === stop.orderId && Number(order.clientId) === clientId) acknowledgements.push({ contract, order, status: String(state?.status || "") });
    };
    session.api.on(session.events.openOrder, onOrder);
    const statusOffset = session.state.statuses.length;
    before(session, details.contract, stop, intent, guard);
    sent = true;
    session.sideEffects = true;
    guard.onSend?.();
    session.api.placeOrder(stop.orderId, details.contract, { ...details.order, orderType: "STP", auxPrice: modification.to, transmit: true });
    await session.wait(3_000);
    const ack = acknowledgements.at(-1);
    if (!ack || Number(ack.contract.conId) !== stop.conId || String(ack.contract.symbol).toUpperCase() !== stop.symbol || ack.contract.secType !== stop.secType || ack.contract.currency !== stop.currency || ack.order.orderType !== "STP" || Number(ack.order.auxPrice) !== modification.to || ack.order.action !== stop.action || Number(ack.order.totalQuantity) !== stop.quantity || Number(ack.order.parentId) !== stop.parentId || ack.order.orderRef !== stop.orderRef || ack.order.account !== stop.account || ack.order.tif !== stop.tif || !["submitted", "presubmitted"].includes(ack.status.toLowerCase()) || !session.state.statuses.slice(statusOffset).some((row) => row.orderId === stop.orderId && (row.clientId === undefined || row.clientId === clientId))) throw new Error("missing or changed-price broker modification acknowledgement");
    const statuses = acceptance(session, [stop.orderId], { quantities: { [stop.orderId]: stop.quantity }, clientId, symbol: stop.symbol });
    if (statuses[0].filled !== 0) throw new Error("partial or filled broker modification acknowledgement");
    const evidence = ownershipEvidence(session, history, checkedOptions);
    return { modification: { ...modification, statuses }, executions: evidence.executions, ownershipExecutions: evidence.attributed, ownershipSnapshot: session.state, openOrders: publicSnapshot(session.state, { ...options.attribution, executions: evidence.attributed, ownership: options.ownership, executorClientId: clientId }).openOrders };
  } catch (error) { if (sent) throw uncertain(error); throw error; }
  finally {
    try { if (onOrder) session.api.off(session.events.openOrder, onOrder); }
    catch (error) {
      // Once sent, preserve success or the original uncertain outcome.
      if (!sent) throw error;
      try { console.error(JSON.stringify({ event: "modify_stop_listener_cleanup_failed" })); } catch {}
    } finally { session.close(); }
  }
}

// Absence is evidence only after both broker streams complete in this session.
// Do not reuse the cached openOrders array: IB does not remove old rows itself.
async function cancellationSnapshot(session, clientId, confirmed, checkSnapshot = () => cleanSnapshot(session)) {
  const orders = [], executions = [];
  const requestId = 883000 + (clientId % 10000);
  let ordersEnd = false, executionsEnd = false;
  const onOrder = (id, _contract, order) => { orders.push({ orderId: Number(id), clientId: Number(order.clientId) }); };
  const onOrdersEnd = () => { ordersEnd = true; };
  const onExecution = (id, _contract, execution) => {
    if (Number(id) === requestId && execution.acctNumber === ACCOUNT) executions.push(execution);
  };
  const onExecutionsEnd = (id) => { if (Number(id) === requestId) executionsEnd = true; };
  const listeners = [[session.events.openOrder, onOrder], [session.events.openOrderEnd, onOrdersEnd], [session.events.execDetails, onExecution], [session.events.execDetailsEnd, onExecutionsEnd]];
  for (const [event, listener] of listeners) session.api.on(event, listener);
  try {
    session.api.reqAllOpenOrders();
    session.api.reqExecutions(requestId, { acctCode: ACCOUNT });
    const start = Date.now();
    while ((!ordersEnd || !executionsEnd) && !confirmed() && Date.now() - start < 3000) await session.wait(100);
    checkSnapshot();
    return { orders, executions, complete: ordersEnd && executionsEnd };
  } finally {
    for (const [event, listener] of listeners) session.api.off(event, listener);
  }
}

async function cancelOwnedOrders(orders, options) {
  const { desk, ownershipClientIds, executorClientId, intent, guard, connect, history, attribution = {} } = options;
  const candidates = orders.filter((row) => belongsToDesk(row, desk, ownershipClientIds, executorClientId, attribution) && working(row));
  // Validate the complete candidate set before the first cancellation.
  for (const row of candidates) assertContract(row, row);
  const cancelled = [];
  let sent = false;
  try {
    for (const clientId of [...new Set(candidates.map((row) => row.clientId))]) {
      const session = await connect(clientId, { ordersOnly: intent.action === "cancel" && clientId === executorClientId });
      try {
        cleanSnapshot(session);
        const statusOffset = session.state.statuses.length;
        const cancellationOffset = session.state.cancellations.length;
        if (history && (intent.action !== "cancel" || clientId !== executorClientId)) freshExecutionSnapshot(session, history.coverage);
        for (const order of candidates.filter((row) => row.clientId === clientId)) {
          const current = session.state.openOrders.find((row) => row.orderId === order.orderId && row.clientId === clientId);
          if (!current || !working(current) || !belongsToDesk(current, desk, ownershipClientIds, executorClientId, attribution) || normalizeOrderRef(current.orderRef) !== normalizeOrderRef(order.orderRef)) throw new Error("cancel ownership/order changed during reconciliation");
          const resolved = await resolveStock(session, current.symbol);
          assertContract(resolved.contract, order);
          const status = [...session.state.statuses].reverse().find((row) => row.orderId === order.orderId && (row.clientId === undefined || row.clientId === clientId));
          const fill = session.state.executions.some((row) => Number(row.execution.orderId) === order.orderId && Number(row.execution.clientId) === clientId);
          if ((intent.action === "cancel") && ((clientId !== executorClientId && fill) || !status || !["presubmitted", "submitted", "pendingsubmit"].includes(status.status.toLowerCase()) || !Number.isFinite(status.filled) || status.filled !== 0 || status.remaining !== current.quantity)) throw new Error("cancel requires explicit evidence of a working unfilled order");
          if (history && (intent.action !== "cancel" || clientId !== executorClientId)) freshExecutionSnapshot(session, history.coverage);
          before(session, current, order, intent, guard);
          sent = true;
          guard.onSend?.();
          session.api.cancelOrder(order.orderId);
          cancelled.push({ orderId: order.orderId, symbol: order.symbol, clientId, orderRef: order.orderRef });
        }
        await session.wait(2_000);
        const requested = cancelled.filter((row) => row.clientId === clientId);
        // A parent can auto-cancel its child before our child request reaches IB.
        // Defer these target-only errors until every cancellation below is proven;
        // never mark them informational for other broker operations.
        const checkCancellationSnapshot = () => {
          const errors = blockingErrors(session).filter((error) => !([161, 10147].includes(error.code) && requested.some((order) => order.orderId === error.reqId)));
          if (errors.length || !session.state.gateway || session.state.account !== ACCOUNT) throw new Error("broker errors during cancellation");
        };
        checkCancellationSnapshot();
        let snapshot;
        for (const order of requested) {
          const confirmed = () => {
            const statuses = session.state.statuses.slice(statusOffset).filter((row) => row.orderId === order.orderId && (row.clientId === undefined || row.clientId === clientId));
            const filled = statuses.some((row) => row.filled > 0 || row.status.toLowerCase() === "filled") || session.state.executions.some((row) => Number(row.execution.orderId) === order.orderId && Number(row.execution.clientId) === clientId);
            if (intent.action === "cancel" && filled) throw new Error("cancellation acknowledgement has a fill");
            const status = statuses.at(-1);
            return Boolean(status && ["cancelled", "apicancelled"].includes(status.status.toLowerCase()) && (intent.action !== "cancel" || Number.isFinite(status.filled) && status.filled === 0)) || session.state.cancellations.slice(cancellationOffset).some((row) => row.orderId === order.orderId && row.clientId === clientId);
          };
          if (confirmed()) continue;
          snapshot ||= await cancellationSnapshot(session, clientId, confirmed, checkCancellationSnapshot);
          if (snapshot.executions.some((row) => Number(row.orderId) === order.orderId && Number(row.clientId) === clientId)) throw new Error("cancellation acknowledgement has a fill");
          if (confirmed()) continue;
          if (!snapshot.complete) throw new Error("cancellation reconciliation callbacks incomplete");
          if (snapshot.orders.some((row) => row.orderId === order.orderId && row.clientId === clientId)) throw new Error("cancellation acknowledgement missing or partial");
        }
        checkCancellationSnapshot();
      } finally { session.close(); }
    }
    return cancelled;
  } catch (error) { if (sent) throw uncertain(error); throw error; }
}

async function preflightOrders(session, orders) {
  for (const order of orders) {
    assertContract(order, order);
    const resolved = await resolveStock(session, order.symbol);
    assertContract(resolved.contract, order);
  }
}

async function cancelDeskOrders(options) {
  const { desk, clientId, reconClientId, ownershipClientIds, ownership, stateExecutions, ownershipLedgerFile, intent, guard, connect, readHistory, onPlan, attribution = {} } = options;
  let selected;
  let executions = mergeExecutions(stateExecutions || []);
  let ownershipExecutions;
  let ownershipSnapshot;
  const recon = await connect(reconClientId, { ordersOnly: true });
  try {
    cleanSnapshot(recon);
    selected = recon.state.openOrders.filter((row) => (!intent.symbol || row.symbol === intent.symbol) && (intent.orderId ? row.orderId === intent.orderId : normalizeOrderRef(row.orderRef) === intent.orderRef));
    if (!selected.length || selected.some((row) => !working(row) || !belongsToDesk(row, desk, ownershipClientIds, clientId, attribution))) throw new Error("cancel target is not this desk's working order");
    await preflightOrders(recon, selected);
  } finally { recon.close(); }
  // Only legacy cancellations need position history. Client 705 ownership is
  // established by the live order's desk tag and explicit zero-filled status.
  let history;
  if (selected.some((row) => row.clientId !== clientId)) {
    history = readHistory(ownershipLedgerFile, Date.now(), undefined, { allowIntradayGaps: true });
    const evidence = await connect(reconClientId);
    try {
      const ownedEvidence = ownershipEvidence(evidence, history, options);
      executions = ownedEvidence.executions;
      ownershipExecutions = ownedEvidence.attributed;
      ownershipSnapshot = { account: evidence.state.account, positions: evidence.state.positions };
      reconcileDeskPositions(ownershipExecutions, evidence.state, ownership, clientId, { conId: intent.symbol ? selected[0].conId : undefined, attribution });
    } finally { evidence.close(); }
  }
  onPlan({ clientId, orderRef: intent.orderRef || null, closing: [], cancellationTargets: selected.map((row) => ({ orderId: row.orderId, clientId: row.clientId, orderRef: row.orderRef, quantity: row.quantity, ...(row.permId ? { permId: row.permId } : {}) })) });
  const cancelled = await cancelOwnedOrders(selected, { desk, ownershipClientIds, executorClientId: clientId, intent, guard, connect, history, attribution });
  return { desk, cancelled, flattened: [], executions, ownershipExecutions, ownershipSnapshot };
}

export async function flattenOwned(options) {
  paperGuard();
  const { desk, clientId, ownershipClientIds, ownership = { [desk]: ownershipClientIds }, stateExecutions, ownershipLedgerFile, intent, guard = {}, connect = (id, sessionOptions) => openSession(id, 20_000, sessionOptions), readHistory = readPusherExecutions, reconClientId = 700, onPlan = () => {}, attribution = {} } = options;
  if (intent.action === "cancel") return cancelDeskOrders({ ...options, ownership, guard, connect, readHistory, reconClientId, onPlan });
  let history = [];
  let historyError;
  try { history = readHistory(ownershipLedgerFile, Date.now(), undefined, { allowIntradayGaps: true }); }
  catch (error) { historyError = error; }
  let executions;
  let ownershipExecutions;
  let ownershipSnapshot;
  let orders;
  let owned;
  let targetConId;
  const inScope = (row) => targetConId === undefined || row.conId === targetConId;
  const reconcile = (session) => {
    cleanSnapshot(session);
    if (historyError) throw historyError;
    const evidence = ownershipEvidence(session, history, options);
    executions = evidence.executions;
    ownershipExecutions = evidence.attributed;
    ownershipSnapshot = { account: session.state.account, positions: session.state.positions };
    reconcileDeskPositions(ownershipExecutions, session.state, ownership, clientId, { capSingleDesk: true, conId: targetConId, attribution });
    return reconcileOwned(ownershipExecutions, session.state, desk, ownershipClientIds, clientId, targetConId, attribution);
  };
  const recon = await connect(reconClientId);
  try {
    if (intent.symbol) targetConId = (await resolveStock(recon, intent.symbol)).contract.conId;
    owned = reconcile(recon);
    orders = recon.state.openOrders.filter(inScope);
    await preflightOrders(recon, orders.filter((row) => belongsToDesk(row, desk, ownershipClientIds, clientId, attribution) && working(row) && !KEEP.includes(row.symbol)));
    for (const position of owned) {
      assertContract(position, position);
      const resolved = await resolveStock(recon, position.symbol);
      assertContract(resolved.contract, position);
      if (!Number.isSafeInteger(Math.abs(position.quantity))) throw new Error("owned stock quantity is not an integer");
    }
  } finally { recon.close(); }
  const selected = orders.filter((row) => !KEEP.includes(row.symbol));
  onPlan({ clientId, orderRef: intent.orderRef || null, closing: owned.map((row) => ({ conId: row.conId, symbol: row.symbol, quantity: Math.abs(row.quantity), side: row.quantity > 0 ? "SELL" : "BUY" })), cancellationTargets: selected.filter((row) => belongsToDesk(row, desk, ownershipClientIds, clientId, attribution) && working(row)).map((row) => ({ orderId: row.orderId, clientId: row.clientId, orderRef: row.orderRef, quantity: row.quantity, ...(row.permId ? { permId: row.permId } : {}) })) });
  const cancelled = await cancelOwnedOrders(selected, { desk, ownershipClientIds, executorClientId: clientId, intent, guard, connect, history: historyError ? undefined : history, attribution });
  let sideEffects = cancelled.length > 0;
  let closingSaveError;
  try {
    const confirmation = await connect(reconClientId);
    try {
      if (confirmation.state.openOrders.some((row) => inScope(row) && working(row) && !KEEP.includes(row.symbol) && belongsToDesk(row, desk, ownershipClientIds, clientId, attribution))) throw new Error("owned working orders remain after cancellation; flatten refused");
      owned = reconcile(confirmation);
    } finally { confirmation.close(); }
    const placed = [];
    const statuses = [];
    if (owned.length) {
      const session = await connect(clientId);
      try {
        owned = reconcile(session);
        onPlan({ clientId, orderRef: intent.orderRef, closing: owned.map((row) => ({ conId: row.conId, symbol: row.symbol, quantity: Math.abs(row.quantity), side: row.quantity > 0 ? "SELL" : "BUY" })) });
        let nextId = session.state.nextId;
        if (!Number.isSafeInteger(nextId) || nextId <= 0 || nextId + owned.length > 2147483647) throw new Error("broker order IDs unavailable");
        for (const position of owned) {
          const resolved = await resolveStock(session, position.symbol);
          const expected = { symbol: position.symbol, conId: position.conId };
          freshExecutionSnapshot(session, history.coverage);
          before(session, resolved.contract, expected, intent, guard);
          if (!Number.isSafeInteger(Math.abs(position.quantity))) throw new Error("owned stock quantity is not an integer");
          const orderId = nextId++;
          sideEffects = true;
          guard.onSend?.();
          session.api.placeOrder(orderId, resolved.contract, { account: ACCOUNT, action: position.quantity > 0 ? "SELL" : "BUY", totalQuantity: Math.abs(position.quantity), orderType: "MKT", tif: "DAY", outsideRth: false, orderRef: intent.orderRef, transmit: true });
          placed.push({ orderId, symbol: position.symbol, quantity: Math.abs(position.quantity), clientId });
          // Stops may already be cancelled. Keep closing and retry the full list on each leg.
          try { onPlan({ placedClosing: [...placed] }); }
          catch (error) {
            if (!closingSaveError || (error?.published === true && closingSaveError.published !== true)) closingSaveError = error;
          }
        }
        await session.wait(4_000);
        statuses.push(...acceptance(session, placed.map((row) => row.orderId), { filledOnly: true, quantities: Object.fromEntries(placed.map((row) => [row.orderId, row.quantity])) }));
        const evidence = ownershipEvidence(session, history, options);
        executions = evidence.executions;
        ownershipExecutions = evidence.attributed;
        ownershipSnapshot = { account: session.state.account, positions: session.state.positions };
      } finally { session.close(); }
    }
    if (closingSaveError) throw closingSaveError;
    return { desk, gateway: true, account: ACCOUNT, keepExcluded: KEEP, cancelled, flattened: placed, statuses, errors: [], executions, ownershipExecutions, ownershipSnapshot, ownershipComplete: true };
  } catch (error) {
    // A later broker failure must not mask a published ledger error.
    if (sideEffects) throw uncertain(closingSaveError ?? error);
    throw error;
  }
}

export function publicSnapshot(state, { executions = state.executions, ownership = {}, executorClientId, ownClientIds, foreignAlertSince, ownershipComplete = true } = {}) {
  const config = { ownership, executorClientId, ownClientIds, foreignAlertSince };
  const positions = ownershipComplete ? deskPositions(executions, ownership, executorClientId, state, config) : [];
  const attribution = (row) => activityAttribution(row, config);
  const known = new Map(executions.map((row) => [row.execution.execId, row]));
  const timeCache = new Map();
  return {
    gateway: state.gateway,
    gatewayStatus: state.gateway && state.account === ACCOUNT ? state.errors.some((row) => [1100, 2110].includes(row.code)) ? "upstream_unavailable" : state.errors.some((row) => !row.informational) ? "degraded" : "api_ready" : "unavailable",
    account: state.account, paperPort: PAPER_PORT, fxObservedAt: state.fxObservedAt,
    positions: state.positions.map((row) => ({ ...row, keep: KEEP.includes(row.symbol), desks: positions.filter((position) => position.conId === row.conId) })),
    deskPositions: positions,
    ownershipComplete,
    marks: Object.entries(state.marks || {}).map(([conId, mark]) => ({ conId: Number(conId), ...mark, dataAgeSeconds: markDataAgeSeconds(mark) })),
    openOrders: state.openOrders.map((row) => ({ ...row, ...attribution(row), keep: KEEP.includes(row.symbol), legs: state.openOrders.filter((leg) => leg.parentId === (row.parentId || row.orderId)).map((leg) => ({ ...leg, ...attribution(leg) })) })),
    // Today's fills. One without a readable time may be from today, so it is listed and says so.
    executions: mergeExecutions(state.executions).map((row) => ({ row, day: newYorkExecutionDay(row.execution.time, timeCache) })).filter(({ day }) => day === null || day === newYorkDay()).map(({ row, day }) => ({ ...row, ...attribution(known.get(row.execution.execId) || row), orderRef: row.execution.orderRef || null, ...(day === null ? { timeUnreadable: true } : {}) })),
    pnlPerDesk: pnlPerDesk(executions, state.commissions || [], state.marks || {}, ownership, executorClientId, ownershipComplete, config, state),
    errors: state.errors,
  };
}

function executionDay(time) {
  const source = String(time || "");
  if (/^\d{4}-\d{2}-\d{2}T/.test(source) && Number.isFinite(Date.parse(source))) return newYorkDay(Date.parse(source));
  const match = source.match(/^(\d{4})(\d{2})(\d{2})[ -]/);
  return match ? `${match[1]}-${match[2]}-${match[3]}` : null;
}

// The New York day on which a fill happened, whatever the format of its time;
// null if the time cannot be read. The day in the text proves nothing: IB's
// hyphen format shows the UTC day.
function newYorkExecutionDay(time, timeCache) {
  const at = executionTimeMs(time, timeCache);
  return Number.isFinite(at) ? newYorkDay(at) : null;
}

function markDataAgeSeconds(mark, now = Date.now()) {
  // Receipt time is not data time. Only tick 88 dates a delayed last;
  // delayed close and bid/ask have no usable intraday timestamp here.
  const timestamp = mark.field === 68 ? Date.parse(mark.dataAt) : NaN;
  return Number.isFinite(timestamp) && timestamp <= now ? (now - timestamp) / 1000 : null;
}

export async function freshMarks(session, { conId, lastOrCloseOnly = false } = {}) {
  const events = session.events;
  const requests = new Map();
  const prices = new Map();
  const timestamps = new Map();
  const ended = new Set();
  const onPrice = (id, field, price) => {
    const row = requests.get(Number(id));
    if (!row || !(lastOrCloseOnly ? [4, 9, 68, 75] : [1, 2, 4, 9, 66, 67, 68, 75]).includes(Number(field)) || !Number.isFinite(Number(price)) || Number(price) <= 0) return;
    const quote = prices.get(Number(id)) || {};
    quote[Number(field)] = { price: Number(price), receivedAt: new Date().toISOString() };
    prices.set(Number(id), quote);
  };
  const onString = (id, field, value) => {
    if (!requests.has(Number(id)) || Number(field) !== 88) return;
    const seconds = Number(value);
    timestamps.set(Number(id), Number.isSafeInteger(seconds) && seconds > 0 && seconds * 1000 <= Date.now() ? new Date(seconds * 1000).toISOString() : null);
  };
  const onEnd = (id) => { if (requests.has(Number(id))) ended.add(Number(id)); };
  session.api.on(events.tickPrice, onPrice);
  session.api.on(events.tickString, onString);
  session.api.on(events.tickSnapshotEnd, onEnd);
  try {
    session.state.markRequests ||= new Map();
    session.api.reqMarketDataType(3);
    for (const row of session.state.positions.filter((row) => row.position !== 0 && !KEEP.includes(row.symbol) && (conId === undefined || row.conId === conId))) {
      const id = 882000 + session.state.markRequests.size;
      requests.set(id, row);
      session.state.markRequests.set(id, { symbol: row.symbol, conId: row.conId });
      delete session.state.marks[row.conId];
      // Snapshot quotes are in the contract's native currency. Account-level
      // PnL/value callbacks cannot safely be treated as native prices.
      session.api.reqMktData(id, { conId: row.conId, symbol: row.symbol, secType: row.secType, exchange: "SMART", currency: row.currency }, "", true, false);
    }
    const start = Date.now();
    while (ended.size < requests.size && Date.now() - start < 3000) await session.wait(100);
    for (const [id, row] of requests) {
      const quote = prices.get(id);
      const field = [68, 4, 75, 9].find((field) => quote?.[field]);
      const bidField = quote?.[66] && quote?.[67] ? 66 : 1;
      const askField = bidField === 66 ? 67 : 2;
      const midpoint = quote?.[bidField] && quote?.[askField] && quote[askField].price >= quote[bidField].price;
      const useMidpoint = !lastOrCloseOnly && midpoint;
      const price = lastOrCloseOnly ? ended.has(id) ? quote?.[field]?.price : undefined : midpoint ? (quote[bidField].price + quote[askField].price) / 2 : quote?.[field]?.price;
      if (Number.isFinite(price) && price > 0) {
        const delayed = lastOrCloseOnly || !midpoint ? [68, 75].includes(field) : bidField === 66;
        const receivedAt = useMidpoint ? [quote[bidField].receivedAt, quote[askField].receivedAt].sort().at(-1) : quote[field].receivedAt;
        const mark = { symbol: row.symbol, price, currency: row.currency, observedAt: receivedAt, receivedAt, delayed, source: delayed ? "delayed" : "live", field: useMidpoint ? "midpoint" : field, ...(useMidpoint ? { fields: [bidField, askField] } : {}), dataAt: !useMidpoint && field === 68 ? timestamps.get(id) || null : null };
        mark.dataAgeSeconds = markDataAgeSeconds(mark);
        session.state.marks[row.conId] = mark;
        if (delayed && ended.has(id)) {
          session.state.markRequests.get(id).delayedReceived = true;
          for (const error of session.state.errors) if (error.scope === "mark" && error.reqId === id && [354, 10089, 10167].includes(error.code)) error.informational = true;
        }
      }
    }
  } finally {
    for (const id of requests.keys()) {
      session.state.markRequests.get(id).cancelling = true;
      session.api.cancelMktData(id);
    }
    session.api.off(events.tickPrice, onPrice);
    session.api.off(events.tickString, onString);
    session.api.off(events.tickSnapshotEnd, onEnd);
  }
}

export function pnlPerDesk(executions, commissions, marks, ownership, clientId, ownershipComplete = true, attribution = {}, snapshot) {
  if (!ownershipComplete) return Object.fromEntries(DESKS.map((desk) => [desk, { realized: null, unrealized: null, status: "unavailable", reason: "complete ownership history unavailable" }]));
  const fees = new Map(commissions.map((row) => [row.execId, row]));
  const today = newYorkDay();
  // The flat rule of deskPositions: every broker-confirmed flat ends the FIFO
  // book. A lot still open then was closed outside its desk: it is not held any
  // more, and its result is in no desk's figures. If only the fills show a flat
  // while such a lot was open, nobody can tell which book is right.
  const flats = confirmedFlats(executions, snapshot, ACCOUNT, clientId, attribution);
  const timeCache = new Map();
  return Object.fromEntries(DESKS.map((desk) => {
    const books = new Map();
    const currencies = new Set();
    let realized = 0;
    let dayFees = 0;
    let unrealized = 0;
    let feesComplete = true;
    let marksComplete = true;
    let pricesComplete = true;
    let lotsComplete = true;
    let flatsConfirmed = true;
    let timesComplete = true;
    // Broker and pusher write the same instant in different formats, so sort by
    // instant. IB times have second precision; within one second the execution
    // ID decides, whatever order the sources delivered.
    const rows = mergeExecutions(executions).filter((row) => row.execution.acctNumber === ACCOUNT && !KEEP.includes(row.contract.symbol) && belongsToDesk(row, desk, ownership[desk] || [], clientId, attribution)).map((row) => ({ ...row, at: executionTimeMs(row.execution.time, timeCache) })).sort((a, b) => a.at - b.at || String(a.execution.execId).localeCompare(String(b.execution.execId)));
    for (const row of rows) {
      const { contract, execution, at } = row;
      currencies.add(contract.currency);
      if (!Number.isFinite(at)) { timesComplete = false; continue; }
      const day = newYorkDay(at);
      const price = Number(execution.price);
      if (!Number.isFinite(price) || price <= 0) { pricesComplete = false; continue; }
      const flat = flats?.after(row);
      const key = `${contract.conId}:${flat}`;
      const entry = books.get(key) || books.set(key, { conId: contract.conId, flat, book: [] }).get(key);
      const { book, unconfirmed } = entry;
      entry.unconfirmed = flats?.after(row, false);
      if (book.length && unconfirmed !== entry.unconfirmed) flatsConfirmed = false;
      const sign = ["BOT", "BUY"].includes(execution.side) ? 1 : -1;
      let quantity = Number(execution.shares) * sign;
      while (quantity && book.length && Math.sign(book[0].quantity) !== sign) {
        const lot = book[0];
        const matched = Math.min(Math.abs(quantity), Math.abs(lot.quantity));
        if (day === today) realized += (price - lot.price) * matched * Math.sign(lot.quantity);
        lot.quantity += matched * sign;
        quantity -= matched * sign;
        if (Math.abs(lot.quantity) < 1e-9) book.shift();
      }
      if (quantity) book.push({ quantity, price });
      if (day === today) {
        const fee = fees.get(execution.execId);
        if (!fee || fee.currency !== contract.currency || !Number.isFinite(Number(fee.commission))) feesComplete = false;
        else dayFees += Number(fee.commission);
      }
    }
    for (const { conId, flat, book, unconfirmed } of books.values()) {
      if (!book.length) continue;
      if (unconfirmed !== undefined) flatsConfirmed = false;
      if (flat !== undefined) { if (newYorkDay(flat * 1000) === today) lotsComplete = false; continue; }
      const mark = marks[conId];
      if (!mark || !Number.isFinite(mark.price) || mark.price <= 0) { marksComplete = false; continue; }
      for (const lot of book) unrealized += (mark.price - lot.price) * lot.quantity;
    }
    const singleCurrency = currencies.size <= 1;
    if (!timesComplete || !flatsConfirmed) return [desk, { day: today, currency: singleCurrency ? [...currencies][0] : null, realized: null, grossRealized: null, unrealized: null, status: "unavailable", reason: !timesComplete ? "execution times unavailable" : "the broker's position does not confirm a flat between the fills" }];
    return [desk, { day: today, currency: singleCurrency ? [...currencies][0] || "USD" : null, realized: singleCurrency && pricesComplete && feesComplete ? realized - dayFees : null, grossRealized: singleCurrency && pricesComplete ? realized : null, unrealized: singleCurrency && pricesComplete && marksComplete ? unrealized : null, status: singleCurrency && pricesComplete && feesComplete && marksComplete && lotsComplete ? "complete" : "unavailable", reason: !singleCurrency ? "mixed native currencies" : !pricesComplete ? "execution prices unavailable" : !feesComplete ? "commissions unavailable" : !marksComplete ? "fresh broker marks unavailable" : !lotsComplete ? "a lot was closed outside its desk today; its result is in no desk" : null }];
  }));
}
