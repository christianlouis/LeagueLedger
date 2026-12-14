/**
 * Sign-in in the system browser (ASWebAuthenticationSession / Custom Tab), then
 * hand the session to the web view. Server side: app/views/mobile.py.
 *
 *   1. verifier = 48 random bytes, challenge = base64url(sha256(verifier))
 *   2. browser: /mobile/login?challenge=...  -> normal login (password, Google, Apple)
 *      -> "Open the app" -> leagueledger://auth?code=...
 *   3. web view: /mobile/login/exchange?code=...&verifier=... with the
 *      X-LeagueLedger-App header -> session cookie in the web view
 */
import * as Crypto from "expo-crypto";
import * as WebBrowser from "expo-web-browser";

import { BASE_URL } from "./config";
import { authCode, base64Url } from "./links";

export const APP_HEADER = "X-LeagueLedger-App";

export type ExchangeSource = { uri: string; headers: Record<string, string> };

export async function signIn(provider: string | null, next: string | null): Promise<ExchangeSource | null> {
  const verifier = base64Url(Crypto.getRandomBytes(48));
  const digest = await Crypto.digest(Crypto.CryptoDigestAlgorithm.SHA256, new TextEncoder().encode(verifier));
  const challenge = base64Url(new Uint8Array(digest));
  const params = new URLSearchParams({ challenge });
  if (provider) params.set("provider", provider);
  const result = await WebBrowser.openAuthSessionAsync(`${BASE_URL}/mobile/login?${params}`, "leagueledger://auth", {
    // A fresh browser session each time: no foreign Safari login sneaks into the app.
    preferEphemeralSession: true,
  });
  if (result.type !== "success") return null;
  const code = authCode(result.url);
  if (!code) return null;
  const exchange = new URLSearchParams({ code, verifier });
  if (next) exchange.set("next", next);
  return { uri: `${BASE_URL}/mobile/login/exchange?${exchange}`, headers: { [APP_HEADER]: "1" } };
}
