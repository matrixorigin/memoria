import { afterEach, expect, it } from "vitest";
import plugin from "../index.js";
import { mockFetch } from "./helpers.js";

type Message = { role: string; content: string };
type Hook = (event: { success: boolean; messages: Message[] }, context: object) => Promise<void>;
const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; });

it.each(["agent_end", "before_reset"])("%s sends a contiguous Unicode-safe observation tail", async (name) => {
  const fetch = mockFetch();
  fetch.respondWith(200, { memories: [] });
  const hooks = new Map<string, Hook>();
  plugin.register({
    pluginConfig: {
      backend: "api", apiUrl: "https://memoria.example.com", apiKey: "test-key",
      autoObserve: true, observeMaxChars: 256,
    },
    logger: { info() {}, warn() {} },
    on(name: string, hook: Hook) { hooks.set(name, hook); },
    registerCli() {}, registerTool() {}, registerService() {},
  } as any);

  for (const [trailing, retained] of [[253, "bc"], [255, ""], [252, "🌱bc"]] as const) {
    const latest = { role: "assistant", content: "x".repeat(trailing) };
    const messages = [
      { role: "user", content: "old" },
      { role: "user", content: trailing === 255 ? "prefix🌱" : "prefix🌱bc" },
      latest,
    ];
    await hooks.get(name)!({ success: true, messages }, {});
    expect(fetch.lastCall()?.body).toEqual({
      messages: retained ? [{ role: "user", content: retained }, latest] : [latest],
    });
  }
});
