// Temporary directories for this module's tests. They are removed when the test
// process ends, whatever the result; one run used to leave about 280 (OPS-389).
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

const created = [];
process.once("exit", () => { for (const directory of created) rmSync(directory, { recursive: true, force: true }); });

export function tempDir(prefix) {
  const directory = mkdtempSync(path.join(tmpdir(), prefix));
  created.push(directory);
  return directory;
}
