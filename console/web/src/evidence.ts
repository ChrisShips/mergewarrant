// Stage artifacts have historical schemas and can contain redacted values.
// Keep display coercion explicit: absent/redacted numbers are never zeroes.
export type Evidence = Record<string, unknown>;
export function record(value: unknown): Evidence {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Evidence)
    : {};
}
export function rows(value: unknown): Evidence[] {
  return Array.isArray(value) ? value.map(record) : [];
}
export function strings(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}
export function numeric(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}
export function label(value: unknown, fallback = "未记录"): string {
  if (value === "[REDACTED]") return "已脱敏";
  return typeof value === "string" && value
    ? value
    : (numeric(value)?.toLocaleString("en-US") ?? fallback);
}
export function percent(value: unknown): string {
  const number = numeric(value);
  return number === null ? label(value) : `${Math.round(number * 100)}%`;
}
export function boundedPercent(value: unknown): number {
  return Math.max(0, Math.min(100, (numeric(value) ?? 0) * 100));
}

export interface EvidenceTarget {
  stage: string;
  section?: string;
  artifact?: string;
}
export function artifactTarget(name: string): EvidenceTarget {
  if (name === "diff.patch")
    return { stage: "implement", section: "diff", artifact: name };
  const sections: Record<string, string> = {
    "manifest.json": "manifest",
    "llm-calls.json": "calls",
    "policy-decision.json": "policy",
    "repair-briefs.json": "repairs",
  };
  if (sections[name])
    return { stage: "assemble", section: sections[name], artifact: name };
  if (name === "review-assistant.json")
    return { stage: "review", section: "advisory", artifact: name };
  const stage = name.replace(/\.json$/, "");
  return { stage, artifact: name };
}

export interface DiffLine {
  text: string;
  kind: "add" | "remove" | "hunk" | "context" | "meta";
  old: number | null;
  next: number | null;
}
export interface DiffFile {
  name: string;
  lines: DiffLine[];
  added: number;
  removed: number;
}

// Count hunk bodies, not just +/- prefixes: source code may itself start
// with --- / +++. Parsing here is display-only; the patch is never modified.
export function parseDiff(diff: string): DiffFile[] {
  const files: DiffFile[] = [];
  let file: DiffFile | null = null;
  let old = 0,
    next = 0,
    oldLeft = 0,
    newLeft = 0;
  const source = diff.split("\n");
  if (source[source.length - 1] === "") source.pop();
  for (let index = 0; index < source.length; index++) {
    const text = source[index];
    if (text.startsWith("diff --git ")) {
      file = {
        name: text.replace(/^diff --git .* b\//, ""),
        lines: [],
        added: 0,
        removed: 0,
      };
      files.push(file);
      oldLeft = 0;
      newLeft = 0;
    }
    if (
      oldLeft === 0 &&
      newLeft === 0 &&
      text.startsWith("--- ") &&
      source[index + 1]?.startsWith("+++ ")
    ) {
      const newPath = source[index + 1].slice(4).split("\t")[0];
      const name = (newPath === "/dev/null" ? text.slice(4) : newPath).replace(
        /^[ab]\//,
        "",
      );
      if (!file || file.lines.some((line) => line.kind === "hunk")) {
        file = { name, lines: [], added: 0, removed: 0 };
        files.push(file);
      } else file.name = name;
      file.lines.push({ text, kind: "meta", old: null, next: null });
      file.lines.push({
        text: source[++index],
        kind: "meta",
        old: null,
        next: null,
      });
      continue;
    }
    if (!file) {
      file = { name: "补丁", lines: [], added: 0, removed: 0 };
      files.push(file);
    }
    const hunk = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(text);
    if (hunk) {
      old = Number(hunk[1]);
      next = Number(hunk[3]);
      oldLeft = Number(hunk[2] ?? 1);
      newLeft = Number(hunk[4] ?? 1);
      file.lines.push({ text, kind: "hunk", old: null, next: null });
    } else if (text.startsWith("+") && newLeft > 0) {
      file.lines.push({ text, kind: "add", old: null, next: next++ });
      file.added++;
      newLeft--;
    } else if (text.startsWith("-") && oldLeft > 0) {
      file.lines.push({ text, kind: "remove", old: old++, next: null });
      file.removed++;
      oldLeft--;
    } else if (text.startsWith(" ") && oldLeft > 0 && newLeft > 0) {
      file.lines.push({ text, kind: "context", old: old++, next: next++ });
      oldLeft--;
      newLeft--;
    } else file.lines.push({ text, kind: "meta", old: null, next: null });
  }
  return diff.trim() ? files : [];
}
