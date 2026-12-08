export function resolveOpenClawHome(
  env?: Record<string, string | undefined>,
  systemHome?: string,
): string;

export function resolveExecutable(
  command: string | null | undefined,
  options?: {
    env?: Record<string, string | undefined>;
    platform?: string;
    existsSync?: (path: string) => boolean;
    accessSync?: (path: string, mode?: number) => void;
    statSync?: (path: string) => { isFile: () => boolean };
  },
): string | null;
