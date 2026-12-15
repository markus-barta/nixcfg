import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { execFileSync, spawnSync } from "node:child_process";
import test from "node:test";
import { verify } from "./verify-contracts.mjs";
import { labCompose, requireWorkstation, requireLocalEndpoint, assertCadence } from "../../../../scripts/rehearse-household-v2-stage.mjs";

const root = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(root, "../../../..");
const contractRevision = 11;
const checkpointDir = "/var/lib/joe-household-v2-stage-checkpoint";
const run = (cmd, args, options = {}) => execFileSync(cmd, args, { encoding: "utf8", ...options });
function temp(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "ops392-contract-"));
  t.after(() => { spawnSync("trash", [directory]); });
  return directory;
}
async function verifiers(directory) {
  fs.copyFileSync(path.join(root, "verify-contracts.mjs"), path.join(directory, "verify-contracts.mjs"));
  const local = await import(pathToFileURL(path.join(directory, "verify-contracts.mjs")));
  return [() => local.verify()];
}
function copyClosure(directory) {
  fs.cpSync(path.join(root, "contracts"), path.join(directory, "contracts"), { recursive: true });
  fs.copyFileSync(path.join(root, "contracts.lock.json"), path.join(directory, "contracts.lock.json"));
}

test("independently pinned reviewed 17-file closure verifies, at rev 11", async t => {
  assert.equal(verify(), true);
  const lock = JSON.parse(fs.readFileSync(path.join(root, "contracts.lock.json")));
  assert.equal(Object.keys(lock.files).length, 17);
  const directory = temp(t); copyClosure(directory);
  for (const check of await verifiers(directory)) assert.equal(check(), true);
  assert.equal(lock.revision, "36fecfeb7e56400db3076304d150e9eeb2beb05b");
  assert.equal(lock.manifest_revision, contractRevision);
  assert.equal(lock.contract_set_sha256, "c266b39e33e6e15be491263b0ca3575598dd264da3e1a9f6d5a147fc9f1bd49b");
});
for (const fault of ["changed", "extra", "symlink", "directory-symlink", "lock-drift", "set-drift", "size-drift", "hash-drift", "manifest-drift"]) test(`fixed-path pusher verifier reject ${fault}`, async t => {
  const directory = temp(t); copyClosure(directory);
  if (fault === "changed") fs.appendFileSync(path.join(directory, "contracts/index.mjs"), "\n");
  if (fault === "extra") fs.writeFileSync(path.join(directory, "contracts/extra.json"), "{}");
  if (fault === "symlink") { fs.renameSync(path.join(directory, "contracts/index.mjs"), path.join(directory, "held.mjs")); fs.symlinkSync("../held.mjs", path.join(directory, "contracts/index.mjs")); }
  if (fault === "directory-symlink") { fs.renameSync(path.join(directory, "contracts"), path.join(directory, "held-contracts")); fs.symlinkSync("held-contracts", path.join(directory, "contracts")); }
  if (["set-drift", "size-drift", "hash-drift", "manifest-drift"].includes(fault)) {
    const lockFile = path.join(directory, "contracts.lock.json"); const lock = JSON.parse(fs.readFileSync(lockFile));
    if (fault === "set-drift") lock.contract_set_sha256 = "0".repeat(64);
    if (fault === "size-drift") lock.files["index.mjs"].bytes++;
    if (fault === "hash-drift") lock.files["index.mjs"].sha256 = "0".repeat(64);
    if (fault === "manifest-drift") lock.manifest_revision = 6;
    fs.writeFileSync(lockFile, JSON.stringify(lock));
  }
  if (fault === "lock-drift") { const lock = JSON.parse(fs.readFileSync(path.join(directory, "contracts.lock.json"))); lock.revision = "0".repeat(40); fs.writeFileSync(path.join(directory, "contracts.lock.json"), JSON.stringify(lock)); }
  for (const check of await verifiers(directory)) assert.throws(check);
});
for (const schema of fs.readdirSync(path.join(root, "contracts")).filter(n => n.endsWith(".json"))) test(`missing ${schema} fails the fixed-path verifier`, async t => {
  const directory = temp(t); copyClosure(directory);
  fs.renameSync(path.join(directory, "contracts", schema), path.join(directory, "held.json"));
  for (const check of await verifiers(directory)) assert.throws(check);
});

