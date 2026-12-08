import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { resolveExecutable, resolveOpenClawHome } from "../../scripts/platform.mjs";

describe("OpenClaw platform paths", () => {
  it("follows OpenClaw's cross-platform home precedence", () => {
    expect(
      resolveOpenClawHome(
        {
          OPENCLAW_HOME: " C:\\OpenClaw ",
          HOME: "/home/ignored",
          USERPROFILE: "C:\\Users\\ignored",
        },
        "/fallback",
      ),
    ).toBe("C:\\OpenClaw");
    expect(
      resolveOpenClawHome(
        { HOME: "", USERPROFILE: "C:\\Users\\alice" },
        "/fallback",
      ),
    ).toBe("C:\\Users\\alice");
    expect(
      resolveOpenClawHome(
        { HOME: "undefined", USERPROFILE: "null" },
        "/fallback",
      ),
    ).toBe("/fallback");
  });

  it("finds Windows command shims without Unix utilities", () => {
    const expected = "C:\\OpenClaw\\bin\\memoria.CMD";
    expect(
      resolveExecutable("memoria", {
        platform: "win32",
        env: { PATH: "C:\\Other;C:\\OpenClaw\\bin", PATHEXT: ".EXE;.CMD" },
        existsSync: (candidate: string) => candidate === expected,
        accessSync: () => {},
        statSync: () => ({ isFile: () => true }),
      }),
    ).toBe(expected);
  });

  it("ignores searchable directories and finds a later executable file", () => {
    const root = mkdtempSync(join(tmpdir(), "memoria-path-"));
    const blockedBin = join(root, "blocked-bin");
    const validBin = join(root, "valid-bin");
    const directoryCandidate = join(blockedBin, "memoria");
    const fileCandidate = join(validBin, "memoria");

    try {
      mkdirSync(directoryCandidate, { recursive: true });
      mkdirSync(validBin);
      writeFileSync(fileCandidate, "", { mode: 0o755 });

      expect(
        resolveExecutable("memoria", {
          platform: "linux",
          env: { PATH: `${blockedBin}:${validBin}` },
        }),
      ).toBe(fileCandidate);
      expect(
        resolveExecutable("memoria", {
          platform: "linux",
          env: { PATH: blockedBin },
        }),
      ).toBeNull();
      expect(
        resolveExecutable(directoryCandidate, { platform: "linux", env: {} }),
      ).toBeNull();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("rejects missing commands and preserves explicit paths", () => {
    expect(
      resolveExecutable("missing", {
        platform: "linux",
        env: { PATH: "/usr/bin:/opt/bin" },
        existsSync: () => false,
        accessSync: () => {},
      }),
    ).toBeNull();
    expect(
      resolveExecutable("/opt/memoria", {
        platform: "linux",
        env: {},
        existsSync: (candidate: string) => candidate === "/opt/memoria",
        accessSync: () => {},
        statSync: () => ({ isFile: () => true }),
      }),
    ).toBe("/opt/memoria");
  });
});
