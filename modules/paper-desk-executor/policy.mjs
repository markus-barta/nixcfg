import { createHash } from "node:crypto";

export const SCHEMA = "barta.paper-desk-intent.v2";
// The root-owned runtime env file is the single paper-account pin. No fallback.
export const ACCOUNT = process.env.IB_DESK_ACCOUNT;
if (typeof ACCOUNT !== "string" || ACCOUNT !== ACCOUNT.trim() || !/^DU[A-Z0-9]+$/.test(ACCOUNT)) {
  throw new Error("IB_DESK_ACCOUNT must configure a paper account");
}
export const PAPER_PORT = 4002;
export const KEEP = Object.freeze(["SXR8", "TSLA"]);
export const DESKS = Object.freeze(["j", "j2", "j3", "j4", "j5", "joe", "joel"]);
export const EXECUTOR_CLIENT_IDS = Object.freeze([700, 705]);
export const RETIRED_EXECUTOR_CLIENT_IDS = Object.freeze([701, 702, 703, 704, 706]);
const HOST_EXECUTOR_CLIENT_IDS = Object.freeze([...EXECUTOR_CLIENT_IDS, ...Object.values(JSON.parse(process.env.IB_DESK_CLIENT_IDS || "{}"))]);
export const FOREIGN_ALERT_SINCE = "2026-10-12T00:00:00Z";
// Stage-0 defaults. PAPER_DESK_BRAKES may raise per-desk newPerDay, concurrent
// and dailyRiskEur, plus fleetConcurrent and the fleet daily-risk ceiling.
// perNameRiskEur, notionalEur and the stop rules stay fixed.
export const LIMITS = Object.freeze({
  perNameRiskEur: 25,
  dailyRiskEur: 50,
  notionalEur: 15000,
  // Ceiling for all names together, checked at startup and not per order (OPS-1190).
  possibleGrossEur: 400000,
  newPerDay: 2,
  concurrent: 3,
  fleetConcurrent: 6,
  minStopFraction: 0.005,
  maxDelayedMarkAgeSeconds: 1200,
  fxSafetyBuffer: 1.02,
});

function fail(message, publicCode = "invalid_intent") {
  const error = new Error(message);
  error.publicCode = publicCode;
  throw error;
}

// A refusal that names its rule to the desk (OPS-816). The detail and numbers
// are sent out: use only the intent's own values, the desk's use and the limits.
function refuse(rule, detail, numbers = {}) {
  throw Object.assign(new Error(detail), { publicCode: "invalid_intent", publicRule: { rule, detail, ...numbers } });
}

// The per-name risk and the closest stop bound an order more tightly than
// notionalEur, at the order's own prices and up to the cent rounding.
const LARGEST_ORDER_EUR = Math.min(LIMITS.notionalEur, LIMITS.perNameRiskEur / LIMITS.minStopFraction);

const BRAKE_TOP_FIELDS = Object.freeze(["fleetConcurrent", "fleetDailyRiskEur", "desks"]);
const BRAKE_DESK_FIELDS = Object.freeze(["newPerDay", "concurrent", "dailyRiskEur"]);

function positiveInt(value, label) {
  if (!Number.isSafeInteger(value) || value <= 0) fail(`${label} must be a positive integer`, "invalid_brakes");
  return value;
}

function defaultDeskLimits() {
  return Object.freeze({
    newPerDay: LIMITS.newPerDay,
    concurrent: LIMITS.concurrent,
    dailyRiskEur: LIMITS.dailyRiskEur,
  });
}

