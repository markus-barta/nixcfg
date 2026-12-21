import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import {
  json,
  once,
  read,
  readBytes,
  scratchRoot,
  write,
} from "../modules/joedesk-chain/bin/lib/edit.mjs";

function worktree(t) {
  const cwd = process.cwd();
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "jd-bin-scratch-"));
  const repo = path.join(scratch, "joe");
  fs.mkdirSync(repo);
  process.chdir(repo);
  t.after(() => {
    process.chdir(cwd);
    fs.rmSync(scratch, { recursive: true });
  });
  return scratch;
}

test("scratch inputs require an explicit root and writes stay in the worktree", (t) => {
  const scratch = worktree(t);
  const evidence = path.join(scratch, "live.json");
  fs.writeFileSync(evidence, '{"version":"1"}');
  assert.equal(json(evidence, scratchRoot(scratch)).version, "1");
  assert.throws(() => scratchRoot(path.dirname(scratch)));
  assert.throws(() => read(evidence));
  assert.throws(() => read("../live.json"));
  assert.throws(() => write(evidence, "changed"));
  assert.throws(() => write("../joe-other/file", "changed"), /outside root/);
  write("release.json", { version: "long" });
  write("release.json", { version: "2" });
  assert.equal(read("release.json"), '{\n  "version": "2"\n}\n');
});

test("reject links and non-files before reading or truncating", (t) => {
  worktree(t);
  fs.mkdirSync("../outside");
  fs.writeFileSync("../outside/data", "intact");
  fs.symlinkSync("../outside/data", "leaf");
  fs.symlinkSync("..", "parent");
  fs.linkSync("../outside/data", "hard");
  fs.mkdirSync("directory");
  for (const file of ["leaf", "parent/outside/data", "hard", "directory"]) {
    assert.throws(() => read(file));
    assert.throws(() => write(file, "changed"));
  }
  assert.equal(fs.readFileSync("../outside/data", "utf8"), "intact");
});

test("reseal reads the checked descriptor even if its name is replaced", (t) => {
  worktree(t);
  const bytes = Buffer.from([0, 255, 128]);
  fs.writeFileSync("member", bytes);
  const { fstatSync } = fs;
  t.mock.method(fs, "fstatSync", (fd) => {
    const info = fstatSync(fd);
    fs.renameSync("member", "original");
    fs.writeFileSync("member", "replacement");
    return info;
  });
  assert.deepEqual(readBytes("member"), bytes);
  assert.equal(fs.readFileSync("member", "utf8"), "replacement");
});

test("a parent swap cannot redirect a write", (t) => {
  worktree(t);
  fs.mkdirSync("release");
  fs.writeFileSync("release/file", "before");
  fs.writeFileSync("../file", "outside");
  const { readlinkSync } = fs;
  t.mock.method(fs, "readlinkSync", (fdPath) => {
    const parent = readlinkSync(fdPath);
    fs.renameSync("release", "original");
    fs.symlinkSync("..", "release");
    return parent;
  });
  write("release/file", "after");
  assert.equal(fs.readFileSync("original/file", "utf8"), "after");
  assert.equal(fs.readFileSync("../file", "utf8"), "outside");
});

test("once requires exactly one literal or global regex match", () => {
  assert.equal(once("a.*b", ".*", "$&"), "a$&b");
  assert.equal(
    once("a\nb2", /^b(\d)$/gm, (_, n) => n),
    "a\n2",
  );
  for (const pattern of [/a/g, /b/g, "a", "b"]) {
    assert.throws(() => once("aa", pattern, "x"));
  }
  assert.throws(() => once("a", /a/, "x"), /global/);
});

const bin = fileURLToPath(
  new URL("../modules/joedesk-chain/bin/", import.meta.url),
);
const head = "b".repeat(40);
const required = {
  "format-check.yml": ['📄 Check code formatting with "just format"'],
  "check.yml": [
    "Classify JoeDesk board pin",
    "JoeDesk board and Results contracts",
    "Farbspiel v3 VM gate",
    "Pharos fleet release compatibility",
    "🔎️ Eval flake (csb0)",
    "🔎️ Eval flake — all hosts",
  ],
  "ci.yml": ["package", "docker", "browser", "release-set"],
};

function green(workflow, jobs, count = jobs.length) {
  const result = spawnSync(
    "bash",
    [
      "-c",
      'source lib/ci.sh; pr_jobs "$1" "$2" 123 <<<"$3"',
      "test",
      workflow,
      head,
      JSON.stringify({ total_count: count, jobs }),
    ],
    {
      cwd: bin,
      stdio: ["ignore", "pipe", "pipe"],
      timeout: 5000,
      encoding: "utf8",
    },
  );
  assert.ifError(result.error);
  return result.status === 0 && result.stdout.trim() === "success";
}

