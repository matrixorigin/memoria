import { afterEach, describe, expect, it, vi } from "vitest";
import plugin from "../index.js";

afterEach(() => vi.unstubAllGlobals());

function statsTool(nextCursor: string | null) {
  const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
    const pathname = new URL(input).pathname;
    if (init?.method !== "GET") {
      throw new Error(`Unexpected method: ${init?.method}`);
    }
    if (pathname === "/v1/memories") {
      return new Response(JSON.stringify({
        items: [
          { memory_id: "first", memory_type: "semantic", content: "first" },
          { memory_id: "second", memory_type: "episodic", content: "second" },
        ],
        next_cursor: nextCursor,
      }));
    }
    if (pathname === "/v1/snapshots") {
      return new Response(JSON.stringify({ snapshots: [], total: 0, limit: 20, offset: 0 }));
    }
    if (pathname === "/v1/branches") {
      return new Response(JSON.stringify({
        branches: [{ name: "main", active: true }],
        result: "Branches:\nmain ← active",
      }));
    }
    throw new Error(`Unexpected request: ${pathname}`);
  });
  vi.stubGlobal("fetch", fetchMock);

  let toolFactory: ((ctx: Record<string, unknown>) => Array<Record<string, any>>) | undefined;
  plugin.register({
    pluginConfig: {
      backend: "api",
      apiUrl: "https://memoria.example.com",
      apiKey: "test-key",
      maxListPages: 1,
    },
    logger: { info() {}, warn() {} },
    on() {},
    registerTool(factory: typeof toolFactory) { toolFactory = factory; },
    registerCli() {},
    registerService() {},
  } as any);
  return {
    stats: toolFactory!({}).find((tool) => tool.name === "memory_stats")!,
    fetchMock,
  };
}

describe("memory_stats count completeness", () => {
  it.each([
    { nextCursor: "a".repeat(32), incomplete: true },
    { nextCursor: null, incomplete: false },
  ])("distinguishes active-count completeness: $incomplete", async ({ nextCursor, incomplete }) => {
    const { stats, fetchMock } = statsTool(nextCursor);
    const result = await stats.execute("stats", {});
    const data = result.details;
    expect(data).toMatchObject({
      backend: "api",
      activeMemoryCount: 2,
      byType: { semantic: 1, episodic: 1 },
      snapshotCount: 0,
      branchCount: 1,
      inactiveMemoryCount: null,
      entityCount: null,
      partial: true,
    });

    // In both cases some metric families are unavailable. Only a bounded
    // incomplete memory scan should warn that observed active counts may be low.
    const limitations = data.limitations as string[];
    expect(limitations.some((item) => /active.memory.*counts.*may be lower/i.test(item)))
      .toBe(incomplete);
    expect(limitations.join(" ")).toMatch(/REST API/);
    expect(limitations.join(" ")).not.toMatch(/Rust MCP text output/);
    expect(limitations.join(" ")).toMatch(/inactive.memory.*entity.*unavailable/i);

    const requested = fetchMock.mock.calls.map(([url]) => new URL(url).pathname);
    expect(requested.filter((path) => path === "/v1/memories")).toHaveLength(1);
  });
});