// Absent or empty config keeps today's caps, including the account-wide EUR 50
// daily ceiling. A present document is fail-closed: unknown desks or fields,
// non-integers, and a fleet cap below any desk cap refuse startup.
export function parseBrakeOverrides(raw = process.env.PAPER_DESK_BRAKES) {
  if (raw === undefined || raw === "") {
    const desks = Object.fromEntries(DESKS.map((desk) => [desk, defaultDeskLimits()]));
    return Object.freeze({ fleetConcurrent: LIMITS.fleetConcurrent, fleetDailyRiskEur: LIMITS.dailyRiskEur, desks: Object.freeze(desks) });
  }
  if (typeof raw !== "string") fail("PAPER_DESK_BRAKES must be a JSON object", "invalid_brakes");
  let parsed;
  try { parsed = JSON.parse(raw); }
  catch { fail("PAPER_DESK_BRAKES is not valid JSON", "invalid_brakes"); }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) fail("PAPER_DESK_BRAKES must be an object", "invalid_brakes");
  const extra = Object.keys(parsed).filter((key) => !BRAKE_TOP_FIELDS.includes(key));
  if (extra.length) fail(`PAPER_DESK_BRAKES has unsupported field(s): ${extra.join(", ")}`, "invalid_brakes");
  const fleetConcurrent = parsed.fleetConcurrent === undefined ? LIMITS.fleetConcurrent : positiveInt(parsed.fleetConcurrent, "fleetConcurrent");
  // Counted at the order's own prices: a SELL that fills above the price used for
  // notional and later price moves are not part of this ceiling.
  if (fleetConcurrent * LARGEST_ORDER_EUR > LIMITS.possibleGrossEur) fail(`fleetConcurrent ${fleetConcurrent} allows more than EUR ${LIMITS.possibleGrossEur} in total`, "invalid_brakes");
  const fleetDailyRiskEur = parsed.fleetDailyRiskEur === undefined ? LIMITS.dailyRiskEur : positiveInt(parsed.fleetDailyRiskEur, "fleetDailyRiskEur");
  const desksIn = parsed.desks === undefined ? {} : parsed.desks;
  if (!desksIn || typeof desksIn !== "object" || Array.isArray(desksIn)) fail("PAPER_DESK_BRAKES desks must be an object", "invalid_brakes");
  const unknown = Object.keys(desksIn).filter((name) => !DESKS.includes(name));
  if (unknown.length) fail(`PAPER_DESK_BRAKES desk ${unknown.join(", ")} is not authorized`, "invalid_brakes");
  // Property names are the fixed desk literals. The parsed document is only
  // read through Object.hasOwn, so a config key cannot choose the write target.
  const readOverride = (desk) => {
    if (!Object.hasOwn(desksIn, desk)) return {};
    const override = desksIn[desk];
    if (!override || typeof override !== "object" || Array.isArray(override)) fail(`PAPER_DESK_BRAKES desk ${desk} must be an object`, "invalid_brakes");
    const deskExtra = Object.keys(override).filter((key) => !BRAKE_DESK_FIELDS.includes(key));
    if (deskExtra.length) fail(`PAPER_DESK_BRAKES desk ${desk} has unsupported field(s): ${deskExtra.join(", ")}`, "invalid_brakes");
    return {
      ...(Object.hasOwn(override, "newPerDay") ? { newPerDay: positiveInt(override.newPerDay, `${desk} newPerDay`) } : {}),
      ...(Object.hasOwn(override, "concurrent") ? { concurrent: positiveInt(override.concurrent, `${desk} concurrent`) } : {}),
      ...(Object.hasOwn(override, "dailyRiskEur") ? { dailyRiskEur: positiveInt(override.dailyRiskEur, `${desk} dailyRiskEur`) } : {}),
    };
  };
  const limitsFor = (desk) => {
    const override = readOverride(desk);
    const limits = Object.freeze({
      newPerDay: override.newPerDay ?? LIMITS.newPerDay,
      concurrent: override.concurrent ?? LIMITS.concurrent,
      dailyRiskEur: override.dailyRiskEur ?? LIMITS.dailyRiskEur,
    });
    if (limits.concurrent > fleetConcurrent) fail(`fleetConcurrent ${fleetConcurrent} is below ${desk} concurrent ${limits.concurrent}`, "invalid_brakes");
    if (limits.dailyRiskEur > fleetDailyRiskEur) fail(`fleet daily risk EUR ${fleetDailyRiskEur} is below ${desk} daily risk EUR ${limits.dailyRiskEur}`, "invalid_brakes");
    return limits;
  };
  const desks = Object.freeze({
    j: limitsFor("j"),
    j2: limitsFor("j2"),
    j3: limitsFor("j3"),
    j4: limitsFor("j4"),
    j5: limitsFor("j5"),
    joe: limitsFor("joe"),
    joel: limitsFor("joel"),
  });
  if (DESKS.some((desk) => !Object.hasOwn(desks, desk))) fail("brake desk table does not match DESKS", "invalid_brakes");
  return Object.freeze({ fleetConcurrent, fleetDailyRiskEur, desks });
}

let brakeConfig = parseBrakeOverrides();

export function loadBrakeOverrides(raw = process.env.PAPER_DESK_BRAKES) {
  const next = parseBrakeOverrides(raw);
  brakeConfig = next;
  return brakeConfig;
}

function deskLimits(desk) {
  return brakeConfig.desks[desk] || defaultDeskLimits();
}

const RESERVED_KEYS = new Set(["__proto__", "constructor", "prototype"]);

// Only desk identity is case-insensitive; preserve the date and thesis bytes.
export function normalizeOrderRef(value) {
  const [desk, ...segments] = String(value || "").split("|");
  return [desk.toLowerCase(), ...segments].join("|");
}

export function validateKey(value, kind) {
  if (typeof value !== "string" || RESERVED_KEYS.has(value.toLowerCase())) fail(`${kind} is invalid`);
  if (kind === "orderRef") value = normalizeOrderRef(value);
  const valid = kind === "intentId" ? /^[A-Za-z0-9][A-Za-z0-9._:-]{7,63}$/.test(value)
    : kind === "desk" ? DESKS.includes(value)
    : kind === "symbol" ? /^[A-Z][A-Z0-9.]{0,9}$/.test(value)
    : kind === "orderRef" ? /^[a-z0-9]+\|\d{6}\|[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/.test(value)
      && DESKS.includes(value.split("|")[0]) && !RESERVED_KEYS.has(value.split("|")[2].toLowerCase())
    : false;
  if (!valid) fail(`${kind} is invalid`);
  return value;
}

function object(value, label) {
  if (!value || typeof value !== "object" || Array.isArray(value)) fail(`${label} must be an object`);
  return value;
}

function exactKeys(value, allowed, label) {
  const extra = Object.keys(value).filter((key) => !allowed.includes(key));
  if (extra.length) fail(`${label} has unsupported field(s): ${extra.join(", ")}`, "unsupported_field");
}

function text(value, label, pattern) {
  if (typeof value !== "string" || !value.trim() || value !== value.trim()) fail(`${label} is invalid`);
  if (pattern && !pattern.test(value)) fail(`${label} is invalid`);
  return value;
}

function positive(value, label) {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) fail(`${label} must be positive`);
  return value;
}

