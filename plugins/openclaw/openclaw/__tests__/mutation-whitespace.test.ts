import { once } from "node:events";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { describe, expect, it } from "vitest";
import { MemoriaClient } from "../client.js";
import plugin from "../index.js";
import { buildApiConfig } from "./helpers.js";

describe("explicit memory tool requests", () => {
  const text = "    return '记忆'\r\n\t";
  it.each([
    {
      name: "memory_store", method: "POST", url: "/v1/memories",
      args: (content: string) => ({ content }),
      body: { content: text, memory_type: "semantic" },
    },
    {
      name: "memory_correct", method: "PUT", url: "/v1/memories/old-id/correct",
      args: (newContent: string) => ({ memoryId: "old-id", newContent }),
      body: { new_content: text },
    },
    {
      name: "memory_correct", method: "POST", url: "/v1/memories/correct",
      args: (newContent: string) => ({ query: " old ", newContent }),
      body: { query: "old", new_content: text },
    },
    {
      name: "memory_observe", method: "POST", url: "/v1/observe",
      args: (content: string) => ({ messages: [{ role: " user ", content }] }),
      body: { messages: [{ role: "user", content: text }] },
    },
  ])("$name preserves nonblank text in $method $url", async ({ name, method, url, args, body }) => {
    const requests: unknown[] = [];
    const server = createServer(async (req, res) => {
      req.setEncoding("utf8");
      let raw = "";
      for await (const chunk of req) raw += chunk;
      requests.push({ method: req.method, url: req.url, body: JSON.parse(raw) });
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify(req.url === "/v1/observe"
        ? { memories: [] }
        : { memory_id: "result-id", content: "server response" }));
    });
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    try {
      type Tool = { name: string; execute(id: string, params: unknown): Promise<unknown> };
      let factory!: (ctx: object) => Tool[];
      plugin.register({
        pluginConfig: buildApiConfig({
          apiUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}`,
        }),
        logger: { info() {}, warn() {} },
        on() {}, registerCli() {}, registerService() {},
        registerTool(create: typeof factory) { factory = create; },
      } as any);
      const tool = factory({}).find((entry) => entry.name === name)!;
      await expect(tool.execute("blank", args(" \t\r\n"))).rejects.toThrow(/content required/i);
      await tool.execute("write", args(text));
      expect(requests).toEqual([{ method, url, body }]);
    } finally {
      await new Promise<void>((resolve, reject) => {
        server.close((error) => error ? reject(error) : resolve());
      });
    }
  });
});

describe.each(["store", "correctById", "correctByQuery"] as const)(
  "%s preserves response content",
  (operation) => {
    it.each([
      { label: "Python indentation", content: "    return value\n" },
      { label: "tabs and Unicode", content: "\n\t记忆 😀\r\n  " },
      { label: "trailing whitespace", content: "end  \t" },
      { label: "leading newline", content: "\r\nfirst\nsecond" },
      { label: "plain control", content: "ordinary text" },
    ])("keeps $label in the result and cache", async ({ content }) => {
      const requests: Array<{ method: string; url: string; body: unknown }> = [];
      // A real loopback HTTP fixture, not a live Memoria database. The response
      // deliberately differs from the request to prove we preserve server data.
      const record = {
        memory_id: "result-id",
        content,
        memory_type: "profile",
        trust_tier: "T3",
        session_id: "server-session",
        is_active: true,
        initial_confidence: 0.65,
        observed_at: "2026-12-01T12:00:00Z",
        created_at: "2026-12-02T12:00:00Z",
        retrieval_score: null,
      };
      const server = createServer(async (request, response) => {
        let body = "";
        for await (const chunk of request) body += chunk;
        requests.push({
          method: request.method!, url: request.url!, body: body ? JSON.parse(body) : null,
        });
        response.writeHead(200, { "Content-Type": "application/json" });
        response.end(JSON.stringify(record));
      });
      server.listen(0, "127.0.0.1");
      await once(server, "listening");
      const config = buildApiConfig({
        apiUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}`,
      });
      const client = new MemoriaClient(config);
      const freshClient = new MemoriaClient(config);
      try {
        const requestContent = "request content";
        const result = operation === "store"
          ? await client.storeMemory({ userId: "u", content: requestContent, memoryType: "semantic" })
          : operation === "correctById"
            ? await client.correctById({ userId: "u", memoryId: "old-id", newContent: requestContent })
            : await client.correctByQuery({ userId: "u", query: "old", newContent: requestContent });
        expect(requests).toEqual([operation === "store"
          ? { method: "POST", url: "/v1/memories", body: { content: requestContent, memory_type: "semantic" } }
          : {
            method: operation === "correctById" ? "PUT" : "POST",
            url: operation === "correctById" ? "/v1/memories/old-id/correct" : "/v1/memories/correct",
            body: operation === "correctById"
              ? { new_content: requestContent }
              : { query: "old", new_content: requestContent },
          }]);
        const cached = await client.getMemory({ userId: "u", memoryId: "result-id" });
        expect(requests).toHaveLength(1); // The actual client cache was exercised.
        const fetched = await freshClient.getMemory({ userId: "u", memoryId: "result-id" });
        expect(requests[1]).toEqual({ method: "GET", url: "/v1/memories/result-id", body: null });
        expect(result).toEqual(fetched);
        expect(cached).toEqual(fetched);
        expect(fetched).toMatchObject(record);
      } finally {
        client.close();
        freshClient.close();
        await new Promise<void>((resolve, reject) => {
          server.close((error) => error ? reject(error) : resolve());
        });
      }
    });
  },
);
