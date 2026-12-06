/**
 * Google Gemini API key resolution for pi (`--provider google`).
 *
 * Resolution order (synchronous, zero 1Password reads at startup):
 *   1. GEMINI_API_KEY environment variable
 *   2. macOS login keychain service `jud_gemini_api_key` (Darwin only)
 *   3. Local mode-600 cache file `~/.config/jud-secrets/jud_gemini_api_key` (Linux / locked keychain)
 *
 * Refresh the local cache on any machine with:
 *   jud-cache-secret jud_gemini_api_key "op://api-keys/Gemini/api_key"
 *
 * This module has no pi imports so it can be unit-tested with plain `node --test`.
 */
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

export const DEFAULT_KEYCHAIN_SERVICE = "jud_gemini_api_key";
export const DEFAULT_OP_REF = "op://api-keys/Gemini/api_key";
export const DEFAULT_KEYCHAIN_TIMEOUT_MS = 2_000;

export type GoogleKeySource = "env" | "keychain" | "cache-file" | "none";

export interface GoogleKeyResolution {
  key?: string;
  source: GoogleKeySource;
  notes: string[];
}

export interface GoogleKeyDeps {
  env: Record<string, string | undefined>;
  platform: string;
  readKeychain: (service: string, timeoutMs: number) => string | undefined;
  readFile: (path: string) => string | undefined;
  cacheFilePath: string;
}

export function defaultCacheFilePath(home: string = homedir()): string {
  return join(home, ".config", "jud-secrets", DEFAULT_KEYCHAIN_SERVICE);
}

export function readMacKeychainSync(
  service: string,
  timeoutMs: number = DEFAULT_KEYCHAIN_TIMEOUT_MS,
): string | undefined {
  try {
    const out = execFileSync(
      "/usr/bin/security",
      ["find-generic-password", "-s", service, "-w"],
      { encoding: "utf8", timeout: timeoutMs, stdio: ["ignore", "pipe", "ignore"] },
    );
    const trimmed = out.trim();
    return trimmed || undefined;
  } catch {
    return undefined;
  }
}

export function readFileIfPresent(path: string): string | undefined {
  try {
    if (!existsSync(path)) return undefined;
    const trimmed = readFileSync(path, "utf8").trim();
    return trimmed || undefined;
  } catch {
    return undefined;
  }
}

export function resolveGoogleKey(deps: GoogleKeyDeps): GoogleKeyResolution {
  const notes: string[] = [];

  const fromEnv = deps.env.GEMINI_API_KEY?.trim();
  if (fromEnv) return { key: fromEnv, source: "env", notes };

  if (deps.env.PI_GOOGLE_AUTH_DISABLED === "1") {
    notes.push("google-auth disabled by PI_GOOGLE_AUTH_DISABLED=1");
    return { source: "none", notes };
  }

  const service = deps.env.PI_GOOGLE_KEYCHAIN_SERVICE?.trim() || DEFAULT_KEYCHAIN_SERVICE;
  if (deps.platform === "darwin") {
    const fromKeychain = deps.readKeychain(service, DEFAULT_KEYCHAIN_TIMEOUT_MS)?.trim();
    if (fromKeychain) return { key: fromKeychain, source: "keychain", notes };
    notes.push(`macOS keychain service ${service} not found`);
  }

  const fromFile = deps.readFile(deps.cacheFilePath)?.trim();
  if (fromFile) return { key: fromFile, source: "cache-file", notes };
  notes.push(`cache file ${deps.cacheFilePath} not found`);

  return { source: "none", notes };
}

export function resolveGoogleKeyDefault(): GoogleKeyResolution {
  return resolveGoogleKey({
    env: process.env,
    platform: process.platform,
    readKeychain: readMacKeychainSync,
    readFile: readFileIfPresent,
    cacheFilePath: process.env.PI_GOOGLE_CACHE_FILE?.trim() || defaultCacheFilePath(),
  });
}
