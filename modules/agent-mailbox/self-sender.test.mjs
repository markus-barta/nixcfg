import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { Readable } from "node:stream";
import test from "node:test";
import { createServer, SELF_SENDER } from "./server.mjs";
import { EXECUTOR_RESERVE, UNREAD_LIMIT } from "./state.mjs";

// JOED-149: hsb0's own watcher posts from the self address 100.64.0.6.
const SELF = "100.64.0.6";
const KEY = "a".repeat(64);
const watcherMessage = { to: "amy", ticket: "JOED-149", body: "JoeDesk watcher change" };

function start(t, options = {}) {
  const stateDir = mkdtempSync(path.join(tmpdir(), "joed149-self-"));
  const app = createServer({ peers: { "100.64.0.23": "amy", "100.64.0.14": "ops" }, selfSender: true, stateDir, log() {}, ...options });
  t.after(() => app.close());
  async function request(method, url, body, { peer = SELF, headers = {} } = {}) {
    const raw = body === undefined ? "" : JSON.stringify(body);
    const stream = Readable.from(raw.length ? [Buffer.from(raw)] : []);
    Object.assign(stream, { method, url, headers: { ...(method === "POST" ? { "content-type": "application/json" } : {}), ...headers }, socket: { remoteAddress: peer } });
    let status; let result;
    await app.handle(stream, { writeHead(code) { status = code; }, end(payload) { result = JSON.parse(payload); } });
    return { status, result };
  }
  return { app, request };
}
const keyed = (key = KEY) => ({ headers: { "idempotency-key": key } });

test("the watcher self sender delivers JOED-149 to amy once per Idempotency-Key, even after ack", async t => {
  const ctx = start(t);
  const first = await ctx.request("POST", "/v1/messages", watcherMessage, keyed());
  assert.equal(first.status, 201);
  const retry = await ctx.request("POST", "/v1/messages", watcherMessage, keyed());
  assert.deepEqual(retry, first);
  const inbox = await ctx.request("GET", "/v1/messages", undefined, { peer: "100.64.0.23" });
  assert.deepEqual(inbox.result.messages, [{ ...first.result, from: SELF_SENDER, ...watcherMessage }]);
  assert.equal((await ctx.request("POST", `/v1/messages/${first.result.id}/ack`, {}, { peer: "100.64.0.23" })).status, 200);
  assert.deepEqual(await ctx.request("POST", "/v1/messages", watcherMessage, keyed()), first);
  assert.equal((await ctx.request("POST", "/v1/messages", { ...watcherMessage, body: "other" }, keyed())).status, 400);
});

test("the self sender is send-only and limited to JOED-149 for amy with a key", async t => {
  const ctx = start(t);
  for (const message of [{ ...watcherMessage, to: "ops" }, { ...watcherMessage, ticket: "JOED-43" }, { to: "amy", body: "no ticket" }]) {
    assert.equal((await ctx.request("POST", "/v1/messages", message, keyed())).status, 403);
  }
  assert.equal((await ctx.request("POST", "/v1/messages", watcherMessage)).status, 400);
  assert.equal((await ctx.request("POST", "/v1/messages", watcherMessage, keyed("bad"))).status, 400);
  assert.equal((await ctx.request("GET", "/v1/health")).status, 403);
  assert.equal((await ctx.request("GET", "/v1/messages")).status, 403);
  assert.equal((await ctx.request("POST", "/v1/messages?x=1", watcherMessage, keyed())).status, 403);
  assert.equal((await ctx.request("POST", `/v1/messages/0000000000000-${"0".repeat(32)}/ack`, {})).status, 403);
});

test("without the self sender flag the hsb0 self address is refused", async t => {
  const ctx = start(t, { selfSender: false });
  assert.equal((await ctx.request("POST", "/v1/messages", watcherMessage, keyed())).status, 403);
});

test("peers can neither be the self address, claim joedesk-watcher, nor message it, and their keys are ignored", async t => {
  assert.throws(() => createServer({ peers: { [SELF]: "amy" }, selfSender: true, stateDir: mkdtempSync(path.join(tmpdir(), "joed149-peer-")), log() {} }), /self address/);
  const ctx = start(t, { peers: { "100.64.0.23": "amy", "100.64.0.14": "ops", "100.64.0.30": SELF_SENDER }, identities: ["amy", "ops", SELF_SENDER] });
  assert.equal((await ctx.request("POST", "/v1/messages", watcherMessage, { peer: "100.64.0.30", ...keyed() })).status, 403);
  assert.equal((await ctx.request("POST", "/v1/messages", { to: SELF_SENDER, body: "x" }, { peer: "100.64.0.14" })).status, 400);
  const a = await ctx.request("POST", "/v1/messages", watcherMessage, { peer: "100.64.0.14", ...keyed() });
  const b = await ctx.request("POST", "/v1/messages", watcherMessage, { peer: "100.64.0.14", ...keyed() });
  assert.equal(a.status, 201);
  assert.notEqual(a.result.id, b.result.id);
});

test("the watcher cannot use the unread slots reserved for paper-executor alerts", async t => {
  const ctx = start(t);
  for (let index = 0; index < UNREAD_LIMIT - EXECUTOR_RESERVE; index++) ctx.app.mailbox.send("ops", { to: "amy", ticket: null, body: "x" });
  assert.equal((await ctx.request("POST", "/v1/messages", watcherMessage, keyed())).status, 429);
  assert.equal(ctx.app.mailbox.send("paper-desk-executor", { to: "amy", ticket: "JOED-43", body: "alert" }, "b".repeat(64)).id.length, 46);
});

test("executor and watcher keys never share a receipt", async t => {
  const ctx = start(t);
  const watcher = await ctx.request("POST", "/v1/messages", watcherMessage, keyed());
  const executor = ctx.app.mailbox.send("paper-desk-executor", { to: "amy", ticket: "JOED-43", body: "alert" }, KEY);
  assert.notEqual(executor.id, watcher.result.id);
});
