import { afterEach, describe, expect, it } from "vitest";
import { MemoriaClient } from "../client.js";
import plugin from "../index.js";
import { buildApiConfig, mockFetch } from "./helpers.js";

const originalFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = originalFetch; });

describe("profile response validation", () => {
  it.each([null, {}, [], "unexpected", 42, { error: "private upstream detail" },
    { profile: false }, { profile: 0 }, { profile: [] }, { profile: {} }])(
    "rejects malformed profile response %j", async (body) => {
      const mock = mockFetch();
      mock.respondWith(200, body);
      const client = new MemoriaClient(buildApiConfig());
      try {
        await expect(client.profile("u")).rejects.toThrow("Invalid Memoria API profile response");
        expect(mock.calls).toHaveLength(1);
      } finally { client.close(); }
    },
  );

  it.each([
    null,
    "",
    "Likes TypeScript\nPrefers concise answers",
    "No profile memories found.",
    "    喜欢 TypeScript\n    Prefers concise answers\n",
  ])(
    "preserves valid profile %j", async (profile) => {
      const mock = mockFetch();
      mock.respondWith(200, { profile });
      const client = new MemoriaClient(buildApiConfig());
      try {
        expect(await client.profile("u")).toEqual({ user_id: "u", profile: profile || null });
      } finally { client.close(); }
    },
  );
});

describe("memory_profile tool", () => {
  it.each([
    ["No profile memories found.", "No profile memories found."],
    ["    早上好\r\n", "    早上好\r\n"],
    [null, "No profile available yet."],
  ] as const)("renders the API profile %j", async (profile, summary) => {
    const mock = mockFetch();
    mock.respondWith(200, { profile });
    type Tool = { name: string; execute(id: string, params: object): Promise<unknown> };
    let factory!: (ctx: object) => Tool[];
    plugin.register({
      pluginConfig: buildApiConfig(),
      logger: { info() {}, warn() {} },
      on() {}, registerCli() {}, registerService() {},
      registerTool(create: typeof factory) { factory = create; },
    } as any);
    const tool = factory({}).find((entry) => entry.name === "memory_profile")!;
    await expect(tool.execute("profile", {})).resolves.toMatchObject({
      content: [{ type: "text", text: summary }],
      details: { profile: { profile } },
    });
    expect(mock.calls).toHaveLength(1);
  });
});

describe("profile failure receipts", () => {
  it.each([
    { profile: "stale profile", success: false },
    { profile: "stale profile", ok: false },
    { profile: null, ok: false },
    { profile: null, error: "profile lookup failed" },
    { profile: "", success: true, error: { code: "lookup_failed" } },
  ])("rejects explicit failure %j", async (body) => {
    const mock = mockFetch();
    mock.respondWith(200, body);
    const client = new MemoriaClient(buildApiConfig());
    try {
      await expect(client.profile("u")).rejects.toThrow("Invalid Memoria API profile response");
      expect(mock.calls).toHaveLength(1);
    } finally { client.close(); }
  });

  it.each([
    [{ profile: "valid", success: true, error: null }, "valid"],
    [{ profile: "valid", ok: true }, "valid"],
    [{ profile: null, ok: true }, null],
    [{ profile: "", error: "" }, null],
  ] as const)("preserves compatible success %j", async (body, profile) => {
    const mock = mockFetch();
    mock.respondWith(200, body);
    const client = new MemoriaClient(buildApiConfig());
    try {
      expect(await client.profile("u")).toEqual({ user_id: "u", profile });
      expect(mock.calls).toHaveLength(1);
    } finally { client.close(); }
  });
});
