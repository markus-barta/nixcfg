// OPS-561: login of the Node-RED editor and admin API on hsb1. Usage: node tests/T150-nodered-login.mjs
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));
const require = createRequire(import.meta.url);
// The file under test, with a stand-in for the settings that live on hsb1.
const dir = mkdtempSync(join(tmpdir(), "t150-"));
const base = join(dir, "settings.js");
writeFileSync(base, 'module.exports = { uiPort: 1880, flowFile: "flows.json", adminAuth: "old" };');
const source = readFileSync(join(root, "hosts/hsb1/docker/nodered-settings.js"), "utf8").split('"/data/settings.js"');
assert.equal(source.length, 2, "exactly one require of the settings on hsb1");
const file = join(dir, "nodered-settings.js");
writeFileSync(file, source.join(JSON.stringify(base)));

// The shape of a hash as "htpasswd -B -C 10" writes it. Put together, because T105 allows no such text in the repository.
const shape = (kind, cost, letter) => ["", kind, cost, letter.repeat(53)].join("$");
const hash = shape("2y", "10", "a");
const b64 = (text) => Buffer.from(text).toString("base64");
const token = "t".repeat(40);
const load = (env) => {
  for (const key of ["NODERED_ADMIN_HASH_B64", "NODERED_API_TOKEN"]) delete process.env[key];
  Object.assign(process.env, env);
  delete require.cache[require.resolve(file)];
  return require(file);
};

const full = load({ NODERED_ADMIN_HASH_B64: b64(hash), NODERED_API_TOKEN: token });
assert.equal(full.uiPort, 1880);
assert.equal(full.flowFile, "flows.json");
assert.equal(full.httpNodeAuth, undefined, "flow endpoints stay open");
assert.equal(full.adminAuth.type, "credentials");
assert.equal(full.adminAuth.default, undefined, "no rights without login");
assert.deepEqual(full.adminAuth.users, [{ username: "markus", password: hash, permissions: "*" }]);
assert.equal((await full.adminAuth.tokens(token)).permissions, "*");
for (const wrong of ["", undefined, null, token + "x", token.slice(1), "x" + token.slice(1), [token, token], [token], {}, Object.create(null)])
  assert.equal(await full.adminAuth.tokens(wrong), null, `token ${JSON.stringify(wrong)}`);
for (const [kind, cost] of [
  ["2a", "10"],
  ["2b", "12"],
]) {
  const other = shape(kind, cost, "b");
  assert.equal(load({ NODERED_ADMIN_HASH_B64: b64(other) }).adminAuth.users[0]?.password, other, kind);
}

for (const broken of [undefined, "", b64("plain text"), b64(hash.slice(0, -1)), hash]) {
  const env = broken === undefined ? {} : { NODERED_ADMIN_HASH_B64: broken };
  assert.deepEqual(load(env).adminAuth.users, [], `hash ${broken}`);
}
for (const short of [undefined, "", "short"]) {
  const auth = load(short === undefined ? {} : { NODERED_API_TOKEN: short }).adminAuth;
  assert.equal(auth.type, "credentials", "no secrets: closed, not open");
  for (const given of ["", "undefined", short]) assert.equal(await auth.tokens(given), null);
}

const spec = readFileSync(join(root, "hosts/hsb1/docker/compose-spec.nix"), "utf8");
const nodered = spec.slice(spec.indexOf("    nodered = {"), spec.indexOf("com.centurylinklabs", spec.indexOf("    nodered = {")));
assert.match(nodered, /\$\{\.\/nodered-settings\.js\}:\/opt\/nixcfg\/nodered-settings\.js:ro"/);
assert.match(nodered, /"--settings"\s+"\/opt\/nixcfg\/nodered-settings\.js"/);
assert.match(nodered, /path = "\/run\/agenix\/hsb1-nodered-admin-env";\s+required = false;/);
console.log("T150 nodered login: PASS");
