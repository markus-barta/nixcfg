import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
export const sha = (bytes) => createHash("sha256").update(bytes).digest("hex");
export const git = (...args) =>
  execFileSync("git", args, { encoding: "utf8" }).trimEnd();
export function requireThat(ok, reason) {
  assert.ok(ok, "JD-STOP: " + reason);
}

// common.sh puts both worktrees directly under the same scratch directory.
export function scratchRoot(dir) {
  const root = path.dirname(process.cwd());
  if (path.resolve(dir) !== root)
    throw new Error("JD-STOP: unexpected scratch directory");
  return root;
}

const { O_RDONLY, O_WRONLY, O_CREAT, O_DIRECTORY, O_NOFOLLOW, O_NONBLOCK } =
  fs.constants;

function withDescriptor(file, flags, use) {
  const fd = fs.openSync(file, flags | O_NOFOLLOW | O_NONBLOCK);
  try {
    return use(fd);
  } finally {
    fs.closeSync(fd);
  }
}

function withFile(file, root, flags, use) {
  const resolved = path.resolve(root, file);
  if (!resolved.startsWith(root + path.sep))
    throw new Error("JD-STOP: file outside root " + file);

  // The Linux build sandbox mounts /proc. Pin the parent and check its actual
  // location before opening the leaf through that descriptor, even for creates.
  const parent = path.dirname(resolved);
  return withDescriptor(parent, O_RDONLY | O_DIRECTORY, (dir) => {
    const pinned = "/proc/self/fd/" + dir;
    if (fs.readlinkSync(pinned) !== parent)
      throw new Error("JD-STOP: unexpected symlink in " + file);
    const target = path.join(pinned, path.basename(resolved));
    return withDescriptor(target, flags, (fd) => {
      const info = fs.fstatSync(fd);
      if (!info.isFile() || info.nlink !== 1)
        throw new Error("JD-STOP: expected single-link regular file " + file);
      return use(fd);
    });
  });
}

export function readBytes(file, root = process.cwd()) {
  return withFile(file, root, O_RDONLY, (fd) => fs.readFileSync(fd));
}
export const read = (file, root) => readBytes(file, root).toString("utf8");
export const json = (file, root) => JSON.parse(read(file, root));
export function write(file, value) {
  const text =
    typeof value === "string" ? value : JSON.stringify(value, null, 2) + "\n";
  withFile(file, process.cwd(), O_WRONLY | O_CREAT, (fd) => {
    fs.ftruncateSync(fd);
    fs.writeFileSync(fd, text);
  });
}

export function once(text, pattern, replacement) {
  let count;
  if (typeof pattern === "string") {
    count = text.split(pattern).length - 1;
  } else {
    if (
      !(pattern instanceof RegExp) ||
      !pattern.global ||
      pattern.lastIndex !== 0
    )
      throw new Error("JD-STOP: expected a global RegExp at index zero");
    count = [...text.matchAll(pattern)].length;
  }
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
