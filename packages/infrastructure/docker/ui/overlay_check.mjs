// Refuse a UI checkout that the shipped images can't rebuild offline.
//
// Usage: node overlay_check.mjs <new tree> <deps image manifests> <shipped stamp>
//
// See docs/deployment/build-from-source.md (Rebuilding on the shipped image).

import { execFileSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { isDeepStrictEqual } from "node:util";

const FULL_BUILD = "docs/deployment/build-from-source.md";
const STAMP = "packages/infrastructure/scripts/rebuild-stamp.sh";
const MANIFESTS = ["package.json", "package-lock.json"];
const WORKSPACES = "packages/ui";
const LOCKED_FIELDS = [
  "name",
  "dependencies",
  "devDependencies",
  "optionalDependencies",
  "peerDependencies",
  "bin",
];

function stamp(tree, ...args) {
  return execFileSync("sh", [join(tree, STAMP), ...args], {
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
  }).trim();
}

function stampProblems(tree, shipped) {
  if (!shipped) {
    return ["the shipped image has no fangorn.rebuild-stamp label"];
  }
  let actual;
  try {
    actual = stamp(tree, "ui", tree);
  } catch (error) {
    return [`its rebuild stamp can't be computed: ${String(error.stderr).trim()}`];
  }
  if (actual === shipped) {
    return [];
  }
  const inputs = stamp(tree, "--inputs", "ui").split("\n").join(", ");
  return [`one of these differs from the shipped image's: ${inputs}`];
}

function depsProblems(tree, deps) {
  return MANIFESTS.filter(
    (name) =>
      !existsSync(join(tree, name)) ||
      !readFileSync(join(tree, name)).equals(readFileSync(join(deps, name))),
  ).map((name) => `${name} differs from the one the deps image's node_modules came from`);
}

// npm leaves an empty dependency map out of the lockfile.
function declared(value) {
  return value && typeof value === "object" && Object.keys(value).length === 0 ? undefined : value;
}

function workspaceProblems(tree) {
  const lockfile = join(tree, "package-lock.json");
  if (!existsSync(lockfile)) {
    return [];
  }
  const locked = JSON.parse(readFileSync(lockfile, "utf8")).packages;
  const lockedPaths = Object.keys(locked).filter(
    (path) => path.startsWith(`${WORKSPACES}/`) && !path.slice(WORKSPACES.length + 1).includes("/"),
  );
  const dir = join(tree, WORKSPACES);
  const present = readdirSync(dir)
    .filter((name) => existsSync(join(dir, name, "package.json")))
    .map((name) => `${WORKSPACES}/${name}`);
  const problems = [];
  for (const path of lockedPaths) {
    if (!present.includes(path)) {
      problems.push(`${path}/package.json is gone from the new source`);
      continue;
    }
    const manifest = JSON.parse(readFileSync(join(tree, path, "package.json"), "utf8"));
    const changed = LOCKED_FIELDS.filter(
      (field) => !isDeepStrictEqual(declared(manifest[field]), declared(locked[path][field])),
    );
    if (changed.length > 0) {
      problems.push(`${path}/package.json changes ${changed.join(", ")} from package-lock.json`);
    }
  }
  for (const path of present.filter((p) => !lockedPaths.includes(p))) {
    problems.push(`${path} is a package the deps image lacks`);
  }
  return problems;
}

const [tree, deps, shipped] = process.argv.slice(2);
if (process.argv.length !== 5) {
  console.error("Usage: node overlay_check.mjs <new tree> <deps image manifests> <shipped stamp>");
  process.exit(2);
}
const problems = [
  ...stampProblems(tree, shipped),
  ...depsProblems(tree, deps),
  ...workspaceProblems(tree),
];
if (problems.length > 0) {
  console.error(
    [
      "Can't rebuild on top of the shipped image:",
      ...problems.map((problem) => `  - ${problem}`),
      "These changes need the full image build, against your package mirrors. " +
        `See ${FULL_BUILD}.`,
    ].join("\n"),
  );
  process.exit(1);
}
