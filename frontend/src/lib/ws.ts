/* Realtime client — presence + live agent feed over WebSocket.
   Live mode only; demo mode keeps its simulated feed. Auto-reconnects with
   backoff and keeps proxies alive with a ping every 25s. */
import { useOS } from "../store";
import type { FeedEvent, PresenceUser } from "../types";
import { onReturn, shouldRest, watchActivity } from "./rest";

let socket: WebSocket | null = null;
let pingTimer: number | null = null;
let retryTimer: number | null = null;
let retryDelay = 1000;
let wantOpen = false;
/* Consecutive attempts that were refused before ever opening.
 *
 * A refused handshake (expired token, deleted workspace) closes without
 * onopen ever firing, and the loop used to back off to 15s and try again
 * forever — production logs showed one tab doing exactly that every ~17s for
 * hours. A dropped connection that HAD opened is different and keeps
 * retrying: that is a network blip, and it heals. */
let refusedInARow = 0;
const MAX_REFUSALS = 6;
let resumeArmed = false;
/* Set while this tab has hung up so the host can sleep; calls the wait off. */
let cancelReturn: (() => void) | null = null;

type WsEvent =
  | { type: "presence"; users: PresenceUser[] }
  | { type: "agent.step"; agent: string; status: "start" | "done"; task: string; user: string; confidence?: number }
  | { type: "chat.message"; conversation_id: string; user: string; agent: string; preview: string }
  | { type: "doc.status"; doc_id: string; title: string; status: string; chunks: number; entities: number; tables?: number }
  | { type: "workflow.run"; workflow: string; status: string; ms?: number }
  | { type: "workflow.notify"; workflow: string; message: string }
  | { type: "workflow.approval"; workflow: string; run_id: string; message: string }
  | { type: "security.pii"; source: string; entities: string[]; user_id?: string }
  | { type: "typing"; user: string }
  | { type: "pong"; quiet?: boolean };

const chatListeners = new Set<(convId: string) => void>();
export function onChatMessage(fn: (convId: string) => void): () => void {
  chatListeners.add(fn);
  return () => chatListeners.delete(fn);
}

/* ── WebRTC signaling (video calls) ──────────────────────────────────────
   rtc.* frames are point-to-point: relayed by the backend to one user,
   never added to the public feed. The Video app subscribes via onRtc. */
export interface RtcEvent {
  type: string; // rtc.ring | rtc.accept | rtc.decline | rtc.offer | rtc.answer | rtc.ice | rtc.caption | rtc.end | rtc.unavailable
  from?: { id: string; name: string; hue: number };
  payload: Record<string, unknown>;
}

const rtcListeners = new Set<(ev: RtcEvent) => void>();
export function onRtc(fn: (ev: RtcEvent) => void): () => void {
  rtcListeners.add(fn);
  return () => rtcListeners.delete(fn);
}

export function sendRtc(type: string, to: string, payload: unknown = {}): boolean {
  if (!socket || socket.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify({ type, to, payload }));
  return true;
}

function feedFrom(ev: WsEvent): Omit<FeedEvent, "id" | "time"> | null {
  switch (ev.type) {
    case "agent.step":
      return ev.status === "start"
        ? { agent: ev.agent, text: `started · ${ev.task}`, kind: "run" }
        : { agent: ev.agent, text: `done${ev.confidence ? ` · ${ev.confidence}% conf` : ""} · ${ev.task}`, kind: "run" };
    case "doc.status":
      return {
        agent: "indexer",
        text: `“${ev.title}” indexed — ${ev.chunks} chunks, ${ev.entities} entities${ev.tables ? `, ${ev.tables} SQL table${ev.tables > 1 ? "s" : ""}` : ""}`,
        kind: "index",
      };
    case "security.pii":
      return { agent: "security", text: `⚑ PII access flagged (${ev.source}) — ${(ev.entities || []).join(", ")}`, kind: "auth" };
    case "workflow.run":
      return { agent: "workflow", text: `${ev.workflow} — ${ev.status}${ev.ms ? ` in ${ev.ms}ms` : ""}`, kind: "system" };
    case "workflow.notify":
      return { agent: "notify", text: ev.message, kind: "system" };
    case "workflow.approval":
      return { agent: "approval", text: `⏸ ${ev.workflow} needs approval — ${ev.message}`, kind: "auth" };
    case "chat.message":
      return { agent: ev.agent || "chat", text: `${ev.user}: ${ev.preview}`, kind: "run" };
    default:
      return null;
  }
}