for (const [workflow, names] of Object.entries(required)) {
  test(`${workflow} requires every mandatory job to succeed on the verified SHA`, () => {
    const jobs = names.map((name) => ({
      name,
      run_id: 123,
      head_sha: head,
      status: "completed",
      conclusion: "success",
    }));
    assert.ok(green(workflow, jobs));
    assert.ok(
      !green(
        workflow,
        jobs.map((job) => ({ ...job, conclusion: "skipped" })),
      ),
    );
    for (const job of jobs) {
      const others = jobs.filter((other) => other !== job);
      assert.ok(!green(workflow, others));
      assert.ok(
        !green(workflow, [...others, { ...job, conclusion: "skipped" }]),
      );
    }
    const extra = { ...jobs[0], name: "optional" };
    assert.equal(
      green(workflow, [...jobs, { ...extra, conclusion: "skipped" }]),
      workflow === "check.yml",
    );
    for (const change of [
      { status: "queued" },
      { status: "in_progress" },
      { conclusion: "cancelled" },
      { conclusion: "failure" },
      { conclusion: "timed_out" },
      { conclusion: "neutral" },
      { head_sha: "a".repeat(40) },
      { run_id: 124 },
      { name: jobs[0].name },
    ]) {
      assert.ok(!green(workflow, [...jobs, { ...extra, ...change }]));
    }
    assert.ok(!green(workflow, jobs, jobs.length + 1));
  });
}

test("pin runs must match this PR, workflow, branch, event and head, including reruns", () => {
  const run = {
    id: 123,
    run_number: 1,
    run_attempt: 1,
    head_sha: head,
    head_repository: { full_name: "markus-barta/nixcfg" },
    head_branch: "work/joed-r70-pin",
    event: "pull_request",
    path: ".github/workflows/check.yml",
    pull_requests: [{ number: 42, base: { ref: "main" } }],
    status: "completed",
    conclusion: "success",
  };
  function select(rows) {
    return spawnSync(
      "bash",
      [
        "-c",
        'source lib/ci.sh; pr_run markus-barta/nixcfg 42 work/joed-r70-pin "$1" check.yml <<<"$2"',
        "test",
        head,
        JSON.stringify({ total_count: rows.length, workflow_runs: rows }),
      ],
      {
        cwd: bin,
        stdio: ["ignore", "pipe", "pipe"],
        timeout: 5000,
        encoding: "utf8",
      },
    ).stdout.trim();
  }
  assert.equal(select([run]), "123\t1");
  assert.equal(
    select([{ ...run, run_attempt: 2, status: "queued" }, run]),
    "pending",
  );
  assert.equal(
    select([run, { ...run, id: 124, run_number: 2, conclusion: "failure" }]),
    "failed",
  );
  for (const change of [
    { event: "push" },
    { head_sha: "c".repeat(40) },
    { head_branch: "main" },
    { path: ".github/workflows/format-check.yml" },
    { pull_requests: [] },
    { head_repository: { full_name: "fork/nixcfg" } },
  ]) {
    assert.notEqual(select([{ ...run, ...change }]), "123\t1");
  }
});

test("OPS provisioning gives one final permission list for both repositories", () => {
  const module = fs.readFileSync(path.join(bin, "../default.nix"), "utf8");
  const permissions =
    "Contents R/W, Pull requests R/W, Actions R, Administration R, Metadata R";
  assert.ok(
    module.includes(
      "markus-barta/joedesk and markus-barta/nixcfg ONLY\n#    " + permissions,
    ),
  );
  assert.ok(module.replace(/\s+/g, " ").includes("Grant " + permissions + "."));
});

test("rebuild, verify PR-title releases and merge only on strict, queue-free main", (t) => {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), "jd-tests-"));
  t.after(() => fs.rmSync(temp, { recursive: true }));
  execFileSync("bash", ["tests/joedesk-chain.sh", temp], {
    cwd: fileURLToPath(new URL("../", import.meta.url)),
    stdio: ["ignore", "pipe", "pipe"],
    timeout: 60000,
  });
  const trace = fs
    .readFileSync(path.join(temp, "jobs", "success", "trace"), "utf8")
    .trim()
    .split("\n");
  const preflight = trace.slice(0, trace.indexOf("build"));
  assert.equal(preflight[0], "api user");
  assert.equal(
    trace.filter((line) => line.startsWith("api --method ")).length,
    2,
  );
  assert.ok(!trace.includes("mailbox"));
  assert.ok(!trace.includes("health"));
  for (const [pr, repo] of [
    [42, "joedesk"],
    [43, "nixcfg"],
  ]) {
    const api = `repos/markus-barta/${repo}`;
    const merge = trace.findIndex((line) =>
      line.startsWith(`api --method PUT ${api}/pulls/${pr}/merge `),
    );
    assert.ok(merge >= 0);
    assert.match(trace[merge], / -f sha=[a-f0-9]{40} -f merge_method=merge$/);
    const ref = merge - (repo === "nixcfg" ? 2 : 1);
    if (repo === "nixcfg") assert.equal(trace[merge - 1], "approval");
    assert.equal(trace[ref], `api ${api}/git/ref/heads/main`);
    assert.ok(trace[ref - 1].startsWith("api graphql "));
    assert.ok(trace[ref - 1].includes(`-F number=${pr} `));
    const policy = [
      `api ${api}/branches/main`,
      `api ${api}/rules/branches/main --paginate --slurp`,
      `api ${api}/${repo === "nixcfg" ? "rulesets/19" : "branches/main/protection"}`,
    ];
    assert.deepEqual(trace.slice(ref - 1 - policy.length, ref - 1), policy);
    for (const call of [...policy, `api ${api}/actions/runs?per_page=1`]) {
      assert.ok(preflight.includes(call));
    }
    assert.equal(
      trace[merge + 1],
      `pr view ${pr} -R markus-barta/${repo} --json number,state,mergeCommit`,
    );
    assert.ok(trace[merge + 2].startsWith(`fetch ${repo} `));
  }
});
