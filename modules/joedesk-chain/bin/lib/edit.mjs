import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
export const sha = (bytes) => createHash("sha256").update(bytes).digest("hex");
export const git = (...args) =>
  execFileSync("git", args, { encoding: "utf8" }).trimEnd();
export function requireThat(ok, reason) {
  if (!ok) {
    console.error("JD-STOP: " + reason);
    process.exit(1);
  }
}
export function read(file) {
  requireThat(
    fs.realpathSync(file) === path.resolve(file),
    "unexpected symlink in " + file,
  );
  requireThat(fs.lstatSync(file).isFile(), "expected regular file " + file);
  return fs.readFileSync(file, "utf8");
}
export const json = (file) => JSON.parse(read(file));
export const write = (file, value) =>
  fs.writeFileSync(
    file,
    typeof value === "string" ? value : JSON.stringify(value, null, 2) + "\n",
  );
export function once(text, pattern, replacement) {
  const count =
    typeof pattern === "string"
      ? text.split(pattern).length - 1
      : [...text.matchAll(new RegExp(pattern.source, pattern.flags + "g"))]
          .length;
  requireThat(
    count === 1,
    "expected one match for " +
      String(pattern).slice(0, 90) +
      ", found " +
      count,
  );
  return text.replace(
    pattern,
    typeof replacement === "function" ? replacement : () => replacement,
  );
}