function instant(value, label) {
  const source = text(value, label, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?(?:Z|[+-]\d{2}:\d{2})$/);
  const epoch = Date.parse(source);
  if (!Number.isFinite(epoch)) fail(`${label} is invalid`);
  return epoch;
}

export function stable(value) {
  if (Array.isArray(value)) return `[${value.map(stable).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${stable(value[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

export function digest(value) {
  return createHash("sha256").update(stable(value)).digest("hex");
}

export function newYorkDay(epoch = Date.now()) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/New_York",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date(epoch));
  const found = Object.fromEntries(parts.filter((part) => part.type !== "literal").map((part) => [part.type, part.value]));
  return `${found.year}-${found.month}-${found.day}`;
}

export function parseIntent(raw, now = Date.now()) {
  const value = object(raw, "intent");
  exactKeys(value, ["schema", "intentId", "desk", "action", "createdAt", "expiresAt", "order", "orderRef", "orderId", "symbol"], "intent");
  if (value.schema !== SCHEMA) fail(`schema must be ${SCHEMA}`, "invalid_schema");
  const intentId = validateKey(value.intentId, "intentId");
  const desk = text(value.desk, "desk").toLowerCase();
  if (!DESKS.includes(desk)) fail("desk is not authorized");
  validateKey(desk, "desk");
  const action = text(value.action, "action").toLowerCase();
  if (!["recon", "place", "flatten", "cancel", "modify-stop"].includes(action)) fail("action is not supported");
  const createdAt = instant(value.createdAt, "createdAt");
  const expiresAt = instant(value.expiresAt, "expiresAt");
  if (createdAt > now + 60_000) fail("createdAt is in the future");
  if (expiresAt <= now) fail("intent is expired");
  if (expiresAt - createdAt > 15 * 60_000) fail("intent validity exceeds 15 minutes");
  if (now - createdAt > 15 * 60_000) fail("intent is stale");
  if (!["place", "modify-stop"].includes(action) && value.order !== undefined) fail("order is allowed only for place", "invalid_order");
  let symbol;
  if (value.symbol !== undefined) {
    if (!["flatten", "cancel", "modify-stop"].includes(action)) fail("symbol is allowed only for flatten or cancel");
    symbol = validateKey(value.symbol, "symbol");
    if (KEEP.includes(symbol)) fail(`${symbol} is KEEP and can never be traded`, "keep_protected");
  }
  let orderRef;
  if (value.orderRef !== undefined) {
    orderRef = validateKey(value.orderRef, "orderRef");
    if (orderRef.split("|")[0] !== desk) fail("orderRef belongs to another desk");
  }
  if (["place", "flatten"].includes(action) && !orderRef) orderRef = `${desk}|${newYorkDay(createdAt).replaceAll("-", "").slice(2)}|${intentId}`;
  if (value.orderId !== undefined) {
    if (action === "modify-stop") { if (!Number.isSafeInteger(value.orderId) || value.orderId <= 0) fail("modify-stop orderId must be a positive integer"); }
    else if (action !== "cancel" || !Number.isSafeInteger(value.orderId) || value.orderId <= 0) fail("orderId is allowed only for cancel and must be positive");
  }
  if (action === "cancel" && Boolean(orderRef) === Boolean(value.orderId)) fail("cancel requires exactly one of orderRef or orderId");
  if (action === "modify-stop" && Boolean(orderRef) === Boolean(value.orderId)) fail("modify-stop requires exactly one of orderRef or orderId");
  if (!["place", "cancel", "flatten", "modify-stop"].includes(action) && orderRef) fail("orderRef is allowed only for place, flatten or cancel");
  let order = null;
  if (action === "modify-stop") {
    if (!symbol) fail("modify-stop requires symbol");
    order = object(value.order, "order");
    exactKeys(order, ["stopPrice", "breakeven"], "order");
    if (order.breakeven !== undefined) {
      if (order.breakeven !== true || order.stopPrice !== undefined) fail("breakeven requires true and no stopPrice");
      order = { breakeven: true };
    } else order = { stopPrice: positive(order.stopPrice, "stopPrice") };
  }
  if (action === "place") {
    order = object(value.order, "order");
    exactKeys(order, ["symbol", "side", "quantity", "limitPrice", "stopPrice", "currency", "entryType", "triggerPrice"], "order");
    const symbol = validateKey(order.symbol, "symbol");
    if (KEEP.includes(symbol)) fail(`${symbol} is KEEP and can never be traded`, "keep_protected");
    const side = text(order.side, "side").toUpperCase();
    if (!["BUY", "SELL"].includes(side)) refuse("side", "side must be BUY or SELL");
    if (!Number.isSafeInteger(order.quantity) || order.quantity <= 0) refuse("quantity", "quantity must be a positive integer", typeof order.quantity === "number" ? { quantity: order.quantity } : {});
    const limitPrice = positive(order.limitPrice, "limitPrice");
    const stopPrice = positive(order.stopPrice, "stopPrice");
    const entryType = order.entryType === undefined ? "LMT" : text(order.entryType, "entryType").toUpperCase();
    if (!["LMT", "STP_LMT"].includes(entryType)) fail("entryType must be LMT or STP_LMT");
    if (entryType === "LMT" && order.triggerPrice !== undefined) fail("triggerPrice requires STP_LMT");
    const triggerPrice = entryType === "STP_LMT" ? positive(order.triggerPrice, "triggerPrice") : limitPrice;
    if (entryType === "STP_LMT" && (side === "BUY" ? triggerPrice > limitPrice : triggerPrice < limitPrice)) refuse("trigger_side", "triggerPrice must be on the protected side of limitPrice", { triggerPrice, limitPrice });
    if ((side === "BUY" && stopPrice >= triggerPrice) || (side === "SELL" && stopPrice <= triggerPrice)) {
      refuse("stop_side", "stopPrice must protect the entry side", { stopPrice, entryPrice: triggerPrice });
    }
    const stopFraction = Math.abs(triggerPrice - stopPrice) / triggerPrice;
    if (stopFraction + Number.EPSILON < LIMITS.minStopFraction) refuse("min_stop_fraction", "protective stop must be at least 0.5% from entry", { value: Math.floor(stopFraction * 1e6) / 1e6, limit: LIMITS.minStopFraction });
    if (order.currency !== "USD") fail("only USD Stage-0 stocks are accepted");
    order = { symbol, side, quantity: order.quantity, limitPrice, stopPrice, currency: "USD", ...(entryType === "STP_LMT" ? { entryType, triggerPrice } : {}) };
  }
  return {
    schema: SCHEMA,
    intentId,
    desk,
    action,
    createdAt: new Date(createdAt).toISOString(),
    expiresAt: new Date(expiresAt).toISOString(),
    ...(order ? { order } : {}),
    ...(orderRef ? { orderRef } : {}),
    ...(value.orderId ? { orderId: value.orderId } : {}),
    ...(symbol ? { symbol } : {}),
  };
}

export function placementBudget(order, usdToEur) {
  if (typeof usdToEur !== "number" || !Number.isFinite(usdToEur) || usdToEur <= 0) refuse("fx_rate", "fresh IB USD/EUR rate is required");
  const bufferedFx = usdToEur * LIMITS.fxSafetyBuffer;
  const riskEur = Math.abs(order.limitPrice - order.stopPrice) * order.quantity * bufferedFx;
  // The limit is the worse fill for either side; notional uses the higher price.
  const notionalEur = Math.max(order.limitPrice, order.triggerPrice ?? order.limitPrice) * order.quantity * bufferedFx;
  return {
    riskEur: Math.ceil(riskEur * 100) / 100,
    notionalEur: Math.ceil(notionalEur * 100) / 100,
  };
}

function activeSymbols(snapshot) {
  const result = new Set();
  for (const row of snapshot.positions || []) {
    const symbol = String(row.symbol || "").toUpperCase();
    if (Number(row.position) !== 0 && !KEEP.includes(symbol)) result.add(symbol);
  }
  for (const row of snapshot.openOrders || []) {
    const symbol = String(row.symbol || "").toUpperCase();
    const status = String(row.status || "").toLowerCase();
    if (symbol && !KEEP.includes(symbol) && !["cancelled", "filled", "inactive"].includes(status)) result.add(symbol);
  }
  return result;
}

const cents = (value) => Math.round(value * 100) / 100;

export function brakeUsage(state, epoch = Date.now(), { blockOnInitDay = false } = {}) {
  const day = newYorkDay(epoch);
  const today = (state?.placements || []).filter((row) => row.day === day && row.status !== "rejected");
  const sumRisk = (rows) => cents(rows.reduce((sum, row) => sum + Number(row.riskEur || 0), 0));
  const dailyRiskEur = sumRisk(today);
  const initializedAt = Date.parse(state?.initializedAt);
  // Top-level newPerDay and concurrent stay the Stage-0 desk defaults so
  // existing readers, including the results producer, keep a positive finite
  // value. dailyRiskEur is the fleet sum and dailyRiskEurLimit is the fleet
  // ceiling. Each desk's live caps are on perDesk.
  return {
    day,
    newToday: today.length,
    newPerDay: LIMITS.newPerDay,
    newOrderLimitScope: "per_desk",
    concurrentObservedAt: state.concurrentObservedAt || null,
    dailyRiskEur,
    dailyRiskEurLimit: brakeConfig.fleetDailyRiskEur,
    perNameRiskEur: LIMITS.perNameRiskEur,
    notionalEur: LIMITS.notionalEur,
    concurrent: LIMITS.concurrent,
    fleetConcurrent: brakeConfig.fleetConcurrent,
    perDesk: Object.fromEntries(DESKS.map((desk) => {
      const limits = deskLimits(desk);
      const rows = today.filter((row) => row.desk === desk);
      return [desk, {
        newToday: rows.length,
        newPerDay: limits.newPerDay,
        concurrent: new Set([
          ...(state.ownershipComplete === false ? state.accountActiveSymbols || [] : []),
          ...(state.deskPositions || []).filter((row) => row.desk === desk && row.quantity !== 0 && !KEEP.includes(row.symbol)).map((row) => row.symbol),
          ...(state.activeOrders || []).filter((row) => row.desk === desk && !KEEP.includes(row.symbol) && !["filled", "cancelled", "inactive", "apicancelled"].includes(String(row.status).toLowerCase())).map((row) => row.symbol),
          ...(state.placements || []).filter((row) => row.desk === desk && ["reserved", "uncertain", "partial"].includes(row.status)).map((row) => row.symbol),
        ]).size,
        concurrentLimit: limits.concurrent,
        dailyRiskEur: sumRisk(rows),
        dailyRiskEurLimit: limits.dailyRiskEur,
      }];
    })),
    minStopFraction: LIMITS.minStopFraction,
    fxSafetyBuffer: LIMITS.fxSafetyBuffer,
    keep: KEEP,
    placementBlockedOnInitDay: blockOnInitDay && (!Number.isFinite(initializedAt) || newYorkDay(initializedAt) === day),
    ledgerInitializedAt: state?.initializedAt || null,
  };
}

export function evaluatePlacement(intent, snapshot, state, { halt = false, stockType, usdToEur, blockOnInitDay = false } = {}) {
  if (intent.action !== "place") fail("placement evaluation requires a place intent");
  if (halt) refuse("halt", "HALT is active: new orders are refused");
  if (!["COMMON", "ADR"].includes(String(stockType || "").toUpperCase())) refuse("contract_type", "contract is not proven to be a non-ETF stock");
  const budget = placementBudget(intent.order, usdToEur);
  const { quantity } = intent.order;
  if (budget.riskEur > LIMITS.perNameRiskEur) refuse("per_name_risk_eur", `per-name risk ${budget.riskEur} exceeds EUR ${LIMITS.perNameRiskEur}`, { value: budget.riskEur, limit: LIMITS.perNameRiskEur, quantity });
  if (budget.notionalEur > LIMITS.notionalEur) refuse("notional_eur", `notional ${budget.notionalEur} exceeds EUR ${LIMITS.notionalEur}`, { value: budget.notionalEur, limit: LIMITS.notionalEur, quantity });
  // Daily brakes are keyed from the host clock, never the caller-controlled timestamp.
  const day = newYorkDay();
  if (blockOnInitDay && (!Number.isFinite(Date.parse(state.initializedAt)) || newYorkDay(Date.parse(state.initializedAt)) === day)) {
    refuse("init_day", "new orders are refused on the ledger initialization day; prior daily risk is unproven");
  }
  const today = (state.placements || []).filter((row) => row.day === day && row.status !== "rejected");
  const limits = deskLimits(intent.desk);
  const deskToday = today.filter((row) => row.desk === intent.desk);
  if (deskToday.length >= limits.newPerDay) refuse("new_per_day", `daily new-order limit ${limits.newPerDay} reached`, { value: deskToday.length, limit: limits.newPerDay });
  const deskRisk = deskToday.reduce((sum, row) => sum + Number(row.riskEur || 0), 0);
  if (deskRisk + budget.riskEur > limits.dailyRiskEur) refuse("desk_daily_risk_eur", `desk daily risk would exceed EUR ${limits.dailyRiskEur}`, { value: cents(deskRisk + budget.riskEur), limit: limits.dailyRiskEur, quantity });
  const fleetRisk = today.reduce((sum, row) => sum + Number(row.riskEur || 0), 0);
  if (fleetRisk + budget.riskEur > brakeConfig.fleetDailyRiskEur) refuse("fleet_daily_risk_eur", `fleet daily risk would exceed EUR ${brakeConfig.fleetDailyRiskEur}`, { value: cents(fleetRisk + budget.riskEur), limit: brakeConfig.fleetDailyRiskEur, quantity });
  const symbols = activeSymbols(snapshot);
  if (symbols.has(intent.order.symbol)) refuse("piling", "symbol already has account position or working order; piling is refused");
  const deskSymbols = new Set((snapshot.deskPositions || []).filter((row) => row.desk === intent.desk && row.quantity !== 0 && !KEEP.includes(row.symbol)).map((row) => row.symbol));
  if (snapshot.ownershipComplete === false) for (const symbol of symbols) deskSymbols.add(symbol);
  for (const row of snapshot.openOrders || []) {
    if (row.desk === intent.desk && !KEEP.includes(row.symbol) && !["cancelled", "filled", "inactive", "apicancelled"].includes(String(row.status).toLowerCase())) deskSymbols.add(row.symbol);
  }
  for (const row of state.placements || []) {
    if (["reserved", "uncertain", "partial"].includes(row.status)) {
      symbols.add(row.symbol);
      if (row.desk === intent.desk) deskSymbols.add(row.symbol);
    }
  }
  if (symbols.has(intent.order.symbol)) refuse("piling", "symbol already has account position, working order or unresolved placement; piling is refused");
  if (deskSymbols.size >= limits.concurrent) refuse("desk_concurrent", `desk concurrent-name limit ${limits.concurrent} reached`, { value: deskSymbols.size, limit: limits.concurrent });
  if (symbols.size >= brakeConfig.fleetConcurrent) refuse("fleet_concurrent", `fleet concurrent-name limit ${brakeConfig.fleetConcurrent} reached`, { value: symbols.size, limit: brakeConfig.fleetConcurrent });
  if ((state.placements || []).some((row) => thesisKey(row.orderRef) === thesisKey(intent.orderRef) && ["reserved", "uncertain", "partial"].includes(row.status))) refuse("thesis_unresolved", "thesis has an unresolved intent; reconcile before retry");
  if ([...(state.intents || new Map())].some(([id, row]) => id !== intent.intentId && thesisKey(row.orderRef) === thesisKey(intent.orderRef) && ["claimed", "uncertain"].includes(row.status))) refuse("thesis_unresolved", "thesis has an unresolved intent; reconcile before retry");
  return { ...budget, day, concurrentBefore: symbols.size, usdToEur, fxSafetyBuffer: LIMITS.fxSafetyBuffer };
}

function correctionIdentity(execId) {
  const match = String(execId || "").match(/^(.*\.)(\d+)$/);
  if (!match || match[1] === ".") fail("execution ID has no correction revision");
  return { prefix: match[1], revision: BigInt(match[2]) };
}

// Reuse parsed seconds (including NaN) across ownership passes.
const executionSeconds = new Map();

function executionSecond(value, cache) {
  if (value === undefined || value === null) return null;
  const source = value instanceof Date && Number.isFinite(value.getTime()) ? value.toISOString() : String(value).trim();
  if (cache.has(source)) return cache.get(source);
  const saved = executionSeconds.get(source);
  if (saved !== undefined) { cache.set(source, saved); return saved; }
  let epoch = NaN;
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(source)) epoch = Date.parse(source);
  else {
    const match = source.match(/^(\d{4})(\d{2})(\d{2})([ -]+)(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:\s+(.+))?$/);
    if (match) {
      const expected = [match[1], match[2], match[3], match[5], match[6], match[7]].map(Number);
      // IB's hyphen format is UTC; unzoned legacy gateway times are New York local.
      const zone = match[8] || (match[4] === "-" ? "UTC" : "America/New_York");
      try {
        const format = new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
        const naive = Date.UTC(expected[0], expected[1] - 1, expected[2], expected[3], expected[4], expected[5]);
        const candidates = [];
        for (let offset = -14 * 60; offset <= 14 * 60; offset += 15) {
          const candidate = naive - offset * 60_000;
          const parts = Object.fromEntries(format.formatToParts(new Date(candidate)).filter((part) => part.type !== "literal").map((part) => [part.type, Number(part.value)]));
          if ([parts.year, parts.month, parts.day, parts.hour, parts.minute, parts.second].every((part, i) => part === expected[i])) candidates.push(candidate);
        }
        if (candidates.length === 1) epoch = candidates[0];
      } catch { /* Unsupported or ambiguous timestamps cannot prove an economic match. */ }
    }
  }
  const second = Number.isFinite(epoch) ? Math.floor(epoch / 1000) : NaN;
  // Bound both the number and length of retained broker strings.
  if (source.length <= 128) {
    if (executionSeconds.size >= 16_384) executionSeconds.delete(executionSeconds.keys().next().value);
    executionSeconds.set(source, second);
  }
  cache.set(source, second);
  return second;
}

export function executionTimeMs(value, cache = new Map()) {
  const second = executionSecond(value, cache);
  return Number.isFinite(second) ? second * 1000 : NaN;
}

function executionConflicts(left, right, timeCache) {
  const fields = [];
  const normalizedText = (value) => String(value || "").trim().toUpperCase();
  const numeric = (value) => {
    if (value === undefined || value === null) return null;
    const number = typeof value === "number" || (typeof value === "string" && value.trim()) ? Number(value) : NaN;
    return Number.isFinite(number) ? number : NaN;
  };
  const differs = (field, a, b) => { if (a !== b || Number.isNaN(a) || Number.isNaN(b)) fields.push(field); };
  const a = left.contract, b = right.contract;
  if (Number(a.conId) > 0 && Number(b.conId) > 0) differs("conId", Number(a.conId), Number(b.conId));
  else for (const field of ["symbol", "secType", "currency"]) {
    const first = normalizedText(a[field]), second = normalizedText(b[field]);
    if (!first || !second || first !== second) fields.push(field);
  }
  const side = (value) => ({ BOT: "BUY", BUY: "BUY", SLD: "SELL", SELL: "SELL" })[normalizedText(value)] || NaN;
  differs("side", side(left.execution.side), side(right.execution.side));
  differs("shares", numeric(left.execution.shares), numeric(right.execution.shares));
  const priceA = numeric(left.execution.price), priceB = numeric(right.execution.price);
  if (!(priceA === null && priceB === null) && !(priceA !== null && priceB !== null && Number.isFinite(priceA) && Number.isFinite(priceB) && Math.abs(priceA - priceB) < 1e-6)) fields.push("price");
  if (left.execution.clientId != null && right.execution.clientId != null) differs("clientId", numeric(left.execution.clientId), numeric(right.execution.clientId));
  differs("time", executionSecond(left.execution.time, timeCache), executionSecond(right.execution.time, timeCache));
  return fields;
}

export function mergeExecutions(...collections) {
  const latest = new Map();
  const timeCache = new Map();
  for (const row of collections.flat()) {
    if (!row?.contract || !row?.execution) fail("execution ledger row is malformed");
    const id = text(row.execution.execId, "execution execId");
    const identity = correctionIdentity(id);
    const prior = latest.get(identity.prefix);
    if (!prior || identity.revision > prior.identity.revision) latest.set(identity.prefix, { identity, row });
    else if (identity.revision === prior.identity.revision) {
      const fields = executionConflicts(prior.row, row, timeCache);
      if (fields.length) {
        console.error(`conflicting duplicate execution revision fields: ${fields.join(", ")}`);
        fail("conflicting duplicate execution revision");
      }
      // Callers supply retained history first and fresh broker snapshots last.
      const present = (value) => Object.fromEntries(Object.entries(value).filter(([, item]) => item != null));
      prior.row = { ...prior.row, ...row, contract: { ...prior.row.contract, ...present(row.contract) }, execution: { ...prior.row.execution, ...present(row.execution) } };
    }
  }
  return [...latest.values()].map(({ row }) => row);
}

// Only a matching same-session account position proves a flat boundary. Without
// that evidence there is no result. after(row) is the second of the first
// confirmed flat at or after a fill, undefined when the account was not flat since.
// after(row, false) is the same for a flat that the fills show but the broker's
// position contradicts.
export function confirmedFlats(executions, snapshot, account = ACCOUNT, executorClientId = null, attribution = {}) {
  if (snapshot?.account !== account || !Array.isArray(snapshot.positions) || snapshot.ownershipComplete === false) return null;
  const rows = mergeExecutions(executions);
  const contracts = new Map(), timeCache = new Map(), flats = new Map();
  for (const row of rows) {
    const { contract, execution } = row;
    const symbol = String(contract.symbol || "").toUpperCase(), conId = Number(contract.conId);
    if (execution.acctNumber !== account || KEEP.includes(symbol) || !Number.isSafeInteger(conId) || conId <= 0) continue;
    const group = contracts.get(conId) || { symbol, currency: String(contract.currency || "").toUpperCase(), valid: true, fills: [] };
    const needsAttribution = activityAttribution(row, { ...attribution, executorClientId }).needsAttribution;
    const second = executionSecond(execution.time, timeCache), shares = Number(execution.shares), side = String(execution.side || "").toUpperCase();
    const signed = ["BOT", "BUY"].includes(side) ? shares : ["SLD", "SELL"].includes(side) ? -shares : NaN;
    if (!Number.isFinite(second) || !Number.isFinite(shares) || shares <= 0 || !Number.isFinite(signed) || !/^[A-Z][A-Z0-9.]{0,9}$/.test(symbol) || String(contract.secType || "").toUpperCase() !== "STK" || group.symbol !== symbol || group.currency !== String(contract.currency || "").toUpperCase()) group.valid = false;
    group.fills.push({ second, signed, needsAttribution }); contracts.set(conId, group);
  }
  for (const [conId, group] of contracts) {
    if (!group.valid) continue;
    const actual = snapshot.positions.filter((row) => Number(row.conId) === conId);
    if (actual.length > 1 || actual.some((row) => row.symbol !== group.symbol || !Number.isFinite(row.position) || row.account && row.account !== account)) continue;
    group.fills.sort((a, b) => a.second - b.second);
    const seconds = [];
    let net = 0, foreignAtSecond = false;
    for (let i = 0; i < group.fills.length; i++) {
      if (i === 0 || group.fills[i - 1].second !== group.fills[i].second) foreignAtSecond = false;
      foreignAtSecond ||= group.fills[i].needsAttribution;
      net += group.fills[i].signed;
      // IB time has second precision; an intermediate fill cannot prove flat.
      // A foreign close cannot erase desk lots. An executor/admin close can
      // retire a legacy opening once the same-session broker confirms flatness.
      if (group.fills[i + 1]?.second !== group.fills[i].second && Math.abs(net) <= 1e-9 && !foreignAtSecond) seconds.push(group.fills[i].second);
    }
    flats.set(conId, { seconds, confirmed: Math.abs(net - (actual[0]?.position || 0)) <= 1e-9 });
  }
  function after({ contract, execution }, confirmed = true) {
    const group = execution.acctNumber === account && !KEEP.includes(String(contract.symbol || "").toUpperCase()) && flats.get(Number(contract.conId));
    return group && group.confirmed === confirmed ? group.seconds.find((second) => second >= executionSecond(execution.time, timeCache)) : undefined;
  }
  return { rows, after };
}

// Keep full history on malformed evidence or a mismatch so reconciliation stays closed.
export function ownershipSinceFlat(executions, ...evidence) {
  const flats = confirmedFlats(executions, ...evidence);
  return flats ? flats.rows.filter((row) => flats.after(row) === undefined) : executions;
}

export function ownedPositions(executions, ownershipClientIds, account = ACCOUNT, desk = null, executorClientId = null, snapshot, attribution = {}) {
  const clients = new Set(ownershipClientIds);
  const positions = new Map();
  for (const row of mergeExecutions(ownershipSinceFlat(executions, snapshot, account, executorClientId, attribution))) {
    const contract = row.contract;
    const execution = row.execution;
    if (execution.acctNumber !== account) continue;
    if (desk) {
      if (!belongsToDesk(row, desk, ownershipClientIds, executorClientId, attribution)) continue;
    } else if (!clients.has(Number(execution.clientId))) continue;
    const symbol = String(contract.symbol || "").toUpperCase();
    if (KEEP.includes(symbol)) continue;
    if (!/^[A-Z][A-Z0-9.]{0,9}$/.test(symbol) || !Number.isSafeInteger(Number(contract.conId)) || Number(contract.conId) <= 0) fail("owned contract identity is missing");
    if (String(contract.secType || "").toUpperCase() !== "STK") fail("owned execution is not stock");
    const side = String(execution.side || "").toUpperCase();
    const shares = positive(Number(execution.shares), "execution shares");
    const signed = ["BOT", "BUY"].includes(side) ? shares : ["SLD", "SELL"].includes(side) ? -shares : fail("execution side is invalid");
    const key = Number(contract.conId) > 0 ? `conId:${Number(contract.conId)}` : `${symbol}:${contract.currency}`;
    const prior = positions.get(key) || {
      conId: Number(contract.conId) || 0,
      symbol,
      currency: String(contract.currency || "").toUpperCase(),
      secType: "STK",
      quantity: 0,
      ...(desk ? { desk, orderRefs: [] } : {}),
    };
    if (prior.symbol !== symbol || prior.currency !== String(contract.currency || "").toUpperCase()) fail("conflicting contract identity");
    if (desk && execution.orderRef && !prior.orderRefs.includes(execution.orderRef)) prior.orderRefs.push(execution.orderRef);
    prior.quantity += signed;
    positions.set(key, prior);
  }
  return [...positions.values()].filter((row) => Math.abs(row.quantity) > 1e-9).sort((a, b) => a.symbol.localeCompare(b.symbol));
}

// Halt is host-local. Desks may set the file through the API. Clearing it is
// removing /var/lib/paper-desk-executor/HALT on hsb0. There is no remote halt.
// A file that is there halts, even an empty one; only a missing one does not (OPS-333).
export function activeHalt(localBody) {
  if (localBody === null || localBody === undefined) return { active: false, source: null };
  return { active: true, source: "local" };
}

export function activityAttribution(row, { ownership = {}, executorClientId, ownClientIds = HOST_EXECUTOR_CLIENT_IDS, foreignAlertSince = process.env.PAPER_DESK_FOREIGN_ALERT_SINCE || FOREIGN_ALERT_SINCE } = {}) {
  const activity = row.execution || row;
  const clientId = Number(activity.clientId);
  let taggedDesk = null;
  try { taggedDesk = validateKey(activity.orderRef, "orderRef").split("|")[0]; } catch { /* Not proof of ownership. */ }
  // Retired clients prove ownership only for timestamped pre-cutover fills,
  // never for working orders or fills with an unknown timestamp.
  const retiredBeforeCutover = row.execution && RETIRED_EXECUTOR_CLIENT_IDS.includes(clientId) && executionTimeMs(activity.time) < Date.parse(foreignAlertSince);
  const ownClient = retiredBeforeCutover || [...ownClientIds, executorClientId].some((id) => Number.isSafeInteger(id) && id > 0 && id === clientId);
  const reasons = [...(!ownClient ? ["outside_client"] : []), ...(!taggedDesk ? ["invalid_order_ref"] : [])];
  const foreign = reasons.length > 0;
  const keep = KEEP.includes(String(row.contract?.symbol || row.symbol || "").toUpperCase());
  const manual = row.execution && row.attribution?.method === "admin" && DESKS.includes(row.attribution.desk);
  const external = row.execution && row.attribution?.method === "external" && row.attribution.desk === null;
  const desk = external ? null : manual ? row.attribution.desk : foreign ? null : taggedDesk;
  const suggestedDesk = foreign ? taggedDesk || DESKS.find((name) => (ownership[name] || []).includes(clientId)) || null : null;
  return { desk, foreign, needsAttribution: foreign && !manual && !external && !keep, keep, suggestedDesk, reasons, method: external ? "external" : manual ? "admin" : "broker" };
}

export function belongsToDesk(row, desk, legacyClientIds, executorClientId, attribution = {}) {
  desk = typeof desk === "string" ? desk.toLowerCase() : null;
  if (!DESKS.includes(desk)) return false;
  return activityAttribution(row, { ...attribution, executorClientId }).desk === desk;
}

export function assertSideEffect(intent, { getHalt = () => ({ active: false }), now = Date.now } = {}) {
  if (!Number.isFinite(Date.parse(intent.expiresAt)) || Date.parse(intent.expiresAt) <= now()) fail("intent is expired before broker side effect");
  const halt = getHalt();
  if (intent.action === "place" && halt.active) refuse("halt", "HALT is active: new orders are refused");
  return halt;
}

export function thesisKey(ref) { const [desk, _date, thesis] = normalizeOrderRef(ref).split("|"); return thesis ? `${desk}|${thesis}` : ref; }
