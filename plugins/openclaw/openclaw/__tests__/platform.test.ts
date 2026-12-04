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
      }),
    ).toBe(expected);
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
      }),
    ).toBe("/opt/memoria");
  });
});
