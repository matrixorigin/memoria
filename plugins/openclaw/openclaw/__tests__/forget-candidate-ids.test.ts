import { afterEach, expect, it } from "vitest";
import { MemoriaClient } from "../client.js";
import plugin from "../index.js";
import { buildApiConfig, mockFetch } from "./helpers.js";

type Tool = {
  name: string;
  execute: (id: string, args: unknown) => Promise<{ content: { text: string }[] }>;
};

const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; });

function getTool(name: string) {
  let toolFactory!: (context: object) => Tool[];
  plugin.register({
    pluginConfig: { backend: "api", apiUrl: "https://memoria.example.com", apiKey: "test-key" },
    logger: { info() {}, warn() {} }, on() {}, registerCli() {}, registerService() {},
    registerTool(factory: typeof toolFactory) { toolFactory = factory; },
  } as any);
  return toolFactory({}).find((tool) => tool.name === name)!;
}

it.each([
  { name: "memory_purge", fallback: { topic: "reminder" } },
  { name: "memory_forget", fallback: { query: "reminder" } },
  { name: "memory_correct", fallback: { query: "reminder", newContent: "updated" } },
])("$name rejects an invalid explicit ID before using the fallback", async ({ name, fallback }) => {
  const fetch = mockFetch();
  const tool = getTool(name);
  for (const memoryId of ["", "  ", null, 123]) {
    await expect(tool.execute("call", { ...fallback, memoryId })).rejects.toThrow("memoryId");
  }
  expect(fetch.calls).toHaveLength(0);
});

it("memory_purge still accepts a topic alone and a valid batch of IDs", async () => {
  const fetch = mockFetch();
  fetch.respondWith(200, { purged: 1 });
  const purge = getTool("memory_purge");
  await purge.execute("topic", { topic: "reminder" });
  await purge.execute("batch", { memoryId: " m1, m2 " });
  expect(fetch.calls.map(({ method, url }) => [method, new URL(url).pathname])).toEqual([
    ["POST", "/v1/memories/purge"],
    ["POST", "/v1/memories/purge"],
  ]);
  expect(fetch.calls.map(({ body }) => body)).toEqual([
    { topic: "reminder" },
    { memory_ids: ["m1", "m2"] },
  ]);
});

it("memory_forget shows each selectable ID without deleting an ambiguous match", async () => {
  const fetch = mockFetch();
  fetch.respondWith(200, { results: [
    { memory_id: "work-42", content: "same reminder" },
    { memory_id: "home-17", content: "same reminder" },
  ] });
  const forget = getTool("memory_forget");
  const result = await forget.execute("call-1", { query: "reminder" });
  const lines = result.content[0].text.split("\n");
  expect(lines[0]).toContain("Re-run with memoryId");
  expect(lines[1]).toContain('memoryId="work-42"');
  expect(lines[2]).toContain('memoryId="home-17"');
  expect(fetch.calls.map(({ method, url }) => [method, new URL(url).pathname]))
    .toEqual([["POST", "/v1/memories/search"]]);
});

const hit = { memory_id: "work-42", content: "reminder" };

function mockSearch(response: unknown) {
  const fetch = mockFetch();
  fetch.respondWithHandler((url) => ({
    status: 200,
    body: new URL(url).pathname === "/v1/memories/search" ? response : { purged: 1 },
  }));
  return fetch;
}

it.each([
  { response: { results: [hit], ok: false } },
  { response: { items: [hit], success: true, ok: false } },
  { response: [hit, null] },
  { response: { results: ["invalid", hit] } },
  { response: { items: [hit, []] } },
  { response: [{ ...hit, memory_id: " " }] },
  { response: [{ ...hit, memory_id: 42 }] },
  { response: [{ ...hit, content: null }] },
])("memory_forget stops before purge on failed or malformed lookups %j", async ({ response }) => {
  const fetch = mockSearch(response);
  await expect(getTool("memory_forget").execute("forget", { query: "reminder" }))
    .rejects.toThrow(/invalid memoria api memory list response/i);
  expect(fetch.calls.map(({ url }) => new URL(url).pathname)).toEqual(["/v1/memories/search"]);
});

it.each(["m1,m2", " m1 "])("displays %j but never rewrites it for automatic deletion", async (id) => {
  const fetch = mockSearch([{ ...hit, memory_id: id }]);
  const result = await getTool("memory_search").execute("search", { query: "reminder" });
  expect(JSON.parse(result.content[0].text).memories[0].memory_id).toBe(id);
  fetch.reset();
  await expect(getTool("memory_forget").execute("forget", { query: "reminder" }))
    .rejects.toThrow(/single memory ID/i);
  expect(fetch.calls.map(({ url }) => new URL(url).pathname)).toEqual(["/v1/memories/search"]);
});

it("memory_forget purges a single valid match", async () => {
  const fetch = mockSearch([hit]);
  await getTool("memory_forget").execute("forget", { query: "reminder" });
  expect(fetch.calls.map(({ url, body }) => [new URL(url).pathname, body])).toEqual([
    ["/v1/memories/search", { query: "reminder", top_k: 5 }],
    ["/v1/memories/purge", { memory_ids: [hit.memory_id] }],
  ]);
});

it.each(["search", "retrieve"] as const)("%s never caches a partial candidate list", async (method) => {
  const fetch = mockFetch();
  const client = new MemoriaClient(buildApiConfig());
  try {
    fetch.respondWith(200, { results: [hit, null] });
    await expect(client[method]({ userId: "u", query: "reminder", topK: 5 }))
      .rejects.toThrow(/invalid memoria api memory list response/i);
    fetch.respondWith(200, null);
    expect(await client.getMemory({ userId: "u", memoryId: hit.memory_id })).toBeNull();
    expect(fetch.calls.at(-1)?.method).toBe("GET");
  } finally {
    client.close();
  }
});
