import { DESKS } from "./policy.mjs";
import { openMarketDataSession, resolveStock } from "./ib.mjs";

export const MARKET_DATA_CLIENT_ID = 707;
const QUOTE_TTL = 15_000;
// Allow staggered price callbacks to settle without waiting for IB's ~12s end.
const QUOTE_SETTLE_MS = 1500;
// Bars are five-minute candles, so the newest forming bar moves slowly: one
// minute is a fifth of a bar and still lets desks that scan within a minute of
// each other share a single IB request.
const BARS_TTL = 60_000;
// Every bars request fetches this many bars (the API maximum). One IB request
// then serves any count 1..78, so a desk asking for more bars than an earlier
// desk never needs a second request for the same symbol.
const BARS_FETCH_COUNT = 78;
const CONTRACT_TTL = 3_600_000;
const RECONNECT_DELAY = 1000;
const HISTORY_WINDOW = 600_000;
const HISTORY_SPACING = 15_000;
// Fleet-wide budget of IB historical requests per rolling HISTORY_WINDOW.
// IB's published 60 per ten minutes (plus the 6 per 2 s and identical-request
// 15 s rules) are "pacing violations for small bars (30 secs or less)"; IB has
// lifted the hard limits for bar sizes of one minute and above, leaving only
// soft load balancing. This executor only requests 5-minute bars, one request
// at a time (IB allows 50 open), so 150 per ten minutes is 2.5x the old
// self-imposed 60 and still a modest 15 requests a minute.
const HISTORY_BUDGET = 150;
const TOKEN_CAPACITY = 6;
const TOKEN_INTERVAL = 1000;
const MAX_PENDING = 16;
const QUEUE_MARGIN_MS = 100;
const MAX_CACHE_SYMBOLS = 256;
const INFORMATIONAL_CODES = new Set([2104, 2106, 2107, 2108, 2119, 2158]);
const PRICE_FIELDS = new Map([[1, "bid"], [2, "ask"], [4, "last"], [9, "close"], [66, "bid"], [67, "ask"], [68, "last"], [75, "close"]]);
const DATA_TYPES = new Map([[1, "realtime"], [2, "frozen"], [3, "delayed"], [4, "delayed-frozen"]]);

export function validMarketSymbol(symbol) {
  return typeof symbol === "string" && symbol.match(/^[A-Z][A-Z0-9.]{0,9}$/)?.[0] === symbol;
}

class DataError extends Error {
  constructor(statusCode, body) {
    super(body.reason || body.status);
    this.statusCode = statusCode;
    this.body = body;
  }
}
const unavailable = (reason) => new DataError(503, { status: "unavailable", reason });

function brokerFailure(code, message = "") {
  if (Number(code) === 162) {
    if (/pac(e|ing)|too many/i.test(message)) return unavailable("IB historical pacing limit (162)");
    if (/permission|subscri/i.test(message)) return unavailable("IB historical data permissions are unavailable (162)");
    return unavailable("IB historical data is unavailable (162: no data, pacing or permissions)");
  }
  const reasons = new Map([
    [100, "IB request pacing limit (100)"],
    [354, "IB market data permissions are unavailable (354)"],
    [420, "IB market data pacing limit (420)"],
    [10089, "IB market data subscription is unavailable (10089)"],
    [10167, "IB offered delayed data but no usable prices arrived (10167)"],
    [10168, "IB delayed market data is not enabled (10168)"],
    [1100, "IB upstream connection is unavailable (1100)"],
    [2110, "IB upstream connection is unavailable (2110)"],
  ]);
  return unavailable(reasons.get(Number(code)) || "IB market data request failed");
}

function query(endpoint, params) {
  const reject = (reason) => { throw new DataError(400, { status: "rejected", reason }); };
  const symbol = params.get("symbol");
  const desk = params.get("desk");
  if (params.getAll("symbol").length !== 1 || !validMarketSymbol(symbol)) reject("symbol must be an uppercase US stock symbol");
  if (params.getAll("desk").length !== 1 || !DESKS.includes(desk)) reject("desk must be one of the configured desks");
  let count = 24;
  if (endpoint === "bars" && params.has("count")) {
    const value = params.get("count");
    if (params.getAll("count").length !== 1 || !/^[1-9][0-9]?$/.test(value) || String(Number(value)) !== value || Number(value) > 78) reject("count must be an integer from 1 to 78");
    count = Number(value);
  }
  return { symbol, desk, count };
}

