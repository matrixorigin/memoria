import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { describe, expect, it } from "vitest";
import plugin from "../index.js";

type Tool = {
  name: string;
  execute: (toolCallId: string, params: unknown) => Promise<unknown>;
};

function registerTools(apiUrl: string): Tool[] {
  let toolFactory: ((ctx: Record<string, unknown>) => Tool[]) | undefined;
  plugin.register({
    pluginConfig: {
      backend: "api",
      apiUrl,
      apiKey: "test-key",
    },
    logger: { info() {}, warn() {} },
    on() {},
    registerTool(factory: typeof toolFactory) { toolFactory = factory; },
    registerCli() {},
    registerService() {},
  } as any);
  return toolFactory!({});
}

describe("public branch selector tools", () => {
  it.each([
    ["memory_checkout", "POST", " release ", "/v1/branches/%20release%20/checkout"],
    ["memory_branch_delete", "DELETE", " release ", "/v1/branches/%20release%20"],
    ["memory_checkout", "POST", "\trelease\n", "/v1/branches/%09release%0A/checkout"],
    ["memory_branch_delete", "DELETE", "\trelease\n", "/v1/branches/%09release%0A"],
    ["memory_checkout", "POST", "ordinary", "/v1/branches/ordinary/checkout"],
    ["memory_branch_delete", "DELETE", "ordinary", "/v1/branches/ordinary"],
  ])("preserves the exact %s %s selector %j as %s", async (toolName, method, name, expectedPath) => {
    const requests: Array<{ method: string; url: string }> = [];
    const server = createServer((req, res) => {
      requests.push({ method: req.method!, url: req.url! });
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ result: "ok" }));
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const apiUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;

    try {
      const tool = registerTools(apiUrl).find((candidate) => candidate.name === toolName)!;
      await tool.execute("call-1", { name });
      expect(requests).toEqual([{ method, url: expectedPath }]);
    } finally {
      await new Promise<void>((resolve, reject) =>
        server.close((error) => error ? reject(error) : resolve()),
      );
    }
  });

  it.each([
    [" release ", "%20release%20"],
    ["\t发布\n", "%09%E5%8F%91%E5%B8%83%0A"],
    ["release", "release"],
  ])("preserves %j through creation, diff and merge", async (name, encoded) => {
    const requests: unknown[] = [];
    const server = createServer(async (req, res) => {
      req.setEncoding("utf8");
      let body = "";
      for await (const chunk of req) body += chunk;
      requests.push([req.method, req.url, body ? JSON.parse(body) : null]);
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ result: "ok" }));
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const apiUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;

    try {
      const tools = registerTools(apiUrl);
      const tool = (key: string) => tools.find((candidate) => candidate.name === key)!;
      await tool("memory_branch").execute("create", { name, fromSnapshot: "baseline" });
      await tool("memory_diff").execute("diff", { source: name, limit: 7 });
      await tool("memory_merge").execute("merge", { source: name, strategy: "replace" });
      expect(requests).toEqual([
        ["POST", "/v1/branches", { name, from_snapshot: "baseline" }],
        ["GET", `/v1/branches/${encoded}/diff?limit=7`, null],
        ["POST", `/v1/branches/${encoded}/merge`, { strategy: "replace" }],
      ]);
    } finally {
      await new Promise<void>((resolve, reject) =>
        server.close((error) => error ? reject(error) : resolve()),
      );
    }
  });

  it.each([
    ["memory_branch", "name"],
    ["memory_checkout", "name"],
    ["memory_branch_delete", "name"],
    ["memory_diff", "source"],
    ["memory_merge", "source"],
  ])(
    "rejects an empty %s selector before making a request",
    async (toolName, key) => {
      const tool = registerTools("http://127.0.0.1:1")
        .find((candidate) => candidate.name === toolName)!;
      await expect(tool.execute("call-1", { [key]: " \t\n " })).rejects.toThrow(`${key} required`);
    },
  );
});
