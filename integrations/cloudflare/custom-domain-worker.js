// Cloudflare Worker for pub showcase domains (e.g. quiz.irish-rover.de).
//
// Runs on the custom hostnames of the leagueledger.net zone (Cloudflare for
// SaaS, route "*/*" on the zone's custom hostnames). Forwards every request to
// the LeagueLedger app with the pub's host in X-LL-Pub-Host; the app's
// CustomDomainMiddleware shows the pub's showcase there and redirects private
// paths to the main address.
//
// Bindings:
//   ORIGIN        plain text, e.g. "https://app.leagueledger.net"
//   PROXY_SECRET  secret, same value as CUSTOM_DOMAIN_PROXY_SECRET in the app
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const origin = new URL(env.ORIGIN || "https://app.leagueledger.net");
    if (url.hostname === origin.hostname) {
      return fetch(request); // never loop on the main address
    }
    const target = new URL(url.pathname + url.search, origin);
    const headers = new Headers(request.headers);
    headers.set("X-LL-Pub-Host", url.hostname);
    if (env.PROXY_SECRET) headers.set("X-LL-Proxy-Secret", env.PROXY_SECRET);
    const init = { method: request.method, headers, redirect: "manual" };
    if (!["GET", "HEAD"].includes(request.method)) init.body = request.body;
    // The pub domain's own cookie only carries the language choice; logins
    // happen on the main address (the app redirects there).
    return fetch(target, init);
  },
};
