// NIX-516 — scans the Cursor CLI bundle in the current directory for the code
// that decides whether it updates itself. Shared by check-auto-update.mjs
// (installCheck, T85) and review-auto-update.mjs (re-pinning after a review).
//
// It records the exact bytes, nothing normalised, of
// - windows around option names, update markers and startup reconciliation;
// - the updater and Grok switch entry modules and their direct callers.
//   Since December the bundle minifies even the updater exports (NB and S).
//   Pin the whole importing module so an extra call through a local alias
//   cannot hide outside the option windows. Keep the older named export too.
// Pattern checks on minified JavaScript kept missing new spellings, and
// normalising minified names hid real changes, so the check compares these
// bytes with a reviewed baseline instead of analysing them.
//
// Limit: code that reaches the updater, or decides the option, without these
// names and outside those modules (a second copy under another name, a name
// built at runtime) is not seen. The live check on the host (the imperative
// directory stays absent) is the behavioural backstop.
import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";

const NAMES = ["updateCursorAgent", "disableAutoUpdate", "disable-auto-update", "isAutoUpdate", "reconcileSwitchAtStartup"];
const BEFORE = 160;
const AFTER = 200;
const id = "[A-Za-z_$][\\w$]*";
const exportEntry = new RegExp(`[,{]updateCursorAgent:\\(\\)=>${id}[,}]`);
const updaterPath = /"\.\/src\/(?:commands\/update(?:-core)?|agent-host-switch\/(?:startup|reconcile))\.ts"/;
const moduleKey = () => new RegExp(`"\\.{1,2}/[^"]+"\\(${id},${id},${id}\\)\\{`, "g");
const hash = (text) => createHash("sha256").update(text).digest("hex");

export function scan() {
  const occurrences = {};
  const modules = {};
  const shown = [];
  const problems = [];
  let foundCore = false;
  const index = readFileSync("index.js", "utf8");
  const optionDefinitions = index.split('"--disable-auto-update","Disable auto-updates"').length - 1;
  if (optionDefinitions !== 1) problems.push(`index.js defines --disable-auto-update ${optionDefinitions} times, expected 1`);
  for (const file of readdirSync(".").filter((name) => name.endsWith(".js")).sort()) {
    const source = readFileSync(file, "utf8");
    for (const name of NAMES) {
      for (let at = source.indexOf(name); at >= 0; at = source.indexOf(name, at + name.length)) {
        const window = source.slice(Math.max(0, at - BEFORE), at + name.length + AFTER);
        occurrences[hash(window)] = (occurrences[hash(window)] ?? 0) + 1;
        shown.push(`--- ${file}@${at} (${name})\n${window}`);
      }
    }
    if (!updaterPath.test(source) && !exportEntry.test(source)) continue;
    const starts = [...source.matchAll(moduleKey())];
    const prefix = source.slice(0, starts[0]?.index ?? source.length);
    if (updaterPath.test(prefix) || exportEntry.test(prefix)) {
      problems.push(`${file}: cannot find the module containing an updater reference`);
    }
    for (const [i, start] of starts.entries()) {
      const body = source.slice(start.index, starts[i + 1]?.index ?? source.length);
      if (!updaterPath.test(body) && !exportEntry.test(body)) continue;
      if (body.startsWith('"./src/commands/update-core.ts"(') || exportEntry.test(body)) foundCore = true;
      modules[hash(body)] = (modules[hash(body)] ?? 0) + 1;
      shown.push(`--- ${file}@${start.index} (updater module)\n${body}`);
    }
  }
  if (Object.keys(occurrences).length === 0) problems.push("no updater or option names in the bundle");
  if (!foundCore) problems.push("no updater module in the bundle");
  return { occurrences, modules, shown, problems };
}
