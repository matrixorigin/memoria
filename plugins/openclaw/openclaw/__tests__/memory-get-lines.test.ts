import { afterEach, describe, expect, it, vi } from "vitest";
import plugin from "../index.js";

afterEach(() => vi.unstubAllGlobals());

function registerTools(content: string) {
  const memory = { memory_id: "memory-lines", memory_type: "semantic", content };
  const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
    const pathname = new URL(input).pathname;
    if (pathname === "/v1/memories/search" && init?.method === "POST") {
      return new Response(JSON.stringify([memory]));
    }
    if (pathname === "/v1/memories/memory-lines" && init?.method === "GET") {
      return new Response(JSON.stringify(memory));
    }
    throw new Error(`Unexpected request: ${init?.method} ${pathname}`);
  });
  vi.stubGlobal("fetch", fetchMock);

  let toolFactory: ((ctx: Record<string, unknown>) => Array<Record<string, any>>) | undefined;
  plugin.register({
    pluginConfig: {
      backend: "api",
      apiUrl: "https://memoria.example.com",
      apiKey: "test-key",
    },
    logger: { info() {}, warn() {} },
    on() {},
    registerTool(factory: typeof toolFactory) { toolFactory = factory; },
    registerCli() {},
    registerService() {},
  } as any);

  const tools = toolFactory!({});
  return {
    search: tools.find((tool) => tool.name === "memory_search")!,
    get: tools.find((tool) => tool.name === "memory_get")!,
    fetchMock,
  };
}

describe("memory_search and memory_get line ranges", () => {
  it("round-trips the advertised range with mixed line endings, blank lines and a trailing newline", async () => {
    const { search, get, fetchMock } = registerTools("alpha\r\n\r\nbravo\n中文😀\r\n");
    const result = await search.execute("search", { query: "lines", topK: 1 });
    expect(result.details.results).toHaveLength(1);
    const hit = result.details.results[0];
    expect(hit).toMatchObject({ path: "memoria://memory-lines", startLine: 1, endLine: 5 });

    for (const [from, lines, expected] of [
      [hit.startLine, hit.endLine - hit.startLine + 1, "alpha\n\nbravo\n中文😀\n"],
      [undefined, 1, "alpha"],
      [3, undefined, "bravo\n中文😀\n"],
      [2, 2, "\nbravo"],
      [4, 2, "中文😀\n"],
      [5, 1, ""],
      [6, 1, ""],
    ] as const) {
      const read = await get.execute("read", { path: hit.path, from, lines });
      expect(read.details).toMatchObject({ path: hit.path, text: expected });
      expect(JSON.parse(read.content[0].text)).toMatchObject({
        text: expected,
        memory: { content: expected },
      });
      expect(read.details.disabled).not.toBe(true);
    }
    // Search caches the full record; line reads should use the same content.
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("uses a one-line range and returns the entire single-line memory by default", async () => {
    const { search, get, fetchMock } = registerTools("one line 中文😀");
    const result = await search.execute("search", { query: "line" });
    const hit = result.details.results[0];
    expect(hit).toMatchObject({ path: "memoria://memory-lines", startLine: 1, endLine: 1 });
    const read = await get.execute("read", { path: hit.path });
    expect(read.details).toMatchObject({ path: hit.path, text: "one line 中文😀" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("limits the serialized memory on a cache miss without truncating later reads", async () => {
    const content = "first\r\nsecond\r\nthird";
    const { get, fetchMock } = registerTools(content);
    const path = "memoria://memory-lines";
    const read = await get.execute("read", { path, from: 2, lines: 1 });
    expect(read.details).toMatchObject({ path, text: "second" });
    expect(JSON.parse(read.content[0].text)).toMatchObject({
      path,
      text: "second",
      memory: { memory_id: "memory-lines", memory_type: "semantic", content: "second" },
    });

    const full = await get.execute("full", { path });
    expect(JSON.parse(full.content[0].text)).toMatchObject({
      text: "first\nsecond\nthird",
      memory: { content },
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1]?.method).toBe("GET");
  });
});
