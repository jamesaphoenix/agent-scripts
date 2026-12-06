import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  DEFAULT_KEYCHAIN_SERVICE,
  resolveGoogleKey,
  type GoogleKeyDeps,
} from "../../pi-extensions/google-auth/key.ts";

function makeDeps(overrides: Partial<GoogleKeyDeps> = {}): GoogleKeyDeps {
  return {
    env: {},
    platform: "darwin",
    readKeychain: () => undefined,
    readFile: () => undefined,
    cacheFilePath: "/tmp/nonexistent-jud-gemini-key",
    ...overrides,
  };
}

describe("google-auth key resolution", () => {
  it("prefers GEMINI_API_KEY from env without touching keychain or disk", () => {
    let keychainCalled = false;
    let fileCalled = false;
    const res = resolveGoogleKey(
      makeDeps({
        env: { GEMINI_API_KEY: "  env-secret-value  " },
        readKeychain: () => {
          keychainCalled = true;
          return "kc-secret";
        },
        readFile: () => {
          fileCalled = true;
          return "file-secret";
        },
      }),
    );
    assert.equal(res.source, "env");
    assert.equal(res.key, "env-secret-value");
    assert.equal(keychainCalled, false);
    assert.equal(fileCalled, false);
  });

  it("reads macOS login keychain on darwin when env is unset", () => {
    let seenService = "";
    const res = resolveGoogleKey(
      makeDeps({
        platform: "darwin",
        readKeychain: (service) => {
          seenService = service;
          return "kc-gemini-key\n";
        },
      }),
    );
    assert.equal(res.source, "keychain");
    assert.equal(res.key, "kc-gemini-key");
    assert.equal(seenService, DEFAULT_KEYCHAIN_SERVICE);
  });

  it("falls back to local cache file on Linux (skipping macOS keychain)", () => {
    let keychainCalled = false;
    const res = resolveGoogleKey(
      makeDeps({
        platform: "linux",
        readKeychain: () => {
          keychainCalled = true;
          return "should-not-run";
        },
        readFile: () => "linux-cached-key",
      }),
    );
    assert.equal(keychainCalled, false);
    assert.equal(res.source, "cache-file");
    assert.equal(res.key, "linux-cached-key");
  });

  it("falls back to local cache file on darwin when keychain is locked or empty", () => {
    const res = resolveGoogleKey(
      makeDeps({
        platform: "darwin",
        readKeychain: () => undefined,
        readFile: () => "fallback-file-key",
      }),
    );
    assert.equal(res.source, "cache-file");
    assert.equal(res.key, "fallback-file-key");
  });

  it("respects PI_GOOGLE_AUTH_DISABLED=1 when env key is absent", () => {
    const res = resolveGoogleKey(
      makeDeps({
        env: { PI_GOOGLE_AUTH_DISABLED: "1" },
        readKeychain: () => "kc-key",
      }),
    );
    assert.equal(res.source, "none");
    assert.equal(res.key, undefined);
  });
});
