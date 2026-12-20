import { afterEach, expect, it } from "vitest";
import plugin from "../index.js";
import { mockFetch } from "./helpers.js";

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
