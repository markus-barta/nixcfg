import {
  git,
  json,
  once,
  read,
  requireThat,
  scratchRoot,
  sha,
  write,
} from "./edit.mjs";
import path from "node:path";
import { isDeepStrictEqual } from "node:util";

const [dir, nar, modified, coordinate, integration] = process.argv.slice(2);
const scratch = scratchRoot(dir);
const artifact = "set/release-set.json";
const a = json(artifact, scratch),
  prep = json("joe/release/preparation.json", scratch);
const release = json("joe/release.json", scratch);
const boardPath = "hosts/csb0/joedesk-release.json",
  declaration = json(boardPath);
const board = declaration.sets.v2.board,
  prior = prep.previous_release;
const n = a.release_sequence,
  p = n - 1,
  rev = a.source.commit,
  old = board.rev;
const tag = "csb0-joe-board:source-" + rev,
  short = rev.slice(0, 7),
  older = old.slice(0, 7);
requireThat(
  declaration.active === "v2" &&
    board.release_sequence === p &&
    board.image === "csb0-joe-board:source-" + old &&
    prior.source_commit === old &&
    prior.version === board.version &&
    prior.release_sequence === p &&
    prior.deployed === true &&
    prep.last_deployed_release.version === prior.version &&
    prep.last_deployed_release.note === prior.note,
  "nixcfg board differs from previous deployed coordinate",
);
const time = prior.note.match(
  /^live on csb0 since (.+); \/joe\/healthz verified; no adoption record in this repository$/,
);
requireThat(time, "unexpected deployment evidence");
const when = time[1],
  live = `live ${when} with \`/joe/healthz\` verified and no adoption record`;
const v = board.version,
  ci = a.validation_run;
const c = a.contracts,
  r = c.manifest_revision;
const lock = json("flake.lock"),
  node = lock.nodes.joedesk;
requireThat(
  node.locked.rev === old &&
    node.original.rev === old &&
    node.locked.type === "github" &&
    node.locked.owner === "markus-barta" &&
    node.locked.repo === "joedesk" &&
    /^sha256-[A-Za-z0-9+/]{43}=$/.test(nar) &&
    Number.isSafeInteger(+modified),
  "unexpected locked input",
);
const oldLock = read("flake.lock");
let lockText = oldLock.replaceAll(old, rev);
lockText = once(lockText, node.locked.narHash, nar);
lockText = once(
  lockText,
  `"lastModified": ${node.locked.lastModified},\n        "narHash": "${nar}"`,
  `"lastModified": ${modified},\n        "narHash": "${nar}"`,
);
Object.assign(node.locked, { rev, narHash: nar, lastModified: +modified });
node.original.rev = rev;
requireThat(
  isDeepStrictEqual(JSON.parse(lockText), lock),
  "unexpected flake.lock changes",
);
write("flake.lock", lockText);
const flakeUrl = "github:markus-barta/joedesk/";
write("flake.nix", once(read("flake.nix"), flakeUrl + old, flakeUrl + rev));
let boardText = read(boardPath).replaceAll(old, rev);
boardText = once(boardText, v, a.version);
boardText = once(
  boardText,
  '"release_sequence": ' + p + ",",
  '"release_sequence": ' + n + ",",
);
Object.assign(board, {
  rev,
  version: a.version,
  release_sequence: n,
  image: tag,
});
requireThat(
  isDeepStrictEqual(JSON.parse(boardText), declaration),
  "unexpected downstream changes",
);
write(boardPath, boardText);
const rehearse = "scripts/rehearse-joedesk.mjs";
write(
  rehearse,
  once(
    read(rehearse),
    'const V2 = "' + old + '";',
    'const V2 = "' + rev + '";',
  ),
);

const test = "tests/T100-joedesk-release.py";
let t = read(test);
for (const [field, value] of Object.entries({
  PUBLISHED_CONTRACT_SET_SHA256: "'" + c.contract_set_sha256 + "'",
  PUBLISHED_CONTRACTS_JSON_SHA256: "'" + c.contracts_json_sha256 + "'",
  PUBLISHED_CONTRACT_MANIFEST_REVISION: r,
}))
  requireThat(
    t.includes(field + " = " + value + "\n"),
    "contract pin change requires review: " + field,
  );
const oldTree = t.match(/^PUBLISHED_TREE = '([a-f0-9]{40})'$/m)?.[1];
requireThat(
  oldTree &&
    oldTree === git("-C", scratch + "/joe", "rev-parse", old + "^{tree}"),
  "T100 previous tree mismatch",
);
t = once(t, `PUBLISHED = '${old}'`, `PUBLISHED = '${rev}'`);
t = once(t, oldTree, a.source.tree);
t = once(
  t,
  `board['version'] == '${v}' and board['release_sequence'] == ${p},`,
  `board['version'] == '${a.version}' and board['release_sequence'] == ${n},`,
);
t = once(
  t,
  /# unchanged from releases (\d+) (?:and|through) \d+; downstream runtime pins do not move\./g,
  (_, first) =>
    `# unchanged from releases ${first} through ${p}; downstream runtime pins do not move.`,
);
write(test, t);

