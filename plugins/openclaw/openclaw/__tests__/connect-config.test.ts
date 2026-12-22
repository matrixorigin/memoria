import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, expect, it } from "vitest";

const script = fileURLToPath(new URL("../../scripts/connect_openclaw_memoria.mjs", import.meta.url));
let directory: string;
let config: string;

beforeEach(() => {
  directory = mkdtempSync(join(tmpdir(), "memoria-connect-"));
  config = join(directory, "openclaw.json");
});
afterEach(() => rmSync(directory, { recursive: true, force: true }));

function connect(...extraArgs: string[]) {
  return spawnSync(process.execPath, [
    script, "--config-file", config, "--api-url", "https://example.invalid", "--api-key", "fixture", ...extraArgs,
  ], { encoding: "utf8" });
}

it.each([
  ["root", ["original"]],
  ["plugins", { plugins: null }],
  ["plugins.entries", { plugins: { entries: ["original"] } }],
  ["plugins.slots", { plugins: { slots: "original" } }],
  ["plugins.entries.thememoria", { plugins: { entries: { thememoria: false } } }],
  ["plugins.entries.thememoria.config", { plugins: { entries: { thememoria: { config: 3 } } } }],
  ["plugins.allow", { plugins: { allow: "original" } }],
  ["plugins.allow", { plugins: { allow: ["original", null] } }],
])("preserves an incompatible %s field", (field, value) => {
  const original = JSON.stringify(value, null, 4) + "\n";
  writeFileSync(config, original);
  const result = connect();
  expect(result.status).toBe(1);
  expect(result.stderr).toContain(field);
  expect(readFileSync(config, "utf8")).toBe(original);
});

it("adds the plugin while preserving existing settings", () => {
  writeFileSync(config, JSON.stringify({ plugins: { allow: ["other"], entries: { other: {} } } }));
  expect(connect().status).toBe(0);
  expect(JSON.parse(readFileSync(config, "utf8")).plugins).toMatchObject({
    allow: ["other", "thememoria"], entries: { other: {}, thememoria: { enabled: true } },
  });
});

it.each(["constructor", "__proto__"])("creates the requested own entry for %s", (id) => {
  writeFileSync(config, JSON.stringify({ plugins: { entries: { other: { enabled: false } } } }));
  expect(connect("--plugin-id", id).status).toBe(0);
  const { entries } = JSON.parse(readFileSync(config, "utf8")).plugins;
  expect(Object.hasOwn(entries, id)).toBe(true);
  expect(entries[id].enabled).toBe(true);
  expect(entries.other).toEqual({ enabled: false });
});

const dimensionCases = [
  ["1536", true], ["1536.5", false], ["1536dims", false], ["9007199254740993", false],
] as const;

it.each(dimensionCases)("validates local --embedding-dim %s before changing the config", (dim, valid) => {
  const original = '{"plugins":{}}\n';
  writeFileSync(config, original);
  const result = connect("--mode", "local", "--db-url", "mysql://localhost/memory",
    "--embedding-api-key", "fixture", "--embedding-dim", dim);
  expect(result.status).toBe(valid ? 0 : 1);
  if (valid) {
    expect(JSON.parse(readFileSync(config, "utf8")).plugins.entries.thememoria.config.embeddingDim).toBe(1536);
  } else {
    expect(result.stderr).toMatch(/embedding-dim/i);
    expect(readFileSync(config, "utf8")).toBe(original);
  }
});

it.skipIf(process.platform === "win32").each(dimensionCases)(
  "validates installer MEMORIA_EMBEDDING_DIM %s before changing the config", (dim, valid) => {
    const plugin = dirname(dirname(script));
    const target = join(directory, ".openclaw", "openclaw.json");
    const original = '{"plugins":{}}\n';
    mkdirSync(dirname(target));
    writeFileSync(target, original);
    const dummy = join(directory, "fixture-cli");
    writeFileSync(dummy, "#!/bin/sh\nexit 0\n", { mode: 0o755 });
    const result = spawnSync("bash", [join(plugin, "scripts/install-openclaw-memoria.sh"),
      "--source-dir", plugin, "--openclaw-bin", dummy, "--memoria-bin", dummy,
      "--skip-memoria-install", "--skip-plugin-install"], {
      encoding: "utf8", env: { PATH: process.env.PATH, HOME: directory, OPENCLAW_HOME: directory,
        MEMORIA_EMBEDDING_API_KEY: "fixture", MEMORIA_EMBEDDING_DIM: dim },
    });
    expect(result.status).toBe(valid ? 0 : 1);
    if (valid) {
      expect(JSON.parse(readFileSync(target, "utf8")).plugins.entries.thememoria.config.embeddingDim).toBe(1536);
    } else {
      expect(result.stderr).toMatch(/MEMORIA_EMBEDDING_DIM/);
      expect(readFileSync(target, "utf8")).toBe(original);
    }
  },
);

it.each([
  ["empty", ["--embedding-dim", ""]],
  ["whitespace", ["--embedding-dim", "   "]],
  ["missing value", ["--embedding-dim"]],
  ["next flag", ["--embedding-dim", "--default-user-id", "fixture-user"]],
] as const)("rejects a supplied %s embedding dimension without rewriting the config", (_label, args) => {
  const original = JSON.stringify({
    plugins: { entries: { thememoria: { config: { embeddingDim: 768, embeddingModel: "old" } } } },
  }, null, 4) + "\n";
  writeFileSync(config, original);
  const result = connect("--mode", "local", "--db-url", "mysql://localhost/memory",
    "--embedding-api-key", "fixture", "--embedding-model", "new", ...args);
  expect(result.status).toBe(1);
  expect(result.stderr).toMatch(/embedding-dim/i);
  expect(readFileSync(config, "utf8")).toBe(original);
});

it("preserves the existing dimension when the flag is omitted", () => {
  writeFileSync(config, JSON.stringify({
    plugins: { entries: { thememoria: { config: { embeddingDim: 768, embeddingModel: "old" } } } },
  }));
  const result = connect("--mode", "local", "--db-url", "mysql://localhost/memory",
    "--embedding-api-key", "fixture", "--embedding-model", "new");
  expect(result.status).toBe(0);
  expect(JSON.parse(readFileSync(config, "utf8")).plugins.entries.thememoria.config)
    .toMatchObject({ embeddingDim: 768, embeddingModel: "new" });
});