const nyClock = new Intl.DateTimeFormat("en-CA", {
  timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
function nyParts(now) {
  return Object.fromEntries(nyClock.formatToParts(new Date(now)).filter((part) => part.type !== "literal").map((part) => [part.type, Number(part.value)]));
}
function nyInstant(date, minutes) {
  const target = Date.UTC(Number(date.slice(0, 4)), Number(date.slice(4, 6)) - 1, Number(date.slice(6, 8)), Math.floor(minutes / 60), minutes % 60);
  let result = target;
  for (let i = 0; i < 2; i += 1) {
    const p = nyParts(result);
    result += target - Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
  }
  return result;
}
function schedule(resolved) {
  const days = new Map();
  if (!["", "US/Eastern", "America/New_York", "EST"].includes(resolved.timeZoneId)) return days;
  for (const item of resolved.liquidHours.split(";")) {
    const match = item.match(/^(\d{8}):(.*)$/);
    if (!match) continue;
    if (match[2] === "CLOSED") { days.set(match[1], []); continue; }
    const windows = [];
    for (const part of match[2].split(",")) {
      const window = part.match(/^(\d{2})(\d{2})-(?:(\d{8}):)?(\d{2})(\d{2})$/);
      if (!window) continue;
      const start = nyInstant(match[1], Number(window[1]) * 60 + Number(window[2]));
      const end = nyInstant(window[3] || match[1], Number(window[4]) * 60 + Number(window[5]));
      if (end > start) windows.push([start, end]);
    }
    if (windows.length) days.set(match[1], windows);
  }
  return days;
}
function dayKey(date) { return date.toISOString().slice(0, 10).replaceAll("-", ""); }
function windowsFor(date, days) {
  const key = dayKey(date);
  if (days.has(key)) return days.get(key);
  if ([0, 6].includes(date.getUTCDay())) return [];
  return [[nyInstant(key, 570), nyInstant(key, 960)]];
}
function marketClock(resolved, now, count) {
  const p = nyParts(now);
  const date = new Date(Date.UTC(p.year, p.month - 1, p.day));
  const days = schedule(resolved);
  const closed = !windowsFor(date, days).some(([start, end]) => now >= start && now < end);
  let remaining = count * 300_000;
  let cursor = now;
  // Duration is wall-clock time, even with useRTH=1. Include overnight/weekend
  // gaps and IB's supplied CLOSED/short-session days instead of losing bars.
  for (let i = 0; i < 30 && remaining > 0; i += 1) {
    for (const [start, end] of [...windowsFor(date, days)].reverse()) {
      const last = Math.min(now, end);
      const available = Math.max(0, last - start);
      if (available >= remaining) { cursor = last - remaining; remaining = 0; break; }
      remaining -= available;
    }
    if (remaining > 0) date.setUTCDate(date.getUTCDate() - 1);
  }
  const seconds = Math.max(300, Math.ceil((now - cursor) / 1000));
  return { closed, duration: seconds <= 86_400 ? `${seconds} S` : `${Math.ceil(seconds / 86_400)} D` };
}

function ibRequest(session, { id, signal, subscribe, start, cancel, onError }) {
  signal.throwIfAborted();
  let requested = false;
  return new Promise((resolve, reject) => {
    let settled = false;
    let listeners = [];
    const finish = (error, value) => {
      if (settled) return;
      settled = true;
      for (const [name, listener] of listeners) session.api.off(name, listener);
      signal.removeEventListener("abort", abort);
      if (error) reject(error); else resolve(value);
    };
    const abort = () => finish(signal.reason);
    listeners = [
      ...subscribe(finish),
      [session.events.disconnected, () => finish(unavailable("IB market data connection closed"))],
      [session.events.error, (error, code, requestId) => {
        const numeric = Number(code);
        if (INFORMATIONAL_CODES.has(numeric)) return;
        if (Number(requestId) !== id && ![100, 1100, 2110].includes(numeric)) return;
        if (onError?.(numeric, error) === true) return;
        finish(brokerFailure(numeric, String(error?.message || error)));
      }],
    ];
    for (const [name, listener] of listeners) session.api.on(name, listener);
    signal.addEventListener("abort", abort, { once: true });
    try { requested = true; start(); } catch { finish(unavailable("IB market data request failed")); }
  }).finally(() => {
    if (requested) { try { cancel(id); } catch { /* disconnect also releases the request */ } }
  });
}

function pause(milliseconds, signal) {
  signal.throwIfAborted();
  if (milliseconds <= 0) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const finish = (error) => {
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
      if (error) reject(error); else resolve();
    };
    const abort = () => finish(signal.reason);
    const timer = setTimeout(() => finish(), milliseconds);
    signal.addEventListener("abort", abort, { once: true });
  });
}

