import fs from "node:fs";
import { pathToFileURL } from "node:url";
import {
  git,
  json,
  once,
  read,
  requireThat,
  scratchRoot,
  write,
} from "./edit.mjs";
const { reserveVersion } = await import(
  pathToFileURL(process.cwd() + "/release/versioning.mjs")
);
const [dir, previous, priorPR, utc, evidence] = process.argv.slice(2);
const scratch = scratchRoot(dir);
const active = json("release.json"),
  prep = json("release/preparation.json");
const live = json(evidence, scratch),
  last = prep.previous_release,
  old = prep.reservation;
const next = reserveVersion(active, utc);
const p = active.release_sequence,
  n = next.release_sequence,
  v = active.version;
requireThat(
  active.release_channel === "stable" &&
    next.version > v &&
    old.version === v &&
    last.release_sequence === p - 1 &&
    prep.ticket === null,
  "unexpected reservation or ticket",
);
requireThat(
  live.version === v &&
    (!live.source || live.source === previous) &&
    /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(Z|[+-]\d\d:\d\d)$/.test(live.at) &&
    Date.parse(live.at) >= Date.parse(old.reserved_at) &&
    Date.parse(live.at) <= Date.parse(utc),
  "need a verified previous deployment version and timestamp",
);
if (fs.existsSync("adoption/" + v + ".json"))
  throw new Error("JD-STOP: adoption record present, review release evidence");
const stamp = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Europe/Vienna",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
}).format(new Date(live.at));
const note =
  "live on csb0 since " +
  stamp +
  " Europe/Vienna; /joe/healthz verified; no adoption record in this repository";
const changes = read("changes", scratch)
  .trim()
  .split("\n")
  .map((line) => JSON.parse(line));
requireThat(
  changes.length &&
    changes.every((c) => c.title && !/[\x00-\x1f]/.test(c.title)),
  "missing PR titles",
);
const summary =
  changes
    .map((c) => c.title.replace(/[. ]+$/, "") + " (#" + c.number + ")")
    .join(". ") + ".";
const title =
  changes.length === 1
    ? changes[0].title
    : "Release " + n + " · " + changes.map((c) => "#" + c.number).join(", ");
const releaseNote =
  "Release " + n + ": " + summary + " The contract set is unchanged.";
