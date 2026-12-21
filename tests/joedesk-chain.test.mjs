import assert from "node:assert/strict";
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
