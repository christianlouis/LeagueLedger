// node --test scripts/*.test.mjs (Node 22.18+ strips the TypeScript types itself)
import assert from "node:assert/strict";
import { createHash, randomBytes } from "node:crypto";
import { test } from "node:test";

import { authCode, base64Url, classify, inAppPath } from "../src/links.ts";

const BASE = "https://app.leagueledger.net";

test("own pages stay in the web view", () => {
  assert.deepEqual(classify(`${BASE}/teams/7`, BASE), { kind: "web" });
  assert.deepEqual(classify("https://checkout.stripe.com/c/pay/x", BASE), { kind: "web" });
  assert.deepEqual(classify("https://www.instagram.com/embed", BASE, false), { kind: "web" });
});

test("login goes to the system browser and keeps a safe next", () => {
  assert.deepEqual(classify(`${BASE}/auth/login?next=/qr/abc`, BASE), { kind: "login", provider: null, next: "/qr/abc" });
  assert.deepEqual(classify(`${BASE}/auth/login?next=//evil.example`, BASE), { kind: "login", provider: null, next: null });
  assert.deepEqual(classify(`${BASE}/auth/login?next=/mobile/login/done`, BASE), { kind: "login", provider: null, next: null });
  assert.deepEqual(classify(`${BASE}/auth/oauth-login/google`, BASE), { kind: "login", provider: "google", next: null });
  assert.deepEqual(classify(`${BASE}/auth/register`, BASE), { kind: "web" });
  assert.deepEqual(classify(`${BASE}/auth/login?error=Login+expired`, BASE), { kind: "web" });
});

test("wallet passes and foreign hosts leave the web view", () => {
  assert.deepEqual(classify(`${BASE}/wallet/passes/abc.pkpass?t=1.2`, BASE), { kind: "wallet" });
  assert.deepEqual(classify("https://pay.google.com/gp/v/save/x", BASE), { kind: "external" });
  assert.deepEqual(classify("https://app.leagueledger.net.evil.example/", BASE), { kind: "external" });
  assert.deepEqual(classify("mailto:quiz@example.com", BASE), { kind: "external" });
  assert.deepEqual(classify("leagueledger://auth?code=x", BASE), { kind: "ignore" });
});

test("notification and app-link targets must be our own paths", () => {
  assert.equal(inAppPath("/leaderboard/nights/3", BASE), "/leaderboard/nights/3");
  assert.equal(inAppPath(`${BASE}/teams/4?x=1`, BASE), "/teams/4?x=1");
  assert.equal(inAppPath("//evil.example", BASE), null);
  assert.equal(inAppPath("https://evil.example/teams/4", BASE), null);
  assert.equal(inAppPath(null, BASE), null);
});

test("auth callback code is parsed strictly", () => {
  const code = "a".repeat(43);
  assert.equal(authCode(`leagueledger://auth?code=${code}`), code);
  assert.equal(authCode("leagueledger://auth?code=<script>"), null);
  assert.equal(authCode(`https://evil.example/auth?code=${code}`), null);
});

test("base64url matches Node's for PKCE", () => {
  for (const size of [1, 2, 3, 31, 32, 33, 48]) {
    const bytes = randomBytes(size);
    assert.equal(base64Url(bytes), bytes.toString("base64url"));
  }
  const verifier = base64Url(randomBytes(48));
  const challenge = base64Url(createHash("sha256").update(verifier).digest());
  assert.equal(challenge.length, 43);
});
