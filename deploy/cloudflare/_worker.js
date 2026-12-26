// The short address: Cloudflare Pages project "kos-ai" → the real K-OS server.
//
// Every request is passed on and the answer passed back, so the short address
// stays in the browser's bar. Live connections (WebSockets) go through the same
// way: fetch() hands back the upgraded socket and returning it is enough.
//
// Free plan: 100,000 requests a day, counted per request, not per live message.
// To change the server, edit HOME and upload this file again:
// Cloudflare → Workers & Pages → kos-ai → Create deployment.
const HOME = "app--k-os--bysjfqj4xb8r.code.run";

export default {
  async fetch(request) {
    const url = new URL(request.url);
    const here = url.origin;
    url.protocol = "https:";
    url.hostname = HOME;
    url.port = "";

    const onward = new Request(new Request(url, request), { redirect: "manual" });
    // K-OS limits sign-in attempts per visitor. Without this, everyone behind
    // the short address would look like one person and share one limit.
    const visitor = request.headers.get("CF-Connecting-IP");
    if (visitor) onward.headers.set("X-Forwarded-For", visitor);

    const answer = await fetch(onward);
    const to = answer.headers.get("Location");
    if (!to || !to.startsWith(`https://${HOME}/`)) return answer;
    const moved = new Response(answer.body, answer);
    moved.headers.set("Location", here + to.slice(`https://${HOME}`.length));
    return moved;
  },
};
