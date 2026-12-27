import { afterEach, describe, expect, it, vi } from "vitest";
import plugin from "../index.js";

afterEach(() => vi.unstubAllGlobals());

function registerRetrieval(healthStatus: number, healthBody: unknown, retrievalStatus = 200) {
  const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
    const pathname = new URL(input).pathname;
    if (pathname === "/health/instance" && init?.method === "GET") {
      return new Response(JSON.stringify(healthBody), { status: healthStatus });
    }
    if (pathname === "/v1/memories/retrieve" && init?.method === "POST") {
      return new Response(JSON.stringify(
        retrievalStatus === 200
          ? [{ memory_id: "release-note", memory_type: "semantic", content: "Release notes" }]
          : { detail: "temporarily unavailable" },
      ), { status: retrievalStatus });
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
      retrieveTopK: 7,
    },
    logger: { info() {}, warn() {} },
    on() {},
    registerTool(factory: typeof toolFactory) { toolFactory = factory; },
    registerCli() {},
    registerService() {},
  } as any);
  return { tools: toolFactory!({}), fetchMock };
}

describe.each(["memory_retrieve", "memory_recall"])("%s health independence", (name) => {
  it.each([
    {
      healthStatus: 200, healthBody: { status: "healthy" },
      params: {}, expectedK: 7,
    },
    {
      healthStatus: 503, healthBody: { detail: "temporarily unavailable" },
      params: { maxResults: 4 }, expectedK: 4,
    },
    {
      healthStatus: 200, healthBody: {},
      params: { topK: 3, maxResults: 4 }, expectedK: 3,
    },
  ])("keeps retrieval results with health status $healthStatus and topK $expectedK",
    async ({ healthStatus, healthBody, params, expectedK }) => {
      const { tools, fetchMock } = registerRetrieval(healthStatus, healthBody);
      const tool = tools.find((entry) => entry.name === name)!;
      const result = await tool.execute("retrieve", { query: "release notes", ...params });

      expect(result.details).toMatchObject({
        backend: "api",
        count: 1,
        warnings: [],
        memories: [{ memory_id: "release-note", content: "Release notes" }],
      });
      const requests = fetchMock.mock.calls;
      expect(requests).toHaveLength(2);
      expect(requests.map(([url]) => new URL(url).pathname).sort())
        .toEqual(["/health/instance", "/v1/memories/retrieve"]);
      const retrieve = requests.find(([url]) => new URL(url).pathname === "/v1/memories/retrieve")!;
      expect(JSON.parse(retrieve[1]!.body as string))
        .toMatchObject({ query: "release notes", top_k: expectedK });
    },
  );

  it("does not turn a failed retrieval into a successful empty result", async () => {
    const { tools, fetchMock } = registerRetrieval(200, { status: "healthy" }, 503);
    const tool = tools.find((entry) => entry.name === name)!;
    await expect(tool.execute("retrieve", { query: "release notes" })).rejects.toThrow(/503/);
    expect(fetchMock.mock.calls.map(([url]) => new URL(url).pathname).sort())
      .toEqual(["/health/instance", "/v1/memories/retrieve"]);
  });
});