function hostEval(t, source, enabled, filtered = false, active = "current", firstDay = null) {
  // OPS-354: host and executor module both read the release set; pin `active` for the
  // fixture (the stage-flag semantics below are the v1-set ones; v2 is tested separately).
  const base = temp(t);
  const directory = path.join(base, "hosts/hsb0");
  fs.mkdirSync(directory, { recursive: true });
  const release = JSON.parse(fs.readFileSync(path.join(repo, "hosts/csb0/joedesk-release.json"), "utf8"));
  release.active = active;
  // The host's ../csb0 and the executor's ../../hosts/csb0 share one release.
  fs.mkdirSync(path.join(base, "hosts/csb0"), { recursive: true });
  fs.writeFileSync(path.join(base, "hosts/csb0/joedesk-release.json"), JSON.stringify(release));
  fs.mkdirSync(path.join(base, "modules/paper-desk-executor"), { recursive: true });
  fs.copyFileSync(path.join(repo, "modules/paper-desk-executor/default.nix"), path.join(base, "modules/paper-desk-executor/default.nix"));
  const host = path.join(directory, "configuration.nix");
  fs.writeFileSync(host, source.replace("joeHouseholdV2StageEnabled = true;", `joeHouseholdV2StageEnabled = ${enabled};`));
  fs.mkdirSync(path.join(directory, "docker/joe-board-pusher"), { recursive: true });
  fs.copyFileSync(path.join(repo, "hosts/hsb0/docker/compose-spec.nix"), path.join(directory, "docker/compose-spec.nix"));
  run("bash", [path.join(repo, "tests/copy-restic-bind-fixture.sh")], { cwd: base });
  if (filtered) {
    fs.cpSync(root, path.join(directory, "docker/joe-board-pusher"), { recursive: true });
    fs.mkdirSync(path.join(directory, "docker/joe-board-pusher/fixtures"), { recursive: true });
    fs.writeFileSync(path.join(directory, "docker/joe-board-pusher/fixtures/contracts.lock.json"), "{}");
    fs.mkdirSync(path.join(directory, "docker/joe-board-pusher/nested/contracts"), { recursive: true });
    fs.writeFileSync(path.join(directory, "docker/joe-board-pusher/nested/contracts/data.schema.json"), "{}");
  }
  const expr = `let
    baseLib = import <nixpkgs/lib>;
    lib = baseLib // { cleanSourceWith = args: args // { __toString = _: "/fixture/context"; }; };
    host = import ${host} {
      inherit lib;
      pkgs.stdenv.hostPlatform.system = "x86_64-linux";
      inputs = {};
      config.nixcfg = { joeResultsProducer.equityCloseFirstDay = ${firstDay === null ? "null" : JSON.stringify(firstDay)}; paperDeskExecutor = { serviceSpec = { image = "fixture"; }; clientIds = { executor = 705; recon = 700; }; }; agentMailbox.enable = true; agentMailbox.serviceSpec = { image = "mailbox-fixture"; }; };
    };
    executorDefault = (import ${base}/modules/paper-desk-executor/default.nix {
      lib = baseLib; config = {}; pkgs = {};
    }).options.nixcfg.paperDeskExecutor.image.default;
    executor = baseLib.evalModules { modules = [{
      options.image = baseLib.mkOption { type = baseLib.types.str; default = executorDefault; };
      config.image = host.nixcfg.paperDeskExecutor.image or (baseLib.mkIf false "unused");
    }]; };
    source = builtins.elemAt host.nixcfg.composeStack.extraRestartTriggers 1;
    walk = base: prefix: builtins.concatLists (baseLib.mapAttrsToList (name: type:
      let target = base + ("/" + name); relative = prefix + name;
      in if source.filter target type then
        if type == "directory" then walk target (relative + "/") else [ relative ]
      else []) (builtins.readDir base));
  in ${filtered ? "walk source.src \"\"" : '{ spec = host.nixcfg.composeStack.spec; exclusions = host.nixcfg.composeStack.autoUpdate.excludeFromPull; executorImage = executor.config.image; }'}`;
  return JSON.parse(run("nix-instantiate", ["--eval", "--strict", "--json", "--expr", expr]));
}