// Prose is kept separate from every machine-derived field. Historical replay
// can supply the two original editorial summaries for an exact comparison.
const editorial = process.env.JD_REPLAY_NOTES
  ? json(path.resolve(process.env.JD_REPLAY_NOTES), scratch)
  : null;
const note = release.note
  .replace(/^Release \d+: /, "")
  .replace(/ The contract set is unchanged\.$/, "");
const readmeNote = editorial?.readme ?? `Release ${n} changes. ${note}`;
const runbookNote = editorial?.runbook ?? note;
requireThat(
  [readmeNote, runbookNote].every(
    (s) => typeof s === "string" && !/[\n\r]/.test(s),
  ),
  "invalid notes",
);
const how = integration ? "integration #" + integration : "continuous merge";
const readme = "hosts/csb0/docker/joe-board/README.md";
let doc = read(readme);
doc = once(
  doc,
  /selects [a-f0-9]{7} \(sequence \d+, (?:integration #\d+|continuous merge)\) with the r24/g,
  `selects ${short} (sequence ${n}, ${how}) with the r24`,
);
doc = once(
  doc,
  `records main ${older} (release ${p}; supersedes `,
  `records main ${short} (release ${n}; supersedes ${older} / sequence ${p}, ${live}, `,
);
doc = once(
  doc,
  /^[\d.]+, sequence \d+ from the main-CI release-set artifact \(.+?\) and the published/gm,
  `${a.version}, sequence ${n} from the main-CI release-set artifact (release-coordinate #${coordinate}; ${how}; release ${p} was the previous release set) and the published`,
);
doc = once(
  doc,
  `record at manifest revision ${r}. Release ${p} `,
  `record at manifest revision ${r}. ${readmeNote} Release ${n}'s contract set is unchanged from release ${p}. Release ${p} `,
);
doc = once(
  doc,
  older + " commit and published revision-",
  short + " commit and published revision-",
);
write(readme, doc);

const runbook = "hosts/csb0/docs/RUNBOOK.md";
let book = read(runbook);
book = once(
  book,
  "active v2 source is main " + old,
  "active v2 source is main " + rev,
);
book = once(
  book,
  /^(\(JoeDesk release-coordinate PR #\d+, published by its merge to main, release \d+ \/ .+\)); supersedes$/gm,
  (
    _,
    former,
  ) => `(JoeDesk release-coordinate PR #${coordinate}, published by its merge to main, release ${n} / ${how}: ${runbookNote}; contracts unchanged from release ${p}); supersedes
${older} / ${v} / sequence ${p}, ${live} ${former.replace(", published by its merge to main", "")},`,
);
book = once(book, "tree " + oldTree + ",", "tree " + a.source.tree + ",");
book = once(
  book,
  `\`inspr-calver-3\` / ${v} / sequence ${p}.`,
  `\`inspr-calver-3\` / ${a.version} / sequence ${n}.`,
);
book = once(
  book,
  /JoeDesk main CI run `\d+` attempt \d+/g,
  `JoeDesk main CI run \`${ci.id}\` attempt ${ci.attempt}`,
);
book = once(
  book,
  /`release-set\.json` SHA256 is\n`[a-f0-9]{64}`/g,
  `\`release-set.json\` SHA256 is\n\`${sha(read(artifact, scratch))}\``,
);
book = once(
  book,
  /Its source closure SHA256 is `[a-f0-9]{64}`/g,
  `Its source closure SHA256 is \`${a.closure_sha256}\``,
);
const oldImage = book.match(
  /^Image `csb0-joe-board:source-([a-f0-9]{40})`\nhas digest `(sha256:[a-f0-9]{64})`\./m,
);
requireThat(oldImage && oldImage[1] === old, "unknown rollback image");
book = once(
  book,
  oldImage[0],
  `Image \`${tag}\`\nhas digest \`${a.image.digest}\`.`,
);
book = once(
  book,
  /^rollback target is `csb0-joe-board:source-[a-f0-9]{40}` .+\n`sha256:[a-f0-9]{64}`.+$/gm,
  `rollback target is \`csb0-joe-board:source-${old}\` (sequence ${p}, image digest
\`${oldImage[2]}\`). Release ${p} went live on csb0 at ${when} with \`/joe/healthz\` verified; no adoption record is recorded.`,
);
book = once(
  book,
  `The published release-${p} contracts manifest revision ${r}`,
  `The published release-${n} contracts manifest revision ${r}`,
);
requireThat(
  book.includes(c.contract_set_sha256) &&
    book.includes(c.contracts_json_sha256),
  "published contract digest mismatch",
);
book = once(
  book,
  /Both hashes are unchanged from releases ([\d, ]+) and (\d+)\./g,
  (_, list, first) =>
    `Both hashes are unchanged from releases ${p}, ${list.replace(/,$/, "")}, and ${first}.`,
);
write(runbook, book);
