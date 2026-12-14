// NIX-516 — run in a Cursor CLI bundle directory after check-auto-update.mjs
// failed on a new release. Prints the code to review on stderr and the hashes
// to pin on stdout. Pin them in auto-update-review.json only after reading the
// regions: trace minified imports to both the Cursor updater and the Grok
// switch. Check the option reaches the guard, the installed bundle disables
// the chat timer and startup reconciliation, and no other path runs either
// automatically. Pin the installed (patched) bytes, not the raw tarball.
//
//   cd <store path>/share/cursor-agent
//   ./node <repo>/pkgs/cursor-agent/review-auto-update.mjs >hashes.json 2>regions.txt
import { scan } from "./auto-update-scan.mjs";

const { occurrences, modules, shown, problems } = scan();
console.error(shown.join("\n\n"));
for (const problem of problems) console.error(`problem: ${problem}`);
console.log(JSON.stringify({ occurrences, modules }, null, 2));
