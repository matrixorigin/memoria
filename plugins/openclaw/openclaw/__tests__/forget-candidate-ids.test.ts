import { afterEach, expect, it } from "vitest";
import plugin from "../index.js";
import { mockFetch } from "./helpers.js";

type Tool = {
  name: string;
  execute: (id: string, args: unknown) => Promise<{ content: { text: string }[] }>;
};

const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; });

it("memory_forget shows each selectable ID without deleting an ambiguous match", async () => {
  const fetch = mockFetch();
  fetch.respondWith(200, { results: [
    { memory_id: "work-42", content: "same reminder" },
    { memory_id: "home-17", content: "same reminder" },
  ] });
  let toolFactory!: (context: object) => Tool[];
  plugin.register({
    pluginConfig: { backend: "api", apiUrl: "https://memoria.example.com", apiKey: "test-key" },
    logger: { info() {}, warn() {} }, on() {}, registerCli() {}, registerService() {},
    registerTool(factory: typeof toolFactory) { toolFactory = factory; },
  } as any);

  const forget = toolFactory({}).find((tool) => tool.name === "memory_forget")!;
  const result = await forget.execute("call-1", { query: "reminder" });
  const lines = result.content[0].text.split("\n");
  expect(lines[0]).toContain("Re-run with memoryId");
  expect(lines[1]).toContain('memoryId="work-42"');
  expect(lines[2]).toContain('memoryId="home-17"');
  expect(fetch.calls.map(({ method, url }) => [method, new URL(url).pathname]))
    .toEqual([["POST", "/v1/memories/search"]]);
});