function price(value) {
  if (value === null || value === undefined || value === "") return null;
  const numeric = Number(value);
  return Number.isFinite(numeric) && numeric > 0 && numeric < 1e100 ? numeric : null;
}
async function snapshot(session, contract, type, id, signal, onWarning) {
  const values = { bid: null, ask: null, last: null, close: null };
  const received = new Set();
  let actualType = type;
  let announced = false;
  let warning = null;
  let settleTimer;
  const result = () => ({ ...values, marketDataType: DATA_TYPES.get(actualType) });
  const complete = () => (actualType >= 3 ? [66, 67, 68, 75] : [1, 2, 4, 9]).every((field) => received.has(field));
  const missingPermissions = () => [354, 10089].includes(warning) && Object.values(values).every((value) => value === null);
  const finishSnapshot = (finish) => {
    if (received.size && !missingPermissions()) finish(null, result());
    else finish(warning ? brokerFailure(warning) : unavailable("IB market data snapshot returned no price ticks"));
  };
  const settleSnapshot = (finish) => {
    clearTimeout(settleTimer);
    if (complete()) finishSnapshot(finish);
    else settleTimer = setTimeout(() => finishSnapshot(finish), QUOTE_SETTLE_MS);
  };
  try { return await ibRequest(session, {
    id, signal,
    start: () => { session.api.reqMarketDataType(type); session.api.reqMktData(id, contract, "", true, false); },
    cancel: (requestId) => session.api.cancelMktData(requestId),
    onError: (code) => {
      if (![354, 10089, 10167].includes(code)) return false;
      warning = code;
      onWarning(code);
      return true; // IB may warn about live permissions, then deliver delayed ticks.
    },
    subscribe: (finish) => [
      [session.events.marketDataType, (requestId, value) => {
        if (Number(requestId) !== id) return;
        if (!DATA_TYPES.has(Number(value))) { finish(unavailable("IB returned an unsupported market data type")); return; }
        actualType = Number(value); announced = true;
        settleSnapshot(finish);
      }],
      [session.events.tickPrice, (requestId, field, value) => {
        const name = PRICE_FIELDS.get(Number(field));
        if (Number(requestId) !== id || !name) return;
        values[name] = price(value);
        received.add(Number(field));
        if (!announced) actualType = Number(field) >= 66 ? type : 1;
        settleSnapshot(finish);
      }],
      [session.events.tickSnapshotEnd, (requestId) => {
        if (Number(requestId) !== id) return;
        finishSnapshot(finish);
      }],
    ],
  }); } catch (error) {
    // A deadline may truncate a real price set, including IB's null sentinels.
    // Client cancellation and broker failures still propagate normally.
    if (received.size && error === signal.reason && error?.code === "market_data_deadline") {
      if (missingPermissions()) throw brokerFailure(warning);
      return result();
    }
    throw error;
  } finally { clearTimeout(settleTimer); }
}