function assertCheckpointIsolated(services) {
  for (const [name, other] of Object.entries(services)) {
    if (name === "joe-household-v2-stage") continue;
    for (const volume of other.volumes ?? []) {
      if (name === "restic-cron-hetzner" && volume === "/var/lib:/backup/var/lib:ro") continue;
      const rawSource = typeof volume === "string" ? volume.split(":")[0] : volume.source;
      if (!rawSource || !path.posix.isAbsolute(rawSource)) continue;
      const mountSource = path.posix.resolve(rawSource);
      assert.ok(mountSource !== checkpointDir
        && !mountSource.startsWith(`${checkpointDir}/`)
        && !checkpointDir.startsWith(mountSource === "/" ? "/" : `${mountSource}/`),
      `${name} volume source overlaps the protected checkpoint directory`);
    }
  }
}

test("Nix flag-off preserves baseline runtime with read-only executor evidence; enabled overlay isolates staging", t => {
  const source = fs.readFileSync(path.join(repo, "hosts/hsb0/configuration.nix"), "utf8");
  const old = run("git", ["show", "ae2caf7d:hosts/hsb0/configuration.nix"], { cwd: repo });
  const baseline = hostEval(t, old, false);
  const disabled = hostEval(t, source, false);
  const baselinePusher = baseline.spec.services["joe-board-pusher"];
  const executorEnvironment = "JOE_EXECUTOR_CLIENT_IDS=[705,700]";
  assert.deepEqual(disabled.spec.services["joe-board-pusher"], { ...baselinePusher, environment: [...baselinePusher.environment, executorEnvironment] });
  assert.ok(baselinePusher.volumes.includes("/var/lib/paper-desk-executor:/var/lib/paper-desk-executor:ro"));
  assert.ok(disabled.spec.services["joe-board-pusher"].volumes.includes("/var/lib/joe-desk-equity-closes:/var/lib/joe-desk-equity-closes:rw"));
  assert.ok(disabled.spec.services["joe-board-pusher"].environment.includes("JOE_EQUITY_CLOSE_FIRST_DAY="));
  assert.equal(Object.hasOwn(disabled.spec.services, "joe-household-v2-stage"), false);
  assert.equal(disabled.executorImage, disabled.spec.services["joe-board-pusher"].image);
  assert.deepEqual(disabled.exclusions, baseline.exclusions);
  const enabled = hostEval(t, source, true);
  const service = enabled.spec.services["joe-household-v2-stage"];
  const pusher = enabled.spec.services["joe-board-pusher"];
  assert.ok(!pusher.environment.some(entry => entry.split("=")[0] === "JOE_V2_STAGE_CHECKPOINT_DIR"));
  assertCheckpointIsolated(enabled.spec.services);
  assert.deepEqual(pusher.environment, [...baselinePusher.environment, executorEnvironment, "JOE_V2_STAGE_SOCKET=/run/joe-household-v2/stage.sock"]);
  assert.deepEqual(pusher.volumes, [...baselinePusher.volumes, "/run/joe-household-v2:/run/joe-household-v2:rw"]);
  assert.equal(service.image, pusher.image);
  assert.equal(pusher.image, "hsb0-joe-board-pusher:household-v2-switch-set-r16d-202610201800");
  assert.equal(enabled.executorImage, pusher.image);
  assert.equal(service.network_mode, "none"); assert.equal(service.mem_limit, "128m"); assert.equal(service.memswap_limit, "128m");
  assert.equal(service.cpus, 1); assert.equal(service.pids_limit, 32); assert.equal(service.user, "1000:1000");
  assert.equal(service.read_only, true); assert.deepEqual(service.cap_drop, ["ALL"]); assert.deepEqual(service.security_opt, ["no-new-privileges:true"]);
  assert.equal(service.restart, "unless-stopped"); assert.equal(service.pull_policy, "never");
  assert.deepEqual(service.command, ["node", "v2-stage-supervisor.mjs"]);
  assert.deepEqual(service.environment, [`JOE_V2_STAGE_CHECKPOINT_DIR=${checkpointDir}`]);
  assert.deepEqual(service.volumes, ["/var/lib/joe-board-pusher/v2:/var/lib/joe-board-pusher/v2:rw", "/run/joe-household-v2:/run/joe-household-v2:rw", `${checkpointDir}:${checkpointDir}:rw`]);
  for (const key of ["env_file", "depends_on", "ports", "privileged"]) assert.equal(Object.hasOwn(service, key), false);
  assert.equal(Object.hasOwn(pusher, "depends_on"), false);
  assert.ok(enabled.exclusions.includes("joe-household-v2-stage"));
  assert.equal(enabled.spec.services["agent-mailbox"].image, "mailbox-fixture");
  const lab = labCompose({ stage: service, pusher }, "ops392-lab-1234", "ops392-lab-1234:local", "/synthetic-lab");
  for (const key of ["restart", "network_mode", "mem_limit", "memswap_limit", "cpus", "pids_limit", "read_only", "cap_drop", "security_opt", "user"]) {
    assert.deepEqual(lab.services.stage[key], service[key]);
  }
  assert.equal(lab.services.pusher.network_mode, pusher.network_mode);
  assert.deepEqual(lab.services.pusher.environment, pusher.environment);
  assert.equal(Object.hasOwn(lab.services.pusher, "env_file"), false);
  assert.deepEqual(lab.services.stage.volumes.slice(0, 2), ["state:/var/lib/joe-board-pusher/v2:rw", "ipc:/run/joe-household-v2:rw"]);
  assert.ok(!JSON.stringify(lab).includes("/run/agenix"));
});

