#!/usr/bin/env node
// Self-contained desk client for the hsb0 paper desk executor: copy this one file.
import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";
const SCHEMA = "barta.paper-desk-intent.v2";
const DEFAULT_URL = "http://100.64.0.6:8470";
const FLAGS = new Set(["desk", "intent-id", "symbol", "side", "quantity", "limit", "stop", "currency", "order-ref", "order-id", "reason", "entry-type", "trigger", "breakeven"]);

function executorOrigin() {
  const configured = process.env.PAPER_DESK_EXECUTOR_ORIGIN ?? DEFAULT_URL;
  const match = /^http:\/\/100\.64\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2}):([1-9][0-9]{0,4})$/.exec(configured);
  if (!match || Number(match[1]) > 255 || Number(match[2]) > 255 || Number(match[3]) > 65535) fail("PAPER_DESK_EXECUTOR_ORIGIN must be an http://100.64.x.y:port origin");
  return configured;
}

function usage() {
  return [
    "usage: paper-intent <recon|place|modify-stop|flatten|cancel|status|health|halt> [options]",
    "  origin: http://100.64.0.6:8470 (PAPER_DESK_EXECUTOR_ORIGIN may select http://100.64.x.y:port)",
    "  --desk NAME --intent-id ID",
    "  --symbol SYM --side BUY|SELL --quantity N --limit N --stop N",
    "  place: --entry-type LMT|STP_LMT (default LMT); STP_LMT requires --trigger N",
    "  --symbol SYM (optional for flatten/cancel; omitted flatten covers all owned symbols)",
    "  --order-ref desk|yymmdd|thesis-id (place/cancel) --order-id N (cancel)",
    "  modify-stop --symbol SYM (--order-id N | --order-ref REF) (--stop N | --breakeven)",
    "  --reason TEXT",
  ].join("\n");
}

function fail(message) { const error = new Error(message); error.exitCode = 2; throw error; }
function refuse(_rule, detail) { fail(detail); }

// Mirrored verbatim from the executor's policy.mjs, so a copied file works anywhere
// and needs no executor setting such as the paper account; server.test.mjs checks
// the parity. The executor validates every intent again and stays authoritative.
const KEEP = Object.freeze(["SXR8", "TSLA"]);
const DESKS = Object.freeze(["j", "j2", "j3", "j4", "j5", "joe", "joel"]);
const LIMITS = Object.freeze({ minStopFraction: 0.005 });
const RESERVED_KEYS = new Set(["__proto__", "constructor", "prototype"]);

// Only desk identity is case-insensitive; preserve the date and thesis bytes.
function normalizeOrderRef(value) {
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

function newYorkDay(epoch = Date.now()) {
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

function args(argv) {
  const parsed = new Map();
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index];
    if (!token.startsWith("--") || token.length < 3) fail(`unexpected argument ${token}`);
    const key = token.slice(2);
    if (!FLAGS.has(key)) fail(`unsupported option --${key}`);
    if (parsed.has(key)) fail(`duplicate option --${key}`);
    if (key === "breakeven") { parsed.set(key, true); continue; }
    const value = argv[++index];
    if (value === undefined || value.startsWith("--")) fail(`missing value for --${key}`);
    parsed.set(key, value);
  }
  return parsed;
}
function required(parsed, key) {
  const value = parsed.get(key);
  if (typeof value !== "string" || !value.trim()) fail(`--${key} is required`);
  return value.trim();
}
function positiveNumber(parsed, key) {
  const value = Number(required(parsed, key));
  if (!Number.isFinite(value) || value <= 0) fail(`--${key} must be a positive number`);
  return value;
}
function intentEnvelope(parsed, action) {
  const now = Date.now();
  const intent = { schema: SCHEMA, intentId: validateKey(required(parsed, "intent-id"), "intentId"), desk: validateKey(required(parsed, "desk").toLowerCase(), "desk"), action, createdAt: new Date(now - 1000).toISOString(), expiresAt: new Date(now + 300000).toISOString() };
  if (action !== "place" && (parsed.has("entry-type") || parsed.has("trigger"))) fail("entry options require place");
  if (action !== "modify-stop" && parsed.has("breakeven")) fail("--breakeven requires modify-stop");
  if (action === "place") {
    const quantity = Number(required(parsed, "quantity"));
    if (!Number.isSafeInteger(quantity) || quantity <= 0) fail("--quantity must be a positive integer");
    intent.order = { symbol: validateKey(required(parsed, "symbol").toUpperCase(), "symbol"), side: required(parsed, "side").toUpperCase(), quantity, limitPrice: positiveNumber(parsed, "limit"), stopPrice: positiveNumber(parsed, "stop"), currency: (parsed.get("currency") || "USD").toUpperCase() };
    if (parsed.has("entry-type")) intent.order.entryType = required(parsed, "entry-type").toUpperCase();
    if (parsed.has("trigger")) intent.order.triggerPrice = positiveNumber(parsed, "trigger");
  }
  if (parsed.get("order-ref")) intent.orderRef = validateKey(parsed.get("order-ref"), "orderRef");
  if (["flatten", "cancel"].includes(action) && parsed.has("symbol")) intent.symbol = validateKey(required(parsed, "symbol").toUpperCase(), "symbol");
  if (parsed.get("order-id")) intent.orderId = positiveNumber(parsed, "order-id");
  if (action === "modify-stop") {
    for (const key of parsed.keys()) if (!["desk", "intent-id", "symbol", "order-id", "order-ref", "stop", "breakeven"].includes(key)) fail(`unsupported option --${key} for modify-stop`);
    intent.symbol = validateKey(required(parsed, "symbol").toUpperCase(), "symbol");
    if (parsed.has("breakeven") && parsed.has("stop")) fail("--breakeven cannot be combined with --stop");
    intent.order = parsed.has("breakeven") ? { breakeven: true } : { stopPrice: positiveNumber(parsed, "stop") };
    return parseIntent(intent);
  }
  return parseIntent(intent);
}

