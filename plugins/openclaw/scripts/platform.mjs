import fs from "node:fs";
import os from "node:os";
import path from "node:path";

function usableEnvValue(value) {
  if (typeof value !== "string") {
    return "";
  }
  const trimmed = value.trim();
  return trimmed && trimmed !== "undefined" && trimmed !== "null" ? trimmed : "";
}

export function resolveOpenClawHome(env = process.env, systemHome = os.homedir()) {
  return (
    usableEnvValue(env.OPENCLAW_HOME) ||
    usableEnvValue(env.HOME) ||
    usableEnvValue(env.USERPROFILE) ||
    systemHome
  );
}

export function resolveExecutable(
  command,
  {
    env = process.env,
    platform = process.platform,
    existsSync = fs.existsSync,
    accessSync = fs.accessSync,
    statSync = fs.statSync,
  } = {},
) {
  if (!command) {
    return null;
  }

  const pathApi = platform === "win32" ? path.win32 : path;
  const isExecutable = (candidate) => {
    if (!existsSync(candidate)) {
      return false;
    }
    try {
      if (!statSync(candidate).isFile()) {
        return false;
      }
      accessSync(candidate, fs.constants.X_OK);
      return true;
    } catch {
      return false;
    }
  };

  if (command.includes("/") || command.includes("\\")) {
    const candidate = pathApi.resolve(command);
    return isExecutable(candidate) ? candidate : null;
  }

  const searchPath = usableEnvValue(env.PATH);
  if (!searchPath) {
    return null;
  }
  const extensions = platform === "win32"
    ? (usableEnvValue(env.PATHEXT) || ".COM;.EXE;.BAT;.CMD")
        .split(";")
        .filter(Boolean)
    : [""];
  const hasExtension = platform === "win32" && pathApi.extname(command) !== "";

  for (const directory of searchPath.split(pathApi.delimiter).filter(Boolean)) {
    for (const extension of hasExtension ? [""] : extensions) {
      const candidate = pathApi.resolve(directory, command + extension);
      if (isExecutable(candidate)) {
        return candidate;
      }
    }
  }
  return null;
}
