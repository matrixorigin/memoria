import { afterEach, describe, expect, it } from "vitest";
import { MemoriaClient } from "../client.js";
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

  it.each([null, "", "Likes TypeScript\nPrefers concise answers"])(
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