const quote = JSON.stringify;
const prev = {
  product: active.product,
  version_scheme: active.version_scheme,
  version: v,
  release_channel: active.release_channel,
  release_sequence: p,
};
prep.previous_release = {
  ...prev,
  status: "published-candidate",
  source_branch: "main",
  source_commit: previous,
  release_set_ticket: null,
  disposition: "deployed",
  deployed: true,
  note,
};
prep.last_deployed_release = { ...prev, note };
prep.reservation = { ...next, reserved_at: utc };
write("release/preparation.json", prep);
write("release.json", { ...active, ...next, note: releaseNote });
write(
  "package.json",
  once(
    read("package.json"),
    '"version": "' + v + '"',
    '"version": "' + next.version + '"',
  ),
);
for (const f of ["public/joe/index.html", "test/account-hero.mjs"]) {
  const text = read(f);
  requireThat(text.includes(v), f + " missing previous version");
  write(
    f,
    text
      .replaceAll(v, next.version)
      .replaceAll(
        v.replaceAll(".", "\\."),
        next.version.replaceAll(".", "\\."),
      ),
  );
}
const uiFile = "public/joe/joe-version.js";
let ui = read(uiFile);
const oldTitle = ui.match(
  /VERSION_HISTORY: \[\s*\{\s*version: "[0-9.]+",\s*versionScheme: "inspr-calver-3",\s*date: "[0-9-]+",\s*title: ("(?:\\.|[^"\\])*"),/,
);
requireThat(
  oldTitle && ui.includes(quote(active.note)),
  "About history format changed",
);
ui = once(
  ui,
  'APP_VERSION: "' + v + '"',
  'APP_VERSION: "' + next.version + '"',
);
ui = once(ui, "RELEASE_SEQUENCE: " + p + ",", "RELEASE_SEQUENCE: " + n + ",");
ui = once(
  ui,
  "VERSION_HISTORY: [",
  `VERSION_HISTORY: [
      {
        version: "${next.version}",
        versionScheme: "inspr-calver-3",
        date: "${utc.slice(0, 10)}",
        title: ${quote(title)},
        changes: [
          ${quote(releaseNote)},
        ],
      },`,
);
write(uiFile, ui);

const count = p - 24; // Calendar history starts at 26. Count also includes the footer.
function order(text) {
  return once(
    text,
    `sequence ${p}, deployed sequences ${p - 1},`,
    `sequence ${n}, deployed sequences ${p}, ${p - 1},`,
  );
}
let preview = order(read("test/preview-capture.mjs"));
preview = once(
  preview,
  /versions\.length, \d+, 'P6 expects the footer and [\w-]+ calendar releases/g,
  `versions.length, ${count + 1}, 'P6 expects the footer and ${count} calendar releases`,
);
preview = once(
  preview,
  `history.slice(0, ${count}), [activeRelease.version,`,
  `history.slice(0, ${count + 1}), [activeRelease.version, '${v}',`,
);
write("test/preview-capture.mjs", preview);
let browser = order(read("scripts/browser-p6.mjs"));
browser = once(
  browser,
  "version.all.length === " + count,
  "version.all.length === " + (count + 1),
);
browser = once(
  browser,
  "version.all.includes(preparation.last_deployed_release.version)",
  (s) => s + ` && version.all.includes('${last.version}')`,
);
browser = once(browser, /^.*About shows sequence .*$/gm, (line) => {
  const shifted = line.replace(/history\[(\d+)\]/g, (s, i) =>
    +i < 2 ? s : "history[" + (+i + 1) + "]",
  );
  return once(
    shifted,
    "history[1] === preparation.previous_release.version",
    (s) => s + ` && history[2] === '${last.version}'`,
  );
});
write("scripts/browser-p6.mjs", browser);

let tests = read("test/release.mjs");
tests = tests
  .replaceAll("test('release " + p + " ", "test('release " + n + " ")
  .replaceAll("test('release " + p + ":", "test('release " + n + ":");
tests = once(
  tests,
  `sequence ${p} follows deployed ${p - 1}`,
  `sequence ${n} follows deployed ${p}`,
);
tests = once(tests, `no release-${p} ticket`, `no release-${n} ticket`);
tests = once(
  tests,
  `next.release_sequence, ${p});`,
  `next.release_sequence, ${n});`,
);
tests = once(
  tests,
  /^  assert\.equal\(active.note, .*$/gm,
  `  assert.equal(active.note, ${quote(releaseNote)});`,
);
tests = once(
  tests,
  /  assert\.deepEqual\(oldRelease, \{[\s\S]+?\n  \}\);/g,
  (block) =>
    block
      .replace(last.version, v)
      .replace("release_sequence: " + (p - 1), "release_sequence: " + p)
      .replace(last.source_commit, previous)
      .replace(last.note, note),
);
tests = once(
  tests,
  `  assert.equal(fs.existsSync(new URL('../adoption/${last.version}.json', import.meta.url)), false);`,
  (s) => s + "\n" + s.replace(last.version, v),
);
tests = once(
  tests,
  `lastDeployed.version, '${last.version}'`,
  `lastDeployed.version, '${v}'`,
);
tests = once(
  tests,
  `lastDeployed.release_sequence, ${p - 1}`,
  `lastDeployed.release_sequence, ${p}`,
);
tests = once(
  tests,
  `lastDeployed.note, '${last.note}'`,
  `lastDeployed.note, '${note}'`,
);
tests = once(
  tests,
  /  assert\.deepEqual\(ui\.VERSION_HISTORY\[1\],[\s\S]*?prep\.anchor\.last_legacy_version\);/g,
  (block) => {
    const shifted = block.replace(
      /ui\.VERSION_HISTORY\[(\d+)\](?!\.version, lastDeployed)/g,
      (_, i) => "ui.VERSION_HISTORY[" + (+i + 1) + "]",
    );
    return (
      `  assert.deepEqual(ui.VERSION_HISTORY[1], {
    version: oldRelease.version, versionScheme: 'inspr-calver-3', date: '${old.reserved_at.slice(0, 10)}',
    title: ${oldTitle[1]},
    changes: [${quote(active.note)}],
  });
` + once(shifted, "version: oldRelease.version,", `version: '${last.version}',`)
    );
  },
);
const earlier = new Date(Date.parse(old.reserved_at) - 1000)
  .toISOString()
  .replace(".000Z", "Z");
tests = once(
  tests,
  /^  for \(const \[version, reserved_at\] of .*$/gm,
  `  for (const [version, reserved_at] of [['${v}', '${old.reserved_at}'], ['${earlier.replace(/\D/g, "").slice(2)}.0.0', '${earlier}']]) {`,
);
write("test/release.mjs", tests);

const md = (s) => s.replace(/[\\\[\]<>*_`]/g, "\\$&");
const published = `published on \`main\` at \`${previous}\` by PR #${priorPR}`;
const fact = `Sequence ${p} (\`${v}\`) was ${published} and ${note.replaceAll("; ", ". ")}.`;
const contract = json("release/contracts.json");
const section = `
## Release ${n} candidate

Reserved \`${next.version}\` at \`${utc}\` using \`inspr-calver-3\`, stable sequence ${n}.
The release ticket is \`null\`. The base is \`${git("rev-parse", "HEAD")}\`.

${changes.map((c) => "- #" + c.number + " " + md(c.title) + " (\`" + c.headRefOid + "\`)").join("\n")}

${fact} Both previous and last deployed release refer to that sequence.
The contract set remains at revision ${contract.manifest_revision} with SHA256 \`${contract.contract_set_sha256}\`.

- ${md(releaseNote)}

Publication and deployment require separate approval.
`;
for (const file of ["README.md", "docs/adr/0001-joedesk-architecture.md"]) {
  let text = read(file);
  requireThat(
    text.includes("## Release " + p + " candidate") &&
      !text.includes("## Release " + n + " candidate"),
    "unexpected candidate sections in " + file,
  );
  if (file === "README.md") {
    text = once(
      text,
      /^\*\*Candidate version:\*\* .+$/gm,
      `**Candidate version:** \`${next.version}\` (\`inspr-calver-3\`, stable sequence ${n}), reserved once at \`${utc}\`. ${md(summary)} No release-${n} ticket is recorded. \`release.json\` is authoritative for this candidate.`,
    );
    text = once(
      text,
      /^\*\*Last deployed release:\*\* [\s\S]+?\`deployed: true\` on \`previous_release\`\./gm,
      (
        block,
      ) => `**Last deployed release:** \`inspr-calver-3\` / \`${v}\` / sequence ${p},
${published} and
${note}.
Both \`previous_release\` and \`last_deployed_release\` record sequence ${p}, with disposition \`deployed\` and
\`deployed: true\` on \`previous_release\`.
Sequence ${p - 1} (\`${last.version}\`) was ${block.slice(block.indexOf("published on"), block.indexOf("Both \`previous_release\`")).trim()}`,
    );
    text = once(
      text,
      "current build, deployed sequences " + (p - 1),
      `current build, deployed sequences ${p}, ${p - 1}`,
    );
    text = once(
      text,
      `sequence-${p} candidate has not`,
      `sequence-${n} candidate has not`,
    );
    text = once(text, "tag \`v" + v + "\`", "tag \`v" + next.version + "\`");
  }
  write(file, text + section);
}
console.error("Reserved " + next.version + " at " + utc);
