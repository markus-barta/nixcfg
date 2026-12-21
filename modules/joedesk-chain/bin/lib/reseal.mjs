import {
  git,
  json,
  once,
  read,
  readBytes,
  requireThat,
  sha,
  write,
} from "./edit.mjs";

const path = "release/closure.json",
  checker = "scripts/check-release.mjs";
const closure = json(path),
  old = sha(read(path));
const tracked = new Set(git("ls-files", "-z").split("\0"));
requireThat(
  closure.schema === "joedesk.runtime-closure.v1",
  "unrecognized closure format",
);
closure.candidate_version = json("release.json").version;
for (const entry of closure.files) {
  const f = entry.path;
  if (!tracked.has(f) || f.includes(".."))
    throw new Error("JD-STOP: unexpected closure member " + f);
  const bytes = readBytes(f);
  entry.size = bytes.length;
  entry.sha256 = sha(bytes);
}
const contracts = closure.files.filter((f) => f.path.startsWith("contracts/"));
requireThat(
  sha(JSON.stringify(contracts)) ===
    json("release/contracts.json").contract_set_sha256,
  "contract set changed, review manifest and downstream compatibility",
);
write(path, closure);
const digest = sha(read(path));
write(
  checker,
  once(
    read(checker),
    "export const CLOSURE_SHA256 = '" + old + "';",
    "export const CLOSURE_SHA256 = '" + digest + "';",
  ),
);
console.error("closure " + digest);