test("OPS-556 handoff is isolated and the deployment day is fixed across board rollback", t => {
  const source = fs.readFileSync(path.join(repo, "hosts/hsb0/configuration.nix"), "utf8");
  for (const active of ["current", "v2"]) {
    const { spec } = hostEval(t, source, true, false, active, "2026-11-13");
    const pusher = spec.services["joe-board-pusher"];
    assert.deepEqual(pusher.environment.filter(v => v.startsWith("JOE_EQUITY_CLOSE_FIRST_DAY=")), ["JOE_EQUITY_CLOSE_FIRST_DAY=2026-11-13"]);
    assert.ok(pusher.volumes.includes("/var/lib/joe-desk-equity-closes:/var/lib/joe-desk-equity-closes:rw"));
    for (const [name, service] of Object.entries(spec.services)) {
      if (name === "joe-board-pusher") continue;
      assert.ok(!(service.volumes || []).some(v => String(v).includes("/var/lib/joe-desk-equity-closes")), name);
    }
  }
});

test("active v2 set (OPS-556): shared r24 image, v2 POST schema and read-only v2 mount, also when staging is disabled", t => {
  const source = fs.readFileSync(path.join(repo, "hosts/hsb0/configuration.nix"), "utf8");
  const release = JSON.parse(fs.readFileSync(path.join(repo, "hosts/csb0/joedesk-release.json"), "utf8"));
  const r17 = release.sets.v2.pusher.image;
  assert.equal(r17, "hsb0-joe-board-pusher:household-v2-switch-set-r24-202611172230");
  assert.equal(release.sets.v2.executor.image, r17);
  for (const enabled of [true, false]) {
    const v2 = hostEval(t, source, enabled, false, "v2");
    const pusher = v2.spec.services["joe-board-pusher"];
    assert.equal(pusher.image, r17);
    assert.equal(v2.executorImage, r17);
    assert.ok(pusher.environment.includes("JOE_PUSH_SCHEMA=inspr.joe.household.v2"));
    assert.ok(pusher.environment.includes(`JOE_V2_CONTRACT_REV=${contractRevision}`));
    assert.ok(pusher.volumes.includes("/var/lib/joe-board-pusher/v2:/var/lib/joe-board-pusher/v2:ro"));
    assert.equal(Object.hasOwn(v2.spec.services, "joe-household-v2-stage"), enabled);
    if (enabled) {
      const service = v2.spec.services["joe-household-v2-stage"];
      assert.equal(service.image, r17);
      assert.ok(!pusher.environment.some(entry => entry.split("=")[0] === "JOE_V2_STAGE_CHECKPOINT_DIR"));
      assertCheckpointIsolated(v2.spec.services);
      assert.deepEqual([...(service.environment ?? [])].sort(), [
        `JOE_V2_CONTRACT_REV=${contractRevision}`,
        `JOE_V2_STAGE_CHECKPOINT_DIR=${checkpointDir}`,
      ].sort());
      assert.deepEqual(service.volumes, ["/var/lib/joe-board-pusher/v2:/var/lib/joe-board-pusher/v2:rw", "/run/joe-household-v2:/run/joe-household-v2:rw", `${checkpointDir}:${checkpointDir}:rw`]);
    }
  }
  const v1 = hostEval(t, source, true, false, "current").spec.services["joe-board-pusher"];
  assert.ok(!v1.environment.some(e => e.startsWith("JOE_PUSH_SCHEMA=")));
  assert.ok(!v1.volumes.some(v => v.startsWith("/var/lib/joe-board-pusher/v2:")));
});

