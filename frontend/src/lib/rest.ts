/* Letting a free host sleep.
 *
 * The server rests at night (KEEPALIVE_HOURS) because its free hours run out
 * otherwise. But every open tab pings its WebSocket every 25 seconds, and the
 * host counts that as traffic — so one laptop left open overnight kept the
 * site awake all by itself. During the rest hours the server marks its pongs
 * "quiet"; a tab nobody has touched for a while then hangs up, and picks up
 * again the moment somebody comes back. A tab in use, or on a call, stays. */

export const UNATTENDED_MS = 10 * 60 * 1000;

const EVENTS = ["pointerdown", "keydown", "wheel", "touchstart"] as const;

let lastUsed = Date.now();
let callActive = false;
let watching = false;

/** Start noticing whether anyone is using this tab. Safe to call repeatedly. */
export function watchActivity(): void {
  if (watching) return;
  watching = true;
  const used = () => { lastUsed = Date.now(); };
  for (const e of EVENTS) window.addEventListener(e, used, { passive: true, capture: true });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) used(); });
  used();
}

/** A video call has no clicks in it, but it is certainly in use. */
export function setCallActive(on: boolean): void {
  callActive = on;
  lastUsed = Date.now();
}

export function shouldRest(quiet: boolean, now = Date.now()): boolean {
  return quiet && !callActive && now - lastUsed >= UNATTENDED_MS;
}

/** Run `fn` once, the next time someone touches or returns to this tab.
 *  Returns a function that calls it off. */
export function onReturn(fn: () => void): () => void {
  const off = () => {
    for (const e of EVENTS) window.removeEventListener(e, back, true);
    document.removeEventListener("visibilitychange", seen);
  };
  const back = () => { off(); fn(); };
  const seen = () => { if (!document.hidden) back(); };
  for (const e of EVENTS) window.addEventListener(e, back, { passive: true, capture: true });
  document.addEventListener("visibilitychange", seen);
  return off;
}
