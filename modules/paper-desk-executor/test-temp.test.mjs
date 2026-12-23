import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const here = import.meta.dirname;

test("OPS-389 temporary directories are gone when the process ends, also after a failure", () => {
  for (const ending of ["", "process.exit(3);", "throw new Error('test failure');"]) {
    const child = spawnSync(process.execPath, ["--input-type=module", "-e", `
      import { mkdirSync, writeFileSync } from "node:fs";
      import { tempDir } from "./test-temp.mjs";
      const directory = tempDir("ops389-");
      mkdirSync(directory + "/nested"); writeFileSync(directory + "/nested/file", "x");
      console.log(directory);
      ${ending}`], { cwd: here, encoding: "utf8", timeout: 10_000 });
    const directory = child.stdout.trim();
    assert.match(path.basename(directory), /^ops389-/, child.stderr);
    assert.equal(existsSync(directory), false, ending);
  }
});

test("OPS-389 every test of this module takes its temporary directories from the helper", () => {
  const tests = readdirSync(here).filter((name) => name.endsWith(".test.mjs") && name !== path.basename(import.meta.filename));
  assert.ok(tests.length > 10);
  assert.deepEqual(tests.filter((name) => /\bmkdtemp/.test(readFileSync(path.join(here, name), "utf8"))), []);
});