test("rev-11 host configuration changes only the pusher and stager service declarations", t => {
  const source = fs.readFileSync(path.join(repo, "hosts/hsb0/configuration.nix"), "utf8");
  const prior = run("git", ["show", "c15ecd9f:hosts/hsb0/configuration.nix"], { cwd: repo });
  const before = hostEval(t, prior, true, false, "v2").spec.services;
  const after = hostEval(t, source, true, false, "v2").spec.services;
  assert.deepEqual(Object.keys(after).sort(), Object.keys(before).sort());
  assert.deepEqual(Object.keys(after).filter(name => JSON.stringify(after[name]) !== JSON.stringify(before[name])).sort(),
    ["joe-board-pusher", "joe-household-v2-stage"]);
});

test("real Nix relative-path source filter preserves full verified closure and excludes test/fixture JSON", async t => {
  const source = fs.readFileSync(path.join(repo, "hosts/hsb0/configuration.nix"), "utf8");
  const files = hostEval(t, source, true, true);
  assert.ok(files.includes("contracts.lock.json"));
  assert.equal(files.filter(n => n.startsWith("contracts/")).length, 17);
  assert.ok(!files.some(n => n.endsWith(".test.mjs") || n.endsWith(".masked.json") || n.startsWith("fixtures/") || n.startsWith("nested/")));
  const directory = temp(t);
  for (const name of files) { fs.mkdirSync(path.dirname(path.join(directory, name)), { recursive: true }); fs.copyFileSync(path.join(root, name), path.join(directory, name)); }
  for (const check of await verifiers(directory)) assert.equal(check(), true);
});

test("Dockerfile verifies closure and probes flock while preserving base digests and npm install", () => {
  const docker = fs.readFileSync(path.join(root, "Dockerfile"), "utf8");
  const old = run("git", ["show", "ae2caf7d:hosts/hsb0/docker/joe-board-pusher/Dockerfile"], { cwd: repo });
  assert.deepEqual(docker.match(/^FROM .*$/gm), old.match(/^FROM .*$/gm));
  assert.match(docker, /^RUN npm ci --omit=dev$/m);
  assert.match(docker, /COPY contracts\/ \.\/contracts\//);
  assert.match(docker, /RUN node verify-contracts-entry\.mjs/);
  assert.match(docker, /flock --no-fork --nonblock/);
  assert.doesNotMatch(docker, /apk upgrade/);
  for (const name of ["package.json", "package-lock.json"]) assert.equal(fs.readFileSync(path.join(root, name), "utf8"), run("git", ["show", `ae2caf7d:hosts/hsb0/docker/joe-board-pusher/${name}`], { cwd: repo }));
});

test("fixed verifier build entry cannot be bypassed with argv", t => {
  const directory = temp(t); copyClosure(directory);
  for (const name of ["verify-contracts.mjs", "verify-contracts-entry.mjs"]) fs.copyFileSync(path.join(root, name), path.join(directory, name));
  const entry = path.join(directory, "verify-contracts-entry.mjs");
  assert.equal(spawnSync(process.execPath, [entry, "ignored"]).status, 0);
  fs.appendFileSync(path.join(directory, "contracts/index.mjs"), "\n");
  assert.notEqual(spawnSync(process.execPath, [entry, "ignored"]).status, 0);
  assert.doesNotMatch(fs.readFileSync(path.join(root, "verify-contracts.mjs"), "utf8"), /process\.argv/);
});

test("Linux rehearsal refuses fleet hosts and remote Docker; cadence assertions fail closed", () => {
  for (const name of ["hsb0", "HSB8.example.invalid", "csb1", "agm-production", ""]) assert.throws(() => requireWorkstation(name));
  for (const name of ["workstation", "colima", "ubuntu-runner"]) assert.doesNotThrow(() => requireWorkstation(name));
  for (const endpoint of ["ssh://host", "tcp://127.0.0.1:2375", "unix://relative", ""]) assert.throws(() => requireLocalEndpoint(endpoint));
  assert.equal(requireLocalEndpoint("unix:///synthetic/docker.sock"), "unix:///synthetic/docker.sock");
  const valid = { equal: true, posts: 3, gaps: [22000, 30000], failures: 0 };
  assert.doesNotThrow(() => assertCadence(valid, 30000));
  for (const delta of [{ equal: false }, { posts: 1 }, { failures: 1 }, { gaps: [22000, 60000] }]) assert.throws(() => assertCadence({ ...valid, ...delta }, 30000));
});