function handleMessage(raw: string) {
  let ev: WsEvent;
  try {
    ev = JSON.parse(raw);
  } catch {
    return;
  }
  const os = useOS.getState();
  // WebRTC signaling: fan out to the Video app, surface rings globally
  if (typeof ev.type === "string" && ev.type.startsWith("rtc.")) {
    const rtc = ev as unknown as RtcEvent;
    if (rtc.type === "rtc.ring" && rtc.from) {
      const roster = (rtc.payload?.roster as { id: string; name: string; hue: number }[] | undefined);
      os.setRing({ id: rtc.from.id, name: rtc.from.name, hue: rtc.from.hue, roster });
      os.pushFeed({ agent: "video", text: `📞 Incoming video call from ${rtc.from.name}`, kind: "system" });
      os.open("video"); // bring the Video app up so the answer UI is visible
    }
    rtcListeners.forEach((fn) => fn(rtc));
    return;
  }
  if (ev.type === "pong") {
    if (shouldRest(!!ev.quiet)) restUntilReturn();
    return;
  }
  if (ev.type === "presence") {
    os.setOnline(ev.users);
    return;
  }
  if (ev.type === "agent.step") {
    os.setAgentBusy(ev.status === "start");
  }
  if (ev.type === "chat.message") {
    chatListeners.forEach((fn) => fn(ev.conversation_id));
  }
  const item = feedFrom(ev);
  if (item) os.pushFeed(item);
}

/* Nobody is here and the server wants to sleep: hang up, and pick up again
   when someone touches the tab. */
function restUntilReturn(): void {
  if (cancelReturn) return;
  wantOpen = false;
  cancelReturn = onReturn(() => {
    cancelReturn = null;
    wantOpen = true;     // if the old socket is still closing, its onclose reconnects
    connectRealtime();
  });
  socket?.close();
}

export function connectRealtime(): void {
  const { live, token } = useOS.getState();
  if (!live || !token || socket) return;
  wantOpen = true;
  watchActivity();
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${window.location.host}/api/ws?token=${encodeURIComponent(token)}`);
  socket = ws;

  let opened = false;
  ws.onopen = () => {
    opened = true;
    refusedInARow = 0;
    retryDelay = 1000;
    useOS.getState().setWsConnected(true);
    pingTimer = window.setInterval(() => ws.readyState === ws.OPEN && ws.send("ping"), 25000);
  };
  ws.onmessage = (e) => handleMessage(e.data);
  ws.onclose = () => {
    if (pingTimer) window.clearInterval(pingTimer);
    pingTimer = null;
    socket = null;
    const os = useOS.getState();
    os.setWsConnected(false);
    os.setOnline([]);
    if (!opened) refusedInARow += 1;
    if (refusedInARow >= MAX_REFUSALS) {
      // Stop hammering. Try once more when the person comes back to the tab —
      // by then they may have signed in again, or the server recovered.
      if (!resumeArmed) {
        resumeArmed = true;
        document.addEventListener("visibilitychange", function resume() {
          if (document.visibilityState !== "visible") return;
          document.removeEventListener("visibilitychange", resume);
          resumeArmed = false;
          refusedInARow = 0;
          retryDelay = 1000;
          if (wantOpen) connectRealtime();
        });
      }
      return;
    }
    if (wantOpen && os.live && os.token) {
      retryTimer = window.setTimeout(() => {
        retryTimer = null;
        connectRealtime();
      }, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 15000);
    }
  };
  ws.onerror = () => ws.close();
}

export function disconnectRealtime(): void {
  wantOpen = false;
  cancelReturn?.();
  cancelReturn = null;
  refusedInARow = 0;   // a fresh sign-in starts with a clean slate
  if (retryTimer) window.clearTimeout(retryTimer);
  retryTimer = null;
  socket?.close();
  socket = null;
  useOS.getState().setWsConnected(false);
  useOS.getState().setOnline([]);
}