function barTime(value) {
  // formatDate=2 explicitly requests Unix seconds; never interpret the
  // Gateway's timezone-dependent date strings as workstation-local time.
  if (!/^\d{9,11}$/.test(String(value))) throw unavailable("IB returned an invalid historical bar timestamp");
  const seconds = Number(value);
  if (!Number.isSafeInteger(seconds) || seconds <= 0) throw unavailable("IB returned an invalid historical bar timestamp");
  return new Date(seconds * 1000).toISOString();
}
function barNumber(value, volume = false) {
  const numeric = Number(value);
  if (value === null || value === undefined || value === "" || !Number.isFinite(numeric) || numeric < 0 || numeric >= 1e100 || (!volume && numeric === 0)) throw unavailable("IB returned an invalid historical bar value");
  return numeric;
}
async function history(session, contract, duration, count, id, signal, now) {
  const bars = new Map();
  return ibRequest(session, {
    id, signal,
    start: () => session.api.reqHistoricalData(id, contract, "", duration, "5 mins", "TRADES", 1, 2, false),
    cancel: (requestId) => session.api.cancelHistoricalData(requestId),
    subscribe: (finish) => [
      [session.events.historicalData, (requestId, time, open, high, low, close, volume) => {
        if (Number(requestId) !== id) return;
        // Older @stoqey/ib transports signal completion with a synthetic
        // finished row rather than exporting historicalDataEnd.
        if (/^finished(?:-|$)/.test(String(time)) && [open, high, low, close, volume].every((value) => Number(value) === -1)) {
          finish(null, [...bars.values()].sort((a, b) => a.t.localeCompare(b.t)));
          return;
        }
        try {
          // @stoqey/ib's pinned runtime emits positional bar fields.
          const row = { t: barTime(time), o: barNumber(open), h: barNumber(high), l: barNumber(low), c: barNumber(close), v: barNumber(volume, true) };
          if (row.l > Math.min(row.o, row.c) || row.h < Math.max(row.o, row.c) || row.l > row.h) throw unavailable("IB returned inconsistent historical bar prices");
          // Mark the captured row before waiting for historicalDataEnd:
          // crossing a bar boundary cannot complete an earlier snapshot.
          const received = now();
          const start = Date.parse(row.t);
          if (start <= received && received < start + 300_000) row.partial = true;
          bars.set(row.t, row);
          // Retain only the newest N even if IB rounds a duration to a session.
          if (bars.size > count) bars.delete([...bars.keys()].sort()[0]);
        } catch (error) { finish(error); }
      }],
      ...(session.events.historicalDataEnd ? [[session.events.historicalDataEnd, (requestId) => {
        if (Number(requestId) === id) finish(null, [...bars.values()].sort((a, b) => a.t.localeCompare(b.t)));
      }]] : []),
    ],
  });
}

