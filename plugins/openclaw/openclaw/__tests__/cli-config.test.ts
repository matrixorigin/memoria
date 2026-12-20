import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import plugin from "../index.js";
import { mockFetch } from "./helpers.js";

const originalFetch = globalThis.fetch;
const cloud = { apiUrl: "https://example.invalid", apiKey: "fixture" };

function cliAction(name: string, config: Record<string, unknown> = {}) {
  type Action = (...args: unknown[]) => Promise<void>;
  const actions = new Map<string, Action>();
  function command(path: string) {
    return {
      command(child: string) { return command(`${path} ${child}`.trim()); },
      description() { return this; },
      argument() { return this; },
      option() { return this; },
      action(fn: Action) { actions.set(path, fn); return this; },
    };
  }
  plugin.register({
    pluginConfig: { backend: "api", ...cloud, ...config },
    logger: { info() {}, warn() {} }, on() {}, registerTool() {}, registerService() {},
    registerCli(register: (ctx: { program: ReturnType<typeof command> }) => void) {
      register({ program: command("") });
    },
  } as unknown as Parameters<typeof plugin.register>[0]);
  return actions.get(name)!;
}

beforeEach(() => { vi.spyOn(console, "log").mockImplementation(() => {}); });
afterEach(() => {
  globalThis.fetch = originalFetch;
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

describe.each(["memoria search", "ltm search"])("%s", (name) => {
  const options = name === "memoria search" ? { topK: "3" } : { limit: "3" };
  it("forwards the configured memory types to retrieval", async () => {
    const fetch = mockFetch();
    fetch.respondWith(200, []);
    const types = ["semantic", "profile"];
    await cliAction(name, { retrieveMemoryTypes: types })("plans", options);
    expect(fetch.calls).toHaveLength(1);
    expect(fetch.calls[0].body).toEqual({ query: "plans", top_k: 3, memory_types: types });
  });

  it("omits the filter by default", async () => {
    const fetch = mockFetch();
    fetch.respondWith(200, []);
    await cliAction(name)("plans", options);
    expect(fetch.calls[0].body).toEqual({ query: "plans", top_k: 3 });
  });
});

describe("memoria setup", () => {
  let dir: string;
  let file: string;
  beforeEach(() => {
    dir = mkdtempSync(join(tmpdir(), "memoria-setup-"));
    file = join(dir, "openclaw.json");
    vi.stubEnv("OPENCLAW_CONFIG_PATH", file);
  });
  afterEach(() => rmSync(dir, { recursive: true, force: true }));

  it.each([
    ["root", ["original"]],
    ["plugins", { plugins: [] }],
    ["plugins.entries", { plugins: { entries: [] } }],
    ["plugins.entries.thememoria", { plugins: { entries: { thememoria: [] } } }],
    ["plugins.entries.thememoria.config", { plugins: { entries: { thememoria: { config: [] } } } }],
    ["plugins.slots", { plugins: { slots: [] } }],
    ["plugins.slots", { plugins: { slots: null } }],
  ] as const)("preserves incompatible %s without reporting success", async (field, value) => {
    const original = JSON.stringify(value, null, 4) + "\n";
    writeFileSync(file, original);
    await expect(cliAction("memoria setup")(cloud)).rejects.toThrow(field);
    expect(readFileSync(file, "utf8")).toBe(original);
    expect(console.log).not.toHaveBeenCalled();
  });

  it("adds missing sections and keeps other settings", async () => {
    writeFileSync(file, JSON.stringify({ plugins: { slots: { other: "kept" } } }));
    await cliAction("memoria setup")(cloud);
    expect(JSON.parse(readFileSync(file, "utf8")).plugins).toEqual({
      slots: { other: "kept", memory: "thememoria" },
      entries: { thememoria: { enabled: true, config: { backend: "api", ...cloud } } },
    });
  });
});
