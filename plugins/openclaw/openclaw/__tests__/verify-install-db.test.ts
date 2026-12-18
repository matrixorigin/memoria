import { execFile } from "node:child_process";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer, type AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { expect, it } from "vitest";

const run = promisify(execFile);
const verifier = fileURLToPath(new URL("../../scripts/verify_plugin_install.mjs", import.meta.url));

it.each(["::1", "127.0.0.1"])("runs deep install checks for a reachable database at %s", async (host, ctx) => {
  const server = createServer((socket) => socket.end());
  try {
    await new Promise<void>((resolve, reject) => {
      server.once("error", reject);
      server.listen(0, host, resolve);
    });
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (host === "::1" && (code === "EAFNOSUPPORT" || code === "EADDRNOTAVAIL")) {
      ctx.skip("IPv6 loopback is unavailable");
      return;
    }
    throw error;
  }

  const dir = await mkdtemp(join(tmpdir(), "memoria-verify-"));
  try {
    // Use Node as a cross-platform fixture CLI: each command is a tiny script in cwd.
    await writeFile(join(dir, "config"), 'console.log(JSON.stringify({ valid: true }));');
    await writeFile(join(dir, "memoria"), `console.log(process.argv[2] === "capabilities"
      ? "memory_branch memory_snapshot" : JSON.stringify({ command: process.argv[2] }));`);
    await writeFile(join(dir, "ltm"), 'console.log(JSON.stringify({ command: process.argv[2] }));');
    const port = (server.address() as AddressInfo).port;
    const dbUrl = `mysql://${host === "::1" ? "[::1]" : host}:${port}/fixture`;
    const config = join(dir, "openclaw.json");
    await writeFile(config, JSON.stringify({ plugins: { entries: { thememoria: {
      enabled: true, config: { backend: "embedded", memoriaExecutable: process.execPath, dbUrl },
    } } } }));

    const { stdout } = await run(process.execPath, [
      verifier, "--config-file", config, "--openclaw-bin", process.execPath,
    ], { cwd: dir });
    expect(JSON.parse(stdout).deepChecks).toMatchObject({
      dbReachable: true, performed: true, skipped: null,
      stats: { command: "stats" }, list: { command: "list" },
    });
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()));
    await rm(dir, { recursive: true, force: true });
  }
});