export function createMarketData(options = {}) {
  const now = options.now || Date.now;
  const elapsed = options.monotonicNow || (() => performance.now());
  // Connection, lookup and data callbacks share this budget. Quotes complete
  // from price ticks rather than IB's ~12-second snapshot end. Queue waits have
  // their own cap; bounded reconnect gaps do not consume the broker budget.
  const timeoutMs = options.timeoutMs ?? 12_000;
  const reconnectDelayMs = options.reconnectDelayMs ?? RECONNECT_DELAY;
  const clientId = options.clientId ?? Number(process.env.IB_DESK_MARKET_DATA_CLIENT_ID || MARKET_DATA_CLIENT_ID);
  const orderIds = Object.values(options.orderClientIds ?? JSON.parse(process.env.IB_DESK_CLIENT_IDS || '{"recon":700,"executor":705}'));
  const ownershipIds = Object.values(options.ownershipClientIds ?? JSON.parse(process.env.IB_DESK_OWNERSHIP_CLIENT_IDS || "{}")).flat();
  const bookClientId = options.bookClientId ?? Number(process.env.IB_DESK_BOOK_CLIENT_ID || 708);
  if (!Number.isSafeInteger(clientId) || clientId <= 0 || [...orderIds, ...ownershipIds, bookClientId, 708, 92, 94, 700, 701, 702, 703, 704, 705, 706].some((id) => Number(id) === clientId)) throw new Error("market data client ID must be distinct from every order, book and pusher client ID");
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) throw new Error("market data timeout must be positive");
  if (!Number.isFinite(reconnectDelayMs) || reconnectDelayMs < 0) throw new Error("market data reconnect delay must be nonnegative");
  // A request can wait for the previous disconnect and for one 326 retry.
  const requestBudgetMs = timeoutMs + 2 * reconnectDelayMs;
  const queueWaitMs = requestBudgetMs + QUEUE_MARGIN_MS;
  // scope "desk": this desk used up its fair share of the shared budget while
  // other desks still hold theirs; waiting or lowering its own rate helps.
  // scope "fleet": every desk is affected (shared budget, pacing, queue).
  const rateLimited = (ms, limit = "data_tokens", scope = "fleet", desk = null) => {
    const error = new DataError(429, {
      status: "rate_limited", retry_after_s: Math.max(1, Math.ceil(ms / 1000)), scope, limit,
      ...(scope === "desk" ? { desk } : {}),
    });
    error.deskScoped = scope === "desk"; error.desk = desk;
    return error;
  };
  const queueLimited = (ms) => rateLimited(Math.min(ms, requestBudgetMs), "queue");
  const runtime = options.runtime || {};
  const cache = { quote: new Map(), bars: new Map() };
  const contracts = new Map();
  const historicalTimes = []; // { t, desk } of every IB historical request in the window
  const deskDemand = new Map(); // desk -> last time it needed an IB bars request, even if refused
  const lastHistorical = new Map();
  const flights = new Map(); // bars cache key -> request already on its way to IB
  const budget = options.historyBudget ?? HISTORY_BUDGET;
  const barsStats = { hits: 0, misses: 0, coalesced: 0, limited: { fleet: 0, desk: 0 } };
  let tokens = TOKEN_CAPACITY;
  let tokenTime = now();
  let chain = Promise.resolve();
  let pending = 0;
  let requestId = 890000;
  let cooldownUntil = 0;
  let disconnectedAt = -Infinity;

  function takeToken() {
    const time = now();
    if (time < cooldownUntil) throw rateLimited(cooldownUntil - time, "pacing_cooldown");
    tokens = Math.min(TOKEN_CAPACITY, tokens + Math.max(0, time - tokenTime) / TOKEN_INTERVAL);
    tokenTime = time;
    if (tokens < 1) throw rateLimited((1 - tokens) * TOKEN_INTERVAL, "data_tokens");
    tokens -= 1;
  }
  // Budget decision at time t for a request from `desk`. Desks that asked for
  // bars in the last window are "active"; each active desk is guaranteed an
  // equal share of the budget (floor(budget / active)). A desk past its share
  // may only use what is left after reserving the unused share of every other
  // active desk, so a sweep by one desk cannot starve the rest, while a lone
  // desk may use the whole budget.
  function budgetDecision(desk, t) {
    const live = historicalTimes.filter((row) => row.t > t - HISTORY_WINDOW);
    const used = new Map();
    for (const row of live) used.set(row.desk, (used.get(row.desk) || 0) + 1);
    const active = new Set([desk]);
    for (const [other, stamp] of deskDemand) if (stamp > t - HISTORY_WINDOW) active.add(other);
    const share = Math.max(1, Math.floor(budget / active.size));
    let reserved = 0;
    for (const other of active) if (other !== desk) reserved += Math.max(0, share - (used.get(other) || 0));
    const mine = used.get(desk) || 0;
    if (live.length >= budget) return { ok: false, scope: "fleet", limit: "bars_budget" };
    if (mine < share || live.length + 1 + reserved <= budget) return { ok: true };
    return { ok: false, scope: "desk", limit: "bars_desk_share" };
  }
  function checkHistory(conId, desk) {
    const time = now();
    while (historicalTimes.length && historicalTimes[0].t <= time - HISTORY_WINDOW) historicalTimes.shift();
    for (const [key, stamp] of lastHistorical) if (stamp <= time - HISTORY_SPACING) lastHistorical.delete(key);
    for (const [key, stamp] of deskDemand) if (stamp <= time - HISTORY_WINDOW) deskDemand.delete(key);
    const prior = lastHistorical.get(conId);
    // Stronger than identical-request pacing: all counts/desks for a contract
    // share this interval, including failed or timed-out historical requests.
    if (prior !== undefined) throw rateLimited(prior + HISTORY_SPACING - time, "contract_spacing");
    // A refused desk still counts as active, so its share is held for it while
    // older requests age out of the window.
    deskDemand.set(desk, time);
    const decision = budgetDecision(desk, time);
    if (decision.ok) return;
    // Retry hint: the first moment, as requests and other desks' demand age
    // out, at which this desk would be admitted.
    const moments = [...historicalTimes.map((row) => row.t), ...[...deskDemand].filter(([other]) => other !== desk).map(([, stamp]) => stamp)]
      .map((stamp) => stamp + HISTORY_WINDOW).filter((stamp) => stamp > time).sort((a, b) => a - b);
    let wait = HISTORY_WINDOW;
    for (const moment of moments) if (budgetDecision(desk, moment).ok) { wait = moment - time; break; }
    throw rateLimited(wait, decision.limit, decision.scope, desk);
  }
  function takeHistory(conId, desk) {
    checkHistory(conId, desk);
    const time = now();
    historicalTimes.push({ t: time, desk });
    lastHistorical.set(conId, time);
  }
  function stats() {
    const time = now();
    const live = historicalTimes.filter((row) => row.t > time - HISTORY_WINDOW);
    const byDesk = Object.fromEntries(DESKS.map((name) => [name, live.filter((row) => row.desk === name).length]));
    const active = DESKS.filter((name) => (deskDemand.get(name) ?? -Infinity) > time - HISTORY_WINDOW);
    const entries = [...cache.bars.values()].filter((item) => item.expiresAt > time).length;
    return {
      bars: {
        cache: { hits: barsStats.hits, misses: barsStats.misses, coalesced: barsStats.coalesced, entries, ttlSeconds: BARS_TTL / 1000, fetchCount: BARS_FETCH_COUNT },
        budget: {
          limit: budget, windowSeconds: HISTORY_WINDOW / 1000, used: live.length, remaining: Math.max(0, budget - live.length),
          contractSpacingSeconds: HISTORY_SPACING / 1000, activeDesks: active, fairShare: Math.floor(budget / Math.max(1, active.length)), byDesk,
          cooldownSeconds: Math.max(0, Math.ceil((cooldownUntil - time) / 1000)),
        },
        limited: { ...barsStats.limited },
      },
    };
  }
  function cachedContract(symbol) {
    const item = contracts.get(symbol);
    if (!item || item.expiresAt <= now()) { contracts.delete(symbol); return null; }
    return item.resolved;
  }
  function rememberContract(symbol, resolved) {
    contracts.delete(symbol);
    if (contracts.size >= MAX_CACHE_SYMBOLS) contracts.delete(contracts.keys().next().value);
    contracts.set(symbol, { resolved, expiresAt: now() + CONTRACT_TTL });
  }
  async function connect(signal, suspendDeadline, resumeDeadline) {
    for (let attempt = 0; attempt < 2; attempt += 1) {
      suspendDeadline();
      const readyAt = disconnectedAt + reconnectDelayMs;
      while (elapsed() < readyAt) await pause(Math.ceil(readyAt - elapsed()), signal);
      resumeDeadline();
      try { return await openMarketDataSession(clientId, runtime, signal); }
      catch (error) {
        // openMarketDataSession closes even a failed handshake. Give the
        // Gateway time to release this ID; retry only an ID-in-use error once.
        disconnectedAt = elapsed();
        if (Number(error?.ibCode) !== 326 || attempt === 1) throw error;
      }
    }
  }
  // Bars cache and in-flight key: everything that shapes the IB request.
  // barSize, whatToShow, useRTH and the fetched bar count are constants of this
  // executor today; keeping them in the key keeps a future variant from being
  // served the wrong series.
  const barsKey = (symbol) => [symbol, "5 mins", "TRADES", "rth", BARS_FETCH_COUNT].join("|");
  const cacheKey = (endpoint, symbol) => (endpoint === "bars" ? barsKey(symbol) : symbol);
  // Wait for a shared IB request. The request is abandoned only when every
  // desk waiting for it has disconnected.
  async function waitFor(flight, clientSignal) {
    flight.waiters += 1;
    let onAbort;
    const gone = new Promise((_resolve, reject) => {
      onAbort = () => reject(unavailable("IB market data client disconnected"));
      if (clientSignal?.aborted) onAbort(); else clientSignal?.addEventListener("abort", onAbort, { once: true });
    });
    gone.catch(() => {});
    try { return await Promise.race([flight.promise, gone]); }
    finally {
      clientSignal?.removeEventListener("abort", onAbort);
      flight.waiters -= 1;
      if (flight.waiters === 0 && !flight.done) flight.controller.abort(unavailable("IB market data client disconnected"));
    }
  }
  function cached(endpoint, symbol, count) {
    const item = cache[endpoint].get(cacheKey(endpoint, symbol));
    if (!item || item.expiresAt <= now() || (endpoint === "bars" && item.count < count)) return null;
    return { ...item.body, ...(endpoint === "bars" ? { bars: item.body.bars.slice(-count) } : {}), cached: true };
  }
  function remember(endpoint, symbol, count, body) {
    const entries = cache[endpoint];
    const key = cacheKey(endpoint, symbol);
    entries.delete(key);
    if (entries.size >= MAX_CACHE_SYMBOLS) entries.delete(entries.keys().next().value);
    entries.set(key, { count, body, expiresAt: now() + (endpoint === "quote" ? QUOTE_TTL : BARS_TTL) });
  }
  async function read(endpoint, params, { signal: clientSignal } = {}) {
    let warningCode;
    try {
      const { symbol, desk, count } = query(endpoint, params);
      const fetchCount = endpoint === "bars" ? BARS_FETCH_COUNT : count;
      if (clientSignal?.aborted) throw unavailable("IB market data client disconnected");
      const hit = cached(endpoint, symbol, count);
      if (hit) { if (endpoint === "bars") barsStats.hits += 1; return { statusCode: 200, body: hit }; }
      if (endpoint === "bars") {
        // Identical requests from several desks share one IB request. Joining
        // costs no queue slot, token or budget.
        for (let attempt = 0; attempt < 3 && flights.has(barsKey(symbol)); attempt += 1) {
          barsStats.coalesced += 1;
          try {
            const body = await waitFor(flights.get(barsKey(symbol)), clientSignal);
            return { statusCode: 200, body: { ...body, bars: body.bars.slice(-count), cached: true, coalesced: true } };
          } catch (error) {
            // A refusal charged to another desk's share says nothing about this desk.
            if (!error?.deskScoped || error.desk === desk || clientSignal?.aborted) throw error;
            barsStats.coalesced -= 1;
            const late = cached(endpoint, symbol, count);
            if (late) { barsStats.hits += 1; return { statusCode: 200, body: late }; }
          }
        }
      }
      if (pending >= MAX_PENDING) throw queueLimited(requestBudgetMs);
      pending += 1;
      const controller = new AbortController();
      const { signal } = controller;
      const disconnected = () => controller.abort(unavailable("IB market data client disconnected"));
      // Bars requests are shared; waitFor() ties them to their waiters instead.
      if (endpoint !== "bars") clientSignal?.addEventListener("abort", disconnected, { once: true });
      const queuedAt = elapsed();
      let queueTimer; let queueAbort;
      const queueFailure = new Promise((_resolve, reject) => {
        queueAbort = () => reject(signal.reason);
        signal.addEventListener("abort", queueAbort, { once: true });
        queueTimer = setTimeout(() => controller.abort(queueLimited(requestBudgetMs)), queueWaitMs);
      });
      const stopQueueWait = () => {
        clearTimeout(queueTimer);
        signal.removeEventListener("abort", queueAbort);
      };
      const work = async () => {
        signal.throwIfAborted();
        if (elapsed() - queuedAt >= queueWaitMs) throw queueLimited(requestBudgetMs);
        stopQueueWait();
        const reused = cached(endpoint, symbol, fetchCount);
        if (reused) return reused;
        const known = cachedContract(symbol);
        // Refuse history pacing before any connection or contract lookup.
        // A first lookup supplies the conId; check it again before dispatch
        // in case another symbol resolved to the same contract.
        if (endpoint === "bars") checkHistory(known?.contract.conId, desk);
        takeToken(); // Reserve the data call before opening a socket.
        if (!known) {
          try { takeToken(); } // An uncached contract lookup also costs a token.
          catch (error) { tokens = Math.min(TOKEN_CAPACITY, tokens + 1); throw error; }
        }
        let remainingMs = timeoutMs;
        let deadline = null;
        let timer;
        const timeoutError = () => Object.assign(unavailable(warningCode ? `IB market data request timed out after permissions warning (${warningCode})` : "IB market data request timed out"), { code: "market_data_deadline" });
        const checkDeadline = (allowQuoteTimeout = false) => {
          if (deadline !== null && elapsed() >= deadline && !signal.aborted) controller.abort(timeoutError());
          if (allowQuoteTimeout && signal.reason?.code === "market_data_deadline") return;
          signal.throwIfAborted();
        };
        const suspendDeadline = () => {
          checkDeadline();
          if (deadline === null) return;
          remainingMs = Math.max(0, deadline - elapsed());
          clearTimeout(timer);
          deadline = null;
        };
        const resumeDeadline = () => {
          signal.throwIfAborted();
          deadline = elapsed() + remainingMs;
          timer = setTimeout(() => controller.abort(timeoutError()), remainingMs);
          checkDeadline();
        };
        let session;
        try {
          session = await connect(signal, suspendDeadline, resumeDeadline);
          checkDeadline();
          const resolved = known || await resolveStock(session, symbol, ++requestId, { readOnly: true, signal });
          if (!known) rememberContract(symbol, resolved);
          checkDeadline();
          const clock = marketClock(resolved, now(), fetchCount);
          let body;
          if (endpoint === "quote") {
            const onWarning = (code) => { warningCode = code; };
            const quote = await snapshot(session, resolved.contract, clock.closed ? 4 : 3, ++requestId, signal, onWarning);
            body = { symbol, conId: resolved.contract.conId, ...quote, observedAt: new Date(now()).toISOString(), source: "ib", cached: false };
          } else {
            takeHistory(resolved.contract.conId, desk);
            const bars = await history(session, resolved.contract, clock.duration, fetchCount, ++requestId, signal, now);
            body = { symbol, conId: resolved.contract.conId, barSize: "5m", bars, observedAt: new Date(now()).toISOString(), cached: false };
          }
          checkDeadline(endpoint === "quote");
          remember(endpoint, symbol, fetchCount, body);
          return body;
        } finally {
          clearTimeout(timer);
          if (session) {
            session.close();
            disconnectedAt = elapsed();
          }
        }
      };
      // This promise chain belongs solely to data; the server's intent lock is
      // never acquired. Expired/disconnected queue entries skip all IB calls;
      // retain the lock until cancellation and disconnect have both finished.
      const run = chain.then(work, work);
      chain = run.then(() => {}, () => {});
      let released = false;
      const release = () => {
        if (released) return;
        released = true;
        stopQueueWait();
        clientSignal?.removeEventListener("abort", disconnected);
        pending -= 1;
      };
      if (endpoint === "bars") {
        barsStats.misses += 1;
        const flight = { controller, waiters: 0, done: false, promise: Promise.race([run, queueFailure]) };
        flights.set(barsKey(symbol), flight);
        flight.promise.catch(() => {});
        const settled = () => {
          flight.done = true;
          if (flights.get(barsKey(symbol)) === flight) flights.delete(barsKey(symbol));
          release();
        };
        flight.promise.then(settled, settled);
        const body = await waitFor(flight, clientSignal);
        return { statusCode: 200, body: { ...body, bars: body.bars.slice(-count) } };
      }
      try { return { statusCode: 200, body: await Promise.race([run, queueFailure]) }; }
      finally { release(); }
    } catch (error) {
      if (error?.code === "contract_not_found") return { statusCode: 404, body: { status: "not_found", reason: "symbol has no unique USD stock contract" } };
      if (error?.code === "market_data_timeout") error = unavailable("IB contract lookup timed out");
      if (error?.ibCode) error = brokerFailure(error.ibCode);
      if (!(error instanceof DataError)) error = unavailable("IB market data request failed");
      if (/IB .*pacing limit/.test(error.body.reason || "")) cooldownUntil = now() + HISTORY_WINDOW;
      if (endpoint === "bars" && error.statusCode === 429 && error.body.scope in barsStats.limited) barsStats.limited[error.body.scope] += 1;
      return { statusCode: error.statusCode, body: error.body };
    }
  }
  return { clientId, read, stats };
}
