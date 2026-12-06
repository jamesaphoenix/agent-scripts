import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import {
  DEFAULT_KEYCHAIN_SERVICE,
  DEFAULT_OP_REF,
  resolveGoogleKeyDefault,
  type GoogleKeyResolution,
} from "./key.ts";

/**
 * google-auth extension for pi
 * ----------------------------
 * Ensures `process.env.GEMINI_API_KEY` is populated for pi's built-in `google`
 * provider even in non-interactive shells (launchd, SSH, scripts) without ever
 * calling `op read` at startup.
 *
 * Resolution order:
 *   1. GEMINI_API_KEY env var
 *   2. macOS login keychain `jud_gemini_api_key`
 *   3. Local mode-600 cache `~/.config/jud-secrets/jud_gemini_api_key`
 *
 * Source of truth: agent-scripts/pi-extensions/google-auth (symlinked by dotfiles/install.sh).
 */

function formatStatus(res: GoogleKeyResolution): string {
  if (res.key) {
    return `google-auth: ready (source=${res.source}, provider=google)`;
  }
  return (
    `google-auth: not configured (${res.notes.join("; ")}). ` +
    `Run: jud-cache-secret ${DEFAULT_KEYCHAIN_SERVICE} "${DEFAULT_OP_REF}"`
  );
}

export default function googleAuth(pi: ExtensionAPI) {
  const initial = resolveGoogleKeyDefault();
  if (initial.key && !process.env.GEMINI_API_KEY?.trim()) {
    process.env.GEMINI_API_KEY = initial.key;
  }

  pi.registerCommand("google-auth", {
    description: "Show how pi resolved GEMINI_API_KEY for the google provider",
    async handler(_args, ctx) {
      const current = resolveGoogleKeyDefault();
      if (current.key && !process.env.GEMINI_API_KEY?.trim()) {
        process.env.GEMINI_API_KEY = current.key;
      }
      const msg = formatStatus(current);
      if (ctx.hasUI) {
        ctx.ui.notify(msg, current.key ? "info" : "warning");
      } else {
        process.stderr.write(`${msg}\n`);
      }
    },
  });
}
