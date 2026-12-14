/**
 * Where a link inside the web view goes. Pure functions, tested in scripts/links.test.mjs.
 *
 * - "web":      stays in the web view (our own pages, Stripe checkout, frames)
 * - "login":    our login page: sign in in the system browser instead
 *               (Google and Apple refuse sign-ins inside embedded web views)
 * - "wallet":   an Apple Wallet pass: opened in Safari's "Add to Wallet" sheet
 * - "external": everything else (Google Wallet, Instagram, maps, mail, phone):
 *               handed to the phone, so the app never turns into a browser
 */

export type LinkAction =
  | { kind: "web" }
  | { kind: "login"; provider: string | null; next: string | null }
  | { kind: "wallet" }
  | { kind: "external" }
  | { kind: "ignore" };

/** Hosts that may load inside the web view besides our own (payment pages of table bookings). */
const WEB_VIEW_HOSTS = [/^checkout\.stripe\.com$/, /^js\.stripe\.com$/, /^hooks\.stripe\.com$/, /^m\.stripe\.network$/];

const PROVIDER_RE = /^\/auth\/oauth-login\/([A-Za-z0-9_-]{1,40})$/;

function safeNext(value: string | null): string | null {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.includes("\\")) return null;
  if (value.startsWith("/auth/") || value.startsWith("/mobile/")) return null;
  return value;
}

export function classify(rawUrl: string, baseUrl: string, isTopFrame = true): LinkAction {
  let url: URL;
  let base: URL;
  try {
    url = new URL(rawUrl);
    base = new URL(baseUrl);
  } catch {
    return { kind: "ignore" };
  }
  if (url.protocol === "about:" || url.protocol === "blob:" || url.protocol === "data:") return { kind: "web" };
  if (url.protocol === "leagueledger:") return { kind: "ignore" };
  if (url.protocol !== "https:" && url.protocol !== "http:") return { kind: "external" }; // mailto:, tel:, maps:
  // Embedded frames (Instagram feed, maps, Stripe elements) are part of the page.
  if (!isTopFrame) return { kind: "web" };

  if (url.host === base.host) {
    if (url.pathname.endsWith(".pkpass")) return { kind: "wallet" };
    // The login page with an error (e.g. an expired hand-over) is shown, not reopened in a loop.
    if (url.pathname === "/auth/login" && !url.searchParams.has("error")) {
      return { kind: "login", provider: null, next: safeNext(url.searchParams.get("next")) };
    }
    const provider = PROVIDER_RE.exec(url.pathname);
    if (provider) return { kind: "login", provider: provider[1], next: null };
    return { kind: "web" };
  }
  if (WEB_VIEW_HOSTS.some((re) => re.test(url.hostname))) return { kind: "web" };
  return { kind: "external" };
}

/** A notification's or app link's target as a path on our site, or null. */
export function inAppPath(rawUrl: string | null | undefined, baseUrl: string): string | null {
  if (!rawUrl) return null;
  if (rawUrl.startsWith("/") && !rawUrl.startsWith("//") && !rawUrl.includes("\\")) return rawUrl;
  try {
    const url = new URL(rawUrl);
    const base = new URL(baseUrl);
    if (url.protocol === "https:" && url.host === base.host) return url.pathname + url.search + url.hash;
  } catch {
    // not a URL
  }
  return null;
}

/** The ?code= of the leagueledger://auth callback, or null. */
export function authCode(callbackUrl: string): string | null {
  try {
    const url = new URL(callbackUrl);
    if (url.protocol !== "leagueledger:" || url.host !== "auth") return null;
    const code = url.searchParams.get("code");
    return code && /^[A-Za-z0-9_-]{20,100}$/.test(code) ? code : null;
  } catch {
    return null;
  }
}

/** base64url without padding (RFC 7636). */
export function base64Url(bytes: Uint8Array): string {
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
  let out = "";
  let i = 0;
  for (; i + 2 < bytes.length; i += 3) {
    const n = (bytes[i] << 16) | (bytes[i + 1] << 8) | bytes[i + 2];
    out += chars[(n >> 18) & 63] + chars[(n >> 12) & 63] + chars[(n >> 6) & 63] + chars[n & 63];
  }
  if (i < bytes.length) {
    const n = (bytes[i] << 16) | ((bytes[i + 1] ?? 0) << 8);
    out += chars[(n >> 18) & 63] + chars[(n >> 12) & 63];
    if (i + 1 < bytes.length) out += chars[(n >> 6) & 63];
  }
  return out;
}
