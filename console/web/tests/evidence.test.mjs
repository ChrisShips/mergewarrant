import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

// Use the project's existing compiler so the tests also run on Vite's
// supported Node 20 versions, which cannot import TypeScript directly.
const source = await readFile(
  new URL("../src/evidence.ts", import.meta.url),
  "utf8",
);
const { outputText } = ts.transpileModule(source, {
  compilerOptions: {
    target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.ESNext,
  },
});
const { parseDiff, numeric, label, record, percent, artifactTarget } =
  await import(
    `data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`
  );

test("redacted or missing counters never become zero or NaN", () => {
  assert.equal(numeric("[REDACTED]"), null);
  assert.equal(numeric(undefined), null);
  assert.equal(numeric(NaN), null);
  assert.equal(numeric(0), 0);
  assert.equal(percent("[REDACTED]"), "已脱敏");
  assert.equal(label(null), "未记录");
  assert.deepEqual(record("[REDACTED]"), {});
});

test("plain unified diff separates files and preserves real old/new line numbers", () => {
  const diff =
    "--- a/src/a.py\n+++ b/src/a.py\n@@ -8,2 +8,3 @@\n-old\n+new\n+extra\n context\n--- a/tests/test_a.py\n+++ b/tests/test_a.py\n@@ -20 +20 @@\n-old test\n+new test\n";
  const files = parseDiff(diff);
  assert.deepEqual(
    files.map((file) => [file.name, file.added, file.removed]),
    [
      ["src/a.py", 2, 1],
      ["tests/test_a.py", 1, 1],
    ],
  );
  assert.deepEqual(
    files[0].lines
      .filter((line) => line.kind === "context")
      .map((line) => [line.old, line.next]),
    [[9, 10]],
  );
  assert.deepEqual(
    files[1].lines
      .filter((line) => line.kind === "add")
      .map((line) => line.next),
    [20],
  );
});

test("source lines beginning with --- and +++ are content while inside a hunk", () => {
  const files = parseDiff(
    "--- a/a.txt\n+++ b/a.txt\n@@ -1,2 +1,2 @@\n--- source\n+++ source\n unchanged\n",
  );
  assert.equal(files.length, 1);
  assert.equal(files[0].added, 1);
  assert.equal(files[0].removed, 1);
  assert.equal(
    files[0].lines.find((line) => line.kind === "remove").text,
    "--- source",
  );
});

test("Git headers and no-newline markers do not count as changed source", () => {
  const diff =
    "diff --git a/a.txt b/a.txt\nindex 123..456 100644\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-before\n\\ No newline at end of file\n+after\n\\ No newline at end of file\n";
  const files = parseDiff(diff);
  assert.equal(files.length, 1);
  assert.deepEqual([files[0].added, files[0].removed], [1, 1]);
  assert.equal(files[0].lines.map((line) => line.text).join("\n") + "\n", diff);
});

test("new files, deleted files and zero-count hunks keep the correct filename", () => {
  const files = parseDiff(
    "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+print(1)\n--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-print(0)\n",
  );
  assert.deepEqual(
    files.map((file) => [file.name, file.added, file.removed]),
    [
      ["new.py", 1, 0],
      ["old.py", 0, 1],
    ],
  );
});

test("empty and metadata-only diffs do not invent code changes", () => {
  assert.deepEqual(parseDiff("\n"), []);
  const files = parseDiff(
    "diff --git a/a.bin b/a.bin\nBinary files a/a.bin and b/a.bin differ\n",
  );
  assert.equal(files[0].added + files[0].removed, 0);
});

test("artifact links use only corresponding existing stage snapshots", () => {
  assert.deepEqual(artifactTarget("manifest.json"), {
    stage: "assemble",
    section: "manifest",
    artifact: "manifest.json",
  });
  assert.deepEqual(artifactTarget("diff.patch"), {
    stage: "implement",
    section: "diff",
    artifact: "diff.patch",
  });
  assert.equal(artifactTarget("review-assistant.json").section, "advisory");
});