export async function runClient(argv, { fetch: fetchImpl = globalThis.fetch, write = (line) => console.log(line), writeError = (line) => console.error(line) } = {}) {
  try {
    const [command, ...rest] = argv;
    if (!command || command === "--help" || command === "-h") fail(usage());
    const parsed = args(rest);
    if (command !== "place" && (parsed.has("entry-type") || parsed.has("trigger"))) fail("entry options require place");
    if (command !== "modify-stop" && parsed.has("breakeven")) fail("--breakeven requires modify-stop");
    const root = executorOrigin();
    let route; let method = "GET"; let body; let intentId;
    if (command === "health") route = "/v1/health";
    else if (command === "halt") { route = "/v1/halt"; method = "POST"; body = parsed.get("reason") ? { reason: parsed.get("reason") } : {}; }
    else if (command === "status") { route = "/v1/intents"; intentId = validateKey(required(parsed, "intent-id"), "intentId"); }
    else if (["recon", "flatten", "place", "cancel", "modify-stop"].includes(command)) { route = "/v1/intents"; method = "POST"; body = intentEnvelope(parsed, command); }
    else fail(usage());
    const target = new URL(route, root);
    if (intentId) target.searchParams.set("intentId", intentId);
    const response = await fetchImpl(target.href, { method, redirect: "error", headers: { accept: "application/json", "content-type": "application/json" }, ...(body === undefined ? {} : { body: JSON.stringify(body) }), signal: AbortSignal.timeout(180000) });
    const text = await response.text();
    let result;
    try { result = JSON.parse(text); } catch { result = { status: "rejected", reason: text.slice(0, 500) }; }
    write(JSON.stringify(result));
    if (result.resultCompacted === true) writeError("Recon snapshot omitted: this is a compact receipt. Request a new recon intent ID for positions, open orders and executions.");
    return response.ok && ["ok", "halted"].includes(result.status) ? 0 : 1;
  } catch (error) {
    write(JSON.stringify({ status: "rejected", reason: String(error?.message || error).slice(0, 500) }));
    return error.exitCode || 1;
  }
}
// Without import.meta.main (Node before 24.2) compare real paths: a start through a
// symlink must run, not exit 0 in silence. Under node -e, argv[1] is only an argument.
function startedDirectly() {
  if (process.execArgv.some((arg) => /^(-e|-p|-pe|--eval|--print)(=|$)/.test(arg))) return false;
  try { return realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url)); }
  catch { return false; } // Imported: argv[1] is missing or not a file.
}
if (import.meta.main ?? startedDirectly()) process.exitCode = await runClient(process.argv.slice(2));
