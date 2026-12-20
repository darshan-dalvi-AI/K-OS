/* API client with graceful demo fallback.
   Live mode: requests hit the FastAPI backend (vite proxy → :8000).
   Demo mode: identical shapes served from mock.ts with realistic latency. */
import { useOS } from "../store";
import type { Citation, Doc, GraphEdge, GraphNode, SessionUser, TraceInfo, WorkflowDef, WorkflowRunInfo } from "../types";
import { DB_SCHEMA, DOCS, MEMORIES as SAMPLE_MEMORIES, MOCK_GRAPH, MOCK_TRACES, MOCK_USERS, MOCK_WORKFLOWS, mockAnalyze, mockChart, mockChat, mockMinutes, mockRunWorkflow, mockSQL } from "./mock";

const delay = (ms: number) => new Promise((r) => setTimeout(r, ms));

/* ── mid-session resilience ─────────────────────────────────────────
   If the backend process dies while the app is open (closed terminal,
   crash, redeploy), fetch fails at the NETWORK level. Instead of letting
   windows crash, we demote to demo mode (mock data keeps every app
   usable) and poll /api/health in the background to restore live mode
   the moment the backend returns. */
let recoveryTimer: number | null = null;

function notifyFeed(text: string) {
  useOS.getState().pushFeed({ agent: "system", text, kind: "system" });
}

function startRecoveryLoop() {
  if (recoveryTimer != null) return;
  recoveryTimer = window.setInterval(async () => {
    if (!(await ping())) return; // still down — keep waiting
    const stop = () => { if (recoveryTimer != null) { window.clearInterval(recoveryTimer); recoveryTimer = null; } };
    const { token } = useOS.getState();
    if (!token) { stop(); return; }
    try {
      const me = await fetch("/api/auth/me", { headers: { Authorization: `Bearer ${token}` } });
      if (me.ok) {
        useOS.getState().setLive(true);
        notifyFeed("Backend is back — live mode restored.");
      } else if (me.status === 403 && me.headers.get("X-Verification-Required") === "1") {
        useOS.setState({ live: true, emailVerified: false });
        notifyFeed("Backend is back. Verify your email to finish setting up this workspace.");
      } else {
        // backend restarted with a fresh database → old session is gone
        notifyFeed("Backend is back, but your session expired (database was reset). Log out and back in for live mode.");
      }
      stop();
    } catch {
      /* went down again mid-check — keep polling */
    }
  }, 15000);
}

export function demoteToDemo(): void {
  const os = useOS.getState();
  if (!os.live) return;
  os.setLive(false);
  notifyFeed("Backend unreachable — switched to demo mode (mock data). Watching for it to come back…");
  startRecoveryLoop();
}

/** An API failure that keeps the per-field detail the server sent, so a form
 *  can say "Company name is too short" instead of a blanket "Invalid input". */
/** Raised whenever the server refuses an action on plan grounds. UpgradeDialog
 *  listens for it, so no screen has to handle 402 for itself. */
export const PLAN_LIMIT_EVENT = "k-os:plan-limit";

/** A plan limit that stopped an action, with everything needed to offer the
 *  upgrade instead of just refusing. */
export interface PlanBlock {
  limit: string; used: number; plan: string; plan_name: string;
  upgrade_to: string | null; upgrade_name: string | null; upgrade_allows: string | null;
}

export class ApiError extends Error {
  status: number;
  fields: { field: string; problem: string }[];
  /** Present when the server answered 402 — the action was refused on plan
   *  grounds, which is a sales conversation rather than a failure. */
  planBlock?: PlanBlock;
  constructor(message: string, status: number, fields: { field: string; problem: string }[] = [],
              planBlock?: PlanBlock) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.fields = fields;
    this.planBlock = planBlock;
  }
}

/** Turn a server field name + rule into something a person can act on. */
const FIELD_LABELS: Record<string, string> = {
  company_name: "Company name",
  full_name: "Your name",
  email: "Email",
  password: "Password",
  message: "Message",
  role: "Role",
  confirm: "Confirmation",
  industry: "Industry",
};

export function friendlyFieldError(field: string, problem: string): string {
  const label = FIELD_LABELS[field] ?? field.replace(/_/g, " ");
  const p = problem.toLowerCase();
  if (p.includes("at least") && p.includes("character")) {
    const n = problem.match(/\d+/)?.[0];
    return `${label} must be at least ${n ?? "a few"} characters.`;
  }
  if (p.includes("at most") && p.includes("character")) {
    const n = problem.match(/\d+/)?.[0];
    return `${label} must be ${n ?? "shorter"} characters or fewer.`;
  }
  if (p.includes("valid email") || p.includes("email address")) {
    return "That doesn't look like a valid email address.";
  }
  if (p.includes("field required") || p.includes("missing")) return `${label} is required.`;
  if (p.includes("input should be")) return `${label} isn't one of the allowed values.`;
  return `${label}: ${problem}`;
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const { token } = useOS.getState();
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...options.headers,
      },
    });
  } catch (err) {
    if ((err as DOMException)?.name === "AbortError") throw err;
    demoteToDemo(); // network-level failure: backend process is gone
    throw new Error("Backend unreachable — switched to demo mode. Try that again.");
  }
  if (!res.ok) {
    // The server is the authority on whether an address is proven. If it says
    // "not verified" on any call, drop straight back to the gate instead of
    // leaving a desktop on screen whose every request will fail.
    if (res.status === 403 && res.headers.get("X-Verification-Required") === "1") {
      useOS.setState({ emailVerified: false });
    }
    // FastAPI errors arrive as {"detail": "..."} and, for validation failures,
    // {"errors": [{field, problem}]}. Keep the field detail — throwing it away
    // is what reduced a fixable mistake to a blank "Invalid input".
    const raw = (await res.text().catch(() => "")) || "";
    let msg = raw;
    let fields: { field: string; problem: string }[] = [];
    let planBlock: PlanBlock | undefined;
    try {
      const j = JSON.parse(raw) as {
        detail?: unknown; errors?: { field: string; problem: string }[];
        limit?: string; plan?: string;
      };
      if (Array.isArray(j?.errors) && j.errors.length) {
        fields = j.errors;
        msg = j.errors.map((e) => friendlyFieldError(e.field, e.problem)).join(" ");
      } else if (j && j.detail) {
        msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
      }
      // 402 carries the plan context so callers can offer the upgrade rather
      // than showing the customer a dead end.
      if (res.status === 402 && j?.limit) planBlock = j as unknown as PlanBlock;
    } catch { /* plain-text body */ }
    // Raised centrally: every screen gets the upgrade offer without having to
    // know that plans exist, and none of them can forget to handle a 402.
    if (planBlock) {
      window.dispatchEvent(new CustomEvent(PLAN_LIMIT_EVENT, { detail: { ...planBlock, detail: msg } }));
    }
    throw new ApiError(msg || `HTTP ${res.status}`, res.status, fields, planBlock);
  }

  /* A successful response does not always carry a body.
   *
   * Eight endpoints answer `204 No Content` — deleting a document, a task, a
   * chart, a conversation, a custom agent, a workflow, a code project, a code
   * file. `res.json()` on an empty body throws
   *
   *     Failed to execute 'json' on 'Response': Unexpected end of JSON input
   *
   * which is a uniquely bad failure to have here, because the delete had
   * already SUCCEEDED. The server did the work, returned 204 to say so, and the
   * client then reported an error for it. Callers that wrapped the call in a
   * try/catch swallowed it and looked fine; Knowledge did not, so it showed a
   * red banner over a document that was already gone — and invited the person
   * to click delete again.
   *
   * 205 is included for the same reason. Anything else is read as text first,
   * so a body-less 200 from a proxy cannot reintroduce the same crash.
   */
  if (res.status === 204 || res.status === 205) return undefined as T;

  const body = await res.text();
  if (!body) return undefined as T;
  try {
    return JSON.parse(body) as T;
  } catch {
    // Valid status, unparseable body: a real server fault. Say that, rather
    // than leaking a DOM exception about JSON into the interface.
    throw new ApiError(`The server sent a malformed response (HTTP ${res.status}).`, res.status);
  }
}

/* ── live status ── */
export interface HealthInfo {
  status: string;
  version: string;
  database?: string;
  llm?: {
    provider: string;
    configured_model: string | null;
    answering_model: string | null;
    /** ok | degraded | unknown (no call yet) | mock (no model configured) */
    state: string;
    last_error: string | null;
    last_call_at: string | null;
  };
  /** Short commit of the build that is answering. */
  commit?: string;
  /** Email provider name ("none" = no reset/verification emails). */
  email?: string;
  backups?: { enabled: boolean; last_at: string | null; last_ok: boolean | null; count: number };
}

/** Platform owner: send a test email to yourself and report what happened. */
export const apiTestEmail = () =>
  request<{ ok: boolean; provider: string; to?: string; detail: string }>("/admin/email/test", { method: "POST" });

export async function apiHealth(): Promise<HealthInfo | null> {
  try {
    const res = await fetch("/api/health", { cache: "no-store" });
    return res.ok ? ((await res.json()) as HealthInfo) : null;
  } catch {
    return null;
  }
}

/* ── what the assistant remembers about me ── */
export interface MemoryItem { id: string; kind: string; content: string; created_at: string }

export async function apiMyMemories(): Promise<MemoryItem[]> {
  const { live, token } = useOS.getState();
  if (live && token) return request<MemoryItem[]>("/me/memories");
  return SAMPLE_MEMORIES;
}

export async function apiForgetMemory(id: string): Promise<void> {
  const { live, token } = useOS.getState();
  if (live && token) await request<void>(`/me/memories/${id}`, { method: "DELETE" });
}

export async function ping(): Promise<boolean> {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 2000);
    const res = await fetch("/api/health", { signal: controller.signal });
    clearTimeout(timer);
    return res.ok;
  } catch {
    return false;
  }
}

export interface Session { user: SessionUser; token: string | null; live: boolean; orgName: string | null; isOwner?: boolean; industry?: string; emailVerified?: boolean; verificationSent?: boolean;
  /** A throwaway workspace: real while you use it, deleted afterwards. */
  demo?: boolean; demoExpiresIn?: number | null }

export async function apiLogin(email: string, password: string): Promise<Session> {
  if (useOS.getState().live) {
    try {
      const data = await request<AuthResponse>("/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      return { user: data.user, token: data.token.access_token, live: true,
               orgName: data.org?.name ?? null, isOwner: !!data.is_platform_owner,
               industry: data.org?.industry ?? "",
               emailVerified: data.email_verified !== false,
               verificationSent: !!data.verification_sent,
               demo: !!data.demo, demoExpiresIn: data.demo_expires_in ?? null };
    } catch (err) {
      // fall through to demo credentials so the UI is never a dead end
      const demo = MOCK_USERS.find((u) => u.email === email && u.password === password);
      if (!demo) throw err;
    }
  }
  await delay(600);
  const demo = MOCK_USERS.find((u) => u.email === email && u.password === password);
  if (!demo) throw new Error("Invalid credentials");
  const { password: _pw, ...user } = demo;
  return { user, token: null, live: false, orgName: "K-OS Demo Workspace" };
}

/** Create a brand-new company workspace + its first admin (multi-tenant SaaS). */
export async function apiSignup(company_name: string, full_name: string, email: string, password: string): Promise<Session> {
  if (useOS.getState().live) {
    const data = await request<AuthResponse>("/auth/signup", {
      method: "POST",
      body: JSON.stringify({ company_name, full_name, email, password }),
    });
    return { user: data.user, token: data.token.access_token, live: true,
             orgName: data.org?.name ?? company_name, isOwner: !!data.is_platform_owner,
             industry: data.org?.industry ?? "",
             emailVerified: data.email_verified !== false,
             verificationSent: !!data.verification_sent,
             demo: !!data.demo, demoExpiresIn: data.demo_expires_in ?? null };
  }
  // demo mode (no backend): simulate an admin session for the new workspace
  await delay(700);
  return {
    user: { id: "demo-owner", email, full_name, role: "admin", avatar_hue: 265 },
    token: null, live: false, orgName: company_name,
  };
}

export interface ChatResult {
  agent: string;
  plan: string[];
  answer: string;
  citations: Citation[];
  confidence: number;
}

export async function apiChat(message: string, agent?: string): Promise<ChatResult> {
  const { live, token } = useOS.getState();
  if (live && token) {
    try {
      const data = await request<{
        message: { content: string; agent: string; confidence: number };
        plan: string[];
        retrieved: Citation[];
      }>("/chat", { method: "POST", body: JSON.stringify({ message, agent: agent || null }) });
      return {
        agent: data.message.agent,
        plan: data.plan,
        answer: data.message.content,
        citations: data.retrieved,
        confidence: data.message.confidence,
      };
    } catch (err) {
      if (useOS.getState().live) throw err; // real API error — surface it
      /* backend died mid-session → demoted: answer from demo data instead */
    }
  }
  await delay(700 + Math.random() * 800);
  const reply = mockChat(message);
  return agent && agent !== "auto" ? { ...reply, agent, plan: [agent] } : reply;
}

/* ── streaming chat (SSE) ── */
export interface StreamMeta {
  conversation_id: string;
  agent: string;
  plan: string[];
  citations: Citation[];
  confidence: number;
  degraded?: boolean;
}

async function streamMock(
  message: string,
  agent: string | undefined,
  handlers: { onMeta: (m: StreamMeta) => void; onDelta: (text: string) => void },
  signal?: AbortSignal,
): Promise<void> {
  await delay(450 + Math.random() * 500);
  const r = mockChat(message);
  const routed = agent && agent !== "auto" ? { ...r, agent, plan: [agent] } : r;
  handlers.onMeta({ conversation_id: "demo", agent: routed.agent, plan: routed.plan, citations: routed.citations, confidence: routed.confidence });
  const text = routed.answer;
  const step = Math.max(4, Math.floor(text.length / 110));
  for (let i = 0; i < text.length; i += step) {
    if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
    handlers.onDelta(text.slice(i, i + step));
    await delay(13);
  }
}

export async function apiChatStream(
  message: string,
  agent: string | undefined,
  handlers: { onMeta: (m: StreamMeta) => void; onDelta: (text: string) => void },
  signal?: AbortSignal,
): Promise<void> {
  const { live, token } = useOS.getState();

  // demo mode: identical streaming behavior over mock data
  if (!(live && token)) return streamMock(message, agent, handlers, signal);

  let res: Response;
  try {
    res = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({ message, agent: agent || null }),
      signal,
    });
  } catch (err) {
    if ((err as DOMException)?.name === "AbortError") throw err;
    // backend process is gone → demote and answer this message from demo data
    demoteToDemo();
    return streamMock(message, agent, handlers, signal);
  }
  if (!res.ok || !res.body) throw new Error((await res.text().catch(() => "")) || `HTTP ${res.status}`);

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    let done: boolean, value: Uint8Array | undefined;
    try {
      ({ done, value } = await reader.read());
    } catch (err) {
      if ((err as DOMException)?.name === "AbortError") throw err;
      // connection dropped mid-stream (backend closed while answering)
      demoteToDemo();
      handlers.onDelta("\n\n_Connection to the backend was lost mid-answer — K-OS switched to demo mode._");
      return;
    }
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sep;
    while ((sep = buffer.indexOf("\n\n")) >= 0) {
      const raw = buffer.slice(0, sep).trim();
      buffer = buffer.slice(sep + 2);
      if (!raw.startsWith("data:")) continue;
      try {
        const ev = JSON.parse(raw.slice(5));
        if (ev.type === "meta") handlers.onMeta(ev);
        else if (ev.type === "delta") handlers.onDelta(ev.text);
      } catch {
        /* ignore malformed frame */
      }
    }
  }
}

/* ── knowledge graph ── */
export async function apiGraph(q = ""): Promise<{ nodes: GraphNode[]; edges: GraphEdge[] }> {
  const { live, token } = useOS.getState();
  if (live && token) return request(`/graph?q=${encodeURIComponent(q)}&limit=80`);
  await delay(350);
  if (!q) return MOCK_GRAPH;
  const ql = q.toLowerCase();
  const nodes = MOCK_GRAPH.nodes.filter((n) => n.name.toLowerCase().includes(ql));
  const ids = new Set(nodes.map((n) => n.id));
  return { nodes, edges: MOCK_GRAPH.edges.filter((e) => ids.has(e.source) && ids.has(e.target)) };
}

/* ── SQL assistant (live NL→SQL + database explorer) ── */
export interface SQLResult {
  sql: string;
  explanation: string;
  warning?: string;
  columns: string[];
  rows: (string | number)[][];
}

export interface SchemaTable {
  table: string;
  rows: number;
  columns: string[];
  source?: string; // set for structured tables extracted from uploaded documents
}

export async function apiSql(question: string): Promise<SQLResult> {
  const { live, token } = useOS.getState();
  if (live && token) {
    try {
      return await request<SQLResult>("/agents/sql", { method: "POST", body: JSON.stringify({ question }) });
    } catch {
      /* fall through to demo shape */
    }
  }
  await delay(650);
  return mockSQL(question);
}

export async function apiSchema(): Promise<SchemaTable[]> {
  const { live, token } = useOS.getState();
  if (live && token) {
    try {
      return await request<SchemaTable[]>("/agents/sql/schema");
    } catch {
      /* fall through */
    }
  }
  await delay(200);
  return DB_SCHEMA;
}

/* ── workflows ── */
type WorkflowWire = Omit<WorkflowDef, "nodes" | "edges"> & { nodes: string; edges: string };

const parseWf = (w: WorkflowWire): WorkflowDef => ({
  ...w,
  nodes: JSON.parse(w.nodes || "[]"),
  edges: JSON.parse(w.edges || "[]"),
});

let demoWorkflows: WorkflowDef[] | null = null;
const demoWfs = () => (demoWorkflows ??= structuredClone(MOCK_WORKFLOWS));

export async function apiWorkflows(): Promise<WorkflowDef[]> {
  const { live, token } = useOS.getState();
  if (live && token) return (await request<WorkflowWire[]>("/workflows")).map(parseWf);
  await delay(300);
  return demoWfs();
}

export async function apiSaveWorkflow(wf: WorkflowDef): Promise<WorkflowDef> {
  const { live, token } = useOS.getState();
  const body = JSON.stringify({
    name: wf.name, description: wf.description, trigger: wf.trigger,
    nodes: wf.nodes, edges: wf.edges, enabled: wf.enabled,
  });
  if (live && token) {
    const isNew = wf.id.startsWith("new-");
    const data = await request<WorkflowWire>(isNew ? "/workflows" : `/workflows/${wf.id}`, {
      method: isNew ? "POST" : "PUT",
      body,
    });
    return parseWf(data);
  }
  await delay(250);
  const list = demoWfs();
  const saved = { ...wf, id: wf.id.startsWith("new-") ? `wf-${Date.now()}` : wf.id };
  const i = list.findIndex((w) => w.id === wf.id);
  if (i >= 0) list[i] = saved;
  else list.unshift(saved);
  return saved;
}

export async function apiDeleteWorkflow(id: string): Promise<void> {
  const { live, token } = useOS.getState();
  if (live && token) {
    await request(`/workflows/${id}`, { method: "DELETE" });
    return;
  }
  await delay(200);
  demoWorkflows = demoWfs().filter((w) => w.id !== id);
}

export async function apiRunWorkflow(id: string, input: string): Promise<WorkflowRunInfo> {
  const { live, token } = useOS.getState();
  if (live && token) {
    const data = await request<Omit<WorkflowRunInfo, "log"> & { log: string }>(`/workflows/${id}/run`, {
      method: "POST",
      body: JSON.stringify({ input }),
    });
    return { ...data, log: JSON.parse(data.log || "[]") };
  }
  await delay(500);
  const wf = demoWfs().find((w) => w.id === id);
  if (!wf) throw new Error("Workflow not found");
  return mockRunWorkflow(wf, input);
}

/* ── traces ── */
export async function apiTraces(): Promise<TraceInfo[]> {
  const { live, token } = useOS.getState();
  if (live && token) return request("/traces");
  await delay(300);
  return MOCK_TRACES.map(({ spans, ...t }) => ({ ...t, span_count: spans?.length ?? 0 }));
}

export async function apiTrace(id: string): Promise<TraceInfo> {
  const { live, token } = useOS.getState();
  if (live && token) return request(`/traces/${id}`);
  await delay(200);
  const t = MOCK_TRACES.find((x) => x.id === id);
  if (!t) throw new Error("Trace not found");
  return t;
}

/* ── admin: AI model config + hot-swap ── */
export interface ModelConfig {
  active_provider: string;
  active_model: string | null;
  temperature: number;
  router_mode: string;
  openai_base_url: string;
  openai_key_set: boolean;
  vector_backend: string;
  /** Model choice is deployment-wide; only a platform owner may change it. */
  can_change_model?: boolean;
  openai_fallback_models?: string[];
}

const DEMO_CONFIG: ModelConfig = {
  active_provider: "mock", active_model: null, temperature: 0.3, router_mode: "auto",
  openai_base_url: "https://openrouter.ai/api/v1", openai_key_set: false, vector_backend: "in-memory",
};
let demoConfig: ModelConfig | null = null;

export async function apiModelConfig(): Promise<ModelConfig> {
  const { live, token } = useOS.getState();
  if (live && token) return request("/admin/config");
  await delay(200);
  return demoConfig ?? DEMO_CONFIG;
}

export async function apiSetModel(patch: {
  model?: string; base_url?: string; provider?: string; temperature?: number;
}): Promise<{ active_provider: string; active_model: string | null; temperature: number }> {
  const { live, token } = useOS.getState();
  if (live && token) return request("/admin/model", { method: "POST", body: JSON.stringify(patch) });
  await delay(300);
  const base = demoConfig ?? DEMO_CONFIG;
  demoConfig = {
    ...base,
    active_provider: patch.base_url?.includes("openrouter") ? "openrouter" : (patch.provider ?? base.active_provider),
    active_model: patch.model ?? base.active_model,
    temperature: patch.temperature ?? base.temperature,
    openai_base_url: patch.base_url ?? base.openai_base_url,
  };
  return { active_provider: demoConfig.active_provider, active_model: demoConfig.active_model, temperature: demoConfig.temperature };
}

export async function apiApproveRun(runId: string, approved: boolean): Promise<WorkflowRunInfo> {
  const { live, token } = useOS.getState();
  if (live && token) {
    const data = await request<Omit<WorkflowRunInfo, "log"> & { log: string }>(
      `/workflows/runs/${runId}/approve`, { method: "POST", body: JSON.stringify({ approved }) });
    return { ...data, log: JSON.parse(data.log || "[]") };
  }
  await delay(300);
  throw new Error("Approvals require the live backend");
}

/* ── report exports (PDF / DOCX artifacts from any agent answer) ── */
export async function apiExportReport(title: string, content: string, format: "pdf" | "docx" | "md"): Promise<void> {
  const { live, token } = useOS.getState();
  if (live && token) {
    const res = await fetch("/api/reports/export", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({ title, content, format }),
    });
    if (!res.ok) throw new Error((await res.text().catch(() => "")) || `HTTP ${res.status}`);
    const blob = await res.blob();
    const name = (res.headers.get("content-disposition")?.match(/filename="([^"]+)"/)?.[1])
      || `k-os-report.${format}`;
    triggerDownload(blob, name);
    return;
  }
  // demo mode: markdown download works entirely client-side
  triggerDownload(new Blob([content], { type: "text/markdown" }),
    `${title.replace(/[^a-z0-9]+/gi, "-").toLowerCase() || "k-os-report"}.md`);
}

function triggerDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

/* ── AI meeting assistant ── */
export async function apiMeeting(transcript: string, title: string, saveToKnowledge: boolean):
  Promise<{ minutes: string; doc_id: string | null }> {
  const { live, token } = useOS.getState();
  if (live && token) {
    return request("/agents/meeting", {
      method: "POST",
      body: JSON.stringify({ transcript, title, save_to_knowledge: saveToKnowledge }),
    });
  }
  await delay(900);
  return { minutes: mockMinutes(transcript), doc_id: null };
}

/* ── model arena (admin) ── */
export interface CompareResult { model: string; ms: number; answer: string; error: string | null }

export async function apiCompare(prompt: string, models: [string, string]):
  Promise<{ prompt: string; results: CompareResult[] }> {
  const { live, token } = useOS.getState();
  if (live && token) {
    return request("/admin/compare", { method: "POST", body: JSON.stringify({ prompt, models }) });
  }
  await delay(1100);
  return {
    prompt,
    results: models.map((m, i) => ({
      model: m, ms: 640 + i * 420 + Math.floor(Math.random() * 200),
      answer: `[${m}] ${mockChat(prompt).answer}`, error: null,
    })),
  };
}

/* ── document analyzers ── */
export interface AnalyzeCard {
  doc_id: string; title: string; kind: string; verdict: string; score: number;
  highlights: { label: string; value: string; status: "good" | "warn" | "bad" }[];
  summary: string; engine: string;
}

export async function apiAnalyze(docId: string, kind: string, docTitle: string): Promise<AnalyzeCard> {
  const { live, token } = useOS.getState();
  if (live && token) {
    try {
      return await request(`/documents/${docId}/analyze`, { method: "POST", body: JSON.stringify({ kind }) });
    } catch {
      /* doc not on the backend (demo row) → deterministic demo scorecard */
    }
  }
  await delay(800);
  return mockAnalyze(docId, kind, docTitle);
}

/* ── NL-to-BI dashboards ── */
export interface ChartSpec {
  question: string; sql: string; explanation?: string; warning?: string;
  type: "bar" | "line" | "pie" | "table"; x: string | null; series: string[];
  columns: string[]; rows: (string | number)[][]; data?: Record<string, string | number>[]; note?: string;
}
export interface SavedChartRow { id: string; question: string; sql: string; spec: ChartSpec; created_at: string }

export async function apiChart(question: string): Promise<ChartSpec> {
  const { live, token } = useOS.getState();
  if (live && token) {
    try { return await request("/dashboards/chart", { method: "POST", body: JSON.stringify({ question }) }); }
    catch { /* fall through to demo */ }
  }
  await delay(650);
  return mockChart(question);
}
let demoPins: SavedChartRow[] | null = null;
export async function apiListCharts(): Promise<SavedChartRow[]> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request("/dashboards"); } catch { /* demo */ } }
  await delay(150);
  return (demoPins ??= []);
}
export async function apiPinChart(spec: ChartSpec): Promise<string> {
  const { live, token } = useOS.getState();
  if (live && token) {
    try { return (await request<{ id: string }>("/dashboards", { method: "POST", body: JSON.stringify({ question: spec.question, sql: spec.sql, spec }) })).id; }
    catch { /* demo */ }
  }
  const id = `demo-${Date.now()}`;
  (demoPins ??= []).unshift({ id, question: spec.question, sql: spec.sql, spec, created_at: new Date().toISOString() });
  return id;
}
export async function apiUnpinChart(id: string): Promise<void> {
  const { live, token } = useOS.getState();
  if (live && token) { try { await request(`/dashboards/${id}`, { method: "DELETE" }); return; } catch { /* demo */ } }
  demoPins = (demoPins ?? []).filter((c) => c.id !== id);
}

/* ── Agent Studio ── */
export interface StudioAgent {
  id: string; slug: string; name: string; description: string;
  system_prompt: string; tools: string[]; hue: number; enabled: boolean; run_count: number;
}
export type StudioDraft = Omit<StudioAgent, "id" | "slug" | "run_count">;

let demoAgents: StudioAgent[] | null = null;
const seedDemoAgents = (): StudioAgent[] => (demoAgents ??= [
  { id: "demo-hr", slug: "studio_hr_helper", name: "HR Helper", description: "Answers HR & policy questions from the knowledge base",
    system_prompt: "You are a friendly HR assistant. Answer clearly and cite the relevant policy.", tools: ["rag"], hue: 150, enabled: true, run_count: 12 },
  { id: "demo-sales", slug: "studio_deal_coach", name: "Deal Coach", description: "Sales objection handling & pitch tips",
    system_prompt: "You are a sales coach. Give concise, actionable advice for the deal described.", tools: [], hue: 30, enabled: true, run_count: 5 },
]);

export async function apiStudioList(): Promise<StudioAgent[]> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request("/studio/agents"); } catch { /* demo */ } }
  await delay(200);
  return seedDemoAgents();
}
export async function apiStudioSave(draft: StudioDraft, id?: string): Promise<StudioAgent> {
  const { live, token } = useOS.getState();
  if (live && token) {
    try {
      return id
        ? await request(`/studio/agents/${id}`, { method: "PUT", body: JSON.stringify(draft) })
        : await request("/studio/agents", { method: "POST", body: JSON.stringify(draft) });
    } catch { /* demo */ }
  }
  await delay(250);
  const list = seedDemoAgents();
  if (id) {
    const i = list.findIndex((a) => a.id === id);
    if (i >= 0) list[i] = { ...list[i], ...draft };
    return list[i];
  }
  const created: StudioAgent = { ...draft, id: `demo-${Date.now()}`, slug: `studio_${draft.name.toLowerCase().replace(/[^a-z0-9]+/g, "_")}`, run_count: 0 };
  list.unshift(created);
  return created;
}
export async function apiStudioDelete(id: string): Promise<void> {
  const { live, token } = useOS.getState();
  if (live && token) { try { await request(`/studio/agents/${id}`, { method: "DELETE" }); return; } catch { /* demo */ } }
  demoAgents = (demoAgents ?? []).filter((a) => a.id !== id);
}
export async function apiStudioRun(id: string, input: string): Promise<{ answer: string; confidence: number }> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request(`/studio/agents/${id}/run`, { method: "POST", body: JSON.stringify({ input }) }); } catch { /* demo */ } }
  await delay(700);
  const a = seedDemoAgents().find((x) => x.id === id);
  return { answer: `**${a?.name ?? "Agent"}** (demo): ${mockChat(input).answer}`, confidence: 74 };
}

/* ── Connectors ── */
export interface ConnectorRow {
  id: string; provider: string; label: string; status: string; detail: string;
  synced_count: number; last_sync_at: string | null;
}
/* ── Admin: user management (hire teammates) ── */
export interface AdminUser {
  id: string; email: string; full_name: string;
  role: "admin" | "hr" | "manager" | "employee"; avatar_hue: number;
  is_active: boolean; created_at: string; last_login: string | null;
}
let demoAdminUsers: AdminUser[] | null = null;
const seedDemoAdminUsers = (): AdminUser[] => (demoAdminUsers ??= MOCK_USERS.map((u, i) => ({
  id: u.id, email: u.email, full_name: u.full_name, role: u.role, avatar_hue: u.avatar_hue,
  is_active: true, created_at: new Date(Date.now() - i * 864e5).toISOString(), last_login: null,
})));

export async function apiUsers(): Promise<AdminUser[]> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request("/users"); } catch { /* demo */ } }
  await delay(150);
  return seedDemoAdminUsers();
}
export async function apiCreateUser(body: { email: string; full_name: string; password: string; role: string }): Promise<AdminUser> {
  const { live, token } = useOS.getState();
  if (live && token) { return request("/users", { method: "POST", body: JSON.stringify(body) }); }
  await delay(300);
  const list = seedDemoAdminUsers();
  if (list.some((u) => u.email === body.email.toLowerCase())) throw new Error("A user with that email already exists");
  const u: AdminUser = { id: `demo-${Date.now()}`, email: body.email.toLowerCase(), full_name: body.full_name,
    role: body.role as AdminUser["role"], avatar_hue: Math.abs(body.email.length * 37) % 360, is_active: true,
    created_at: new Date().toISOString(), last_login: null };
  list.unshift(u);
  return u;
}
/** What removing a person would move or delete, asked before confirming. */
export interface RemovalPreview {
  allowed: boolean;
  reason: string;
  counts: {
    documents?: number; automations?: number; agents?: number;
    tasks?: number; assigned_tasks?: number; conversations?: number; connectors?: number;
  };
}

export async function apiRemovalPreview(id: string): Promise<RemovalPreview> {
  return request<RemovalPreview>(`/users/${id}/removal-preview`);
}

/** Permanently remove someone. Their work transfers to the caller; their chat
 *  history, memories and personal account connections are deleted. */
export async function apiRemoveUser(id: string) {
  return request<{ removed: string; full_name: string; reassigned: Record<string, number> }>(
    `/users/${id}`, { method: "DELETE" });
}

export async function apiUpdateUser(id: string, patch: { role?: string; is_active?: boolean; full_name?: string }): Promise<AdminUser> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request(`/users/${id}`, { method: "PATCH", body: JSON.stringify(patch) }); } catch { /* demo */ } }
  await delay(150);
  const list = seedDemoAdminUsers(); const i = list.findIndex((u) => u.id === id);
  if (i >= 0) list[i] = { ...list[i], ...patch } as AdminUser;
  return list[i];
}

/* ── Tasks (kanban) ── */
export interface TaskRow { id: string; title: string; status: "todo" | "doing" | "done"; source: string; assignee_id: string | null; assignee: string | null; created_at: string;
  /** YYYY-MM-DD, or null for no due date. */
  due_date?: string | null }
let demoTasks: TaskRow[] | null = null;
const seedDemoTasks = (): TaskRow[] => (demoTasks ??= [
  { id: "dt1", title: "Update the security policy by Friday", status: "todo", source: "meeting", assignee_id: null, assignee: null, created_at: new Date().toISOString() },
  { id: "dt2", title: "Prepare the demo environment", status: "doing", source: "meeting", assignee_id: null, assignee: "Team Manager", created_at: new Date().toISOString() },
  { id: "dt3", title: "Review Q3 revenue report", status: "done", source: "manual", assignee_id: null, assignee: null, created_at: new Date().toISOString() },
]);
export async function apiTasks(): Promise<TaskRow[]> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request("/tasks"); } catch { /* demo */ } }
  await delay(150);
  return seedDemoTasks();
}
export async function apiTaskCreate(title: string, due_date: string | null = null): Promise<TaskRow> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request("/tasks", { method: "POST", body: JSON.stringify({ title, due_date }) }); } catch { /* demo */ } }
  const t: TaskRow = { id: `d-${Date.now()}`, title, status: "todo", source: "manual", assignee_id: null, assignee: null, created_at: new Date().toISOString(), due_date };
  seedDemoTasks().unshift(t);
  return t;
}
export async function apiTaskPatch(id: string, patch: Partial<Pick<TaskRow, "status" | "assignee_id" | "title" | "due_date">>): Promise<TaskRow> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request(`/tasks/${id}`, { method: "PATCH", body: JSON.stringify(patch) }); } catch { /* demo */ } }
  const list = seedDemoTasks(); const i = list.findIndex((x) => x.id === id);
  if (i >= 0) list[i] = { ...list[i], ...patch } as TaskRow;
  return list[i];
}
export async function apiTaskDelete(id: string): Promise<void> {
  const { live, token } = useOS.getState();
  if (live && token) { try { await request(`/tasks/${id}`, { method: "DELETE" }); return; } catch { /* demo */ } }
  demoTasks = seedDemoTasks().filter((x) => x.id !== id);
}

/* ── Global search ── */
export interface SearchResults {
  query: string;
  documents: { id: string; title: string; doc_type: string; status: string }[];
  passages: { doc_id: string; title: string; section: string; text: string; score: number }[];
  entities: { id: string; name: string; type: string; mentions: number }[];
  tables: { name: string; source: string; rows: number }[];
  messages: { conversation: string; role: string; snippet: string; at: string }[];
}
export async function apiSearch(q: string): Promise<SearchResults> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request(`/search?q=${encodeURIComponent(q)}`); } catch { /* demo */ } }
  await delay(300);
  const ql = q.toLowerCase();
  const docs = DOCS.filter((d) => d.title.toLowerCase().includes(ql));
  return {
    query: q,
    documents: docs.slice(0, 6).map((d) => ({ id: d.id, title: d.title, doc_type: d.doc_type, status: d.status })),
    passages: docs.slice(0, 3).map((d) => ({ doc_id: d.id, title: d.title, section: "§1", text: `Demo passage matching “${q}” inside ${d.title}…`, score: 0.82 })),
    entities: ql.length > 2 ? [{ id: "e1", name: q[0].toUpperCase() + q.slice(1), type: "concept", mentions: 4 }] : [],
    tables: /sales|revenue|table/.test(ql) ? [{ name: "dt_regional_sales_1", source: "Regional Sales.csv", rows: 4 }] : [],
    messages: [],
  };
}

/* ── Compliance ── */
export async function apiExportMyData(): Promise<void> {
  const { live, token, user } = useOS.getState();
  let data: unknown;
  if (live && token) data = await request("/me/export");
  else { await delay(300); data = { user, note: "Demo-mode export — connect the backend for your real data." }; }
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `k-os-export-${new Date().toISOString().slice(0, 10)}.json`;
  a.click();
  URL.revokeObjectURL(a.href);
}
/* ── Backups (platform owner) ── */
export interface BackupItem { name: string; size: number; created_at: string | null }
export const apiListBackups = () =>
  request<{ status: { last_at: string | null; last_ok: boolean | null; detail: string; remote: boolean }; backups: BackupItem[] }>("/admin/backups");
export const apiBackupNow = () =>
  request<{ ok: boolean; name: string; size: number; rows: number; tables: number }>("/admin/backups", { method: "POST" });
/** Download through the API (it needs the bearer token, so not a plain link). */
export async function apiDownloadBackup(name: string): Promise<void> {
  const { token } = useOS.getState();
  const res = await fetch(`/api/admin/backups/${encodeURIComponent(name)}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) throw new Error(`Download failed (HTTP ${res.status})`);
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  URL.revokeObjectURL(a.href);
}

export async function apiDeleteMyData(): Promise<{ removed: Record<string, number> }> {
  const { live, token } = useOS.getState();
  if (live && token) return request("/me/data", { method: "DELETE" });
  await delay(300);
  return { removed: { conversations: 0 } };
}

/* ── Metering + RAG eval ── */
export interface AiUsage { window_days: number; note: string; by_user: { user: string; requests: number; tokens: number; est_cost: number }[]; by_model: { model: string; requests: number; tokens: number; est_cost: number }[] }
export async function apiAiUsage(): Promise<AiUsage> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request("/analytics/ai-usage"); } catch { /* demo */ } }
  await delay(200);
  return { window_days: 30, note: "demo data", by_user: [
    { user: "System Administrator", requests: 42, tokens: 61200, est_cost: 0.0122 },
    { user: "Team Manager", requests: 18, tokens: 24400, est_cost: 0.0049 },
    { user: "Dev Sharma", requests: 9, tokens: 8100, est_cost: 0.0016 },
  ], by_model: [{ model: "meta-llama/llama-3.3-70b-instruct", requests: 69, tokens: 93700, est_cost: 0.0187 }] };
}
export async function apiRagEval(): Promise<{ queries: number; hit_rate: number | null; mrr: number | null; note: string }> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request("/analytics/rag-eval"); } catch { /* demo */ } }
  await delay(250);
  return { queries: 6, hit_rate: 0.83, mrr: 0.78, note: "demo numbers — hit-rate@3 and MRR over the built-in eval set" };
}

export async function apiConnectorConfig(): Promise<{ google_client_id: string }> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request("/connectors/config"); } catch { /* demo */ } }
  return { google_client_id: "" };
}
let demoConnectors: ConnectorRow[] | null = null;
export async function apiConnectors(): Promise<ConnectorRow[]> {
  const { live, token } = useOS.getState();
  if (live && token) { try { return await request("/connectors"); } catch { /* demo */ } }
  await delay(150);
  return (demoConnectors ??= []);
}
export async function apiSyncConnector(provider: string, tokenStr = ""): Promise<ConnectorRow & { ingested: number }> {
  const { live, token } = useOS.getState();
  if (live && token) {
    return request("/connectors/sync", { method: "POST", body: JSON.stringify({ provider, token: tokenStr }) });
  }
  await delay(1100);
  if (provider !== "sample") throw new Error("Live backend required to connect real Google accounts.");
  const row: ConnectorRow & { ingested: number } = {
    id: "demo-sample", provider: "sample", label: "Sample Workspace", status: "connected",
    detail: "Ingested 5 item(s).", synced_count: 5, last_sync_at: new Date().toISOString(), ingested: 5,
  };
  demoConnectors = [row, ...(demoConnectors ?? []).filter((c) => c.provider !== "sample")];
  return row;
}

/* ── Workspaces (multi-tenant admin) ─────────────────────────────────── */
export interface Workspace {
  id: string; name: string; slug: string; plan: string;
  status: "active" | "suspended"; created_at: string;
  stats?: { users: number; documents: number; conversations: number; messages: number; tasks: number; workflows: number; agent_runs: number };
}

/** Platform owner: every workspace on this deployment. 403 for everyone else. */
export async function apiWorkspaces(): Promise<Workspace[]> {
  return request<Workspace[]>("/orgs");
}

/** Platform owner: suspend (lock out, keep data) or reactivate a workspace. */
export async function apiSetWorkspaceStatus(id: string, status: "active" | "suspended"): Promise<Workspace> {
  return request<Workspace>(`/orgs/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
}

/** Platform owner: permanently delete a workspace. `confirm` must equal its name. */
export async function apiDeleteWorkspace(id: string, confirm: string) {
  return request<{ deleted: string; rows: Record<string, number> }>(`/orgs/${id}`, {
    method: "DELETE", body: JSON.stringify({ confirm }),
  });
}

/** Company admin: permanently delete OUR OWN workspace. `confirm` must equal its name. */
export async function apiDeleteOwnWorkspace(confirm: string) {
  return request<{ deleted: string; rows: Record<string, number> }>("/orgs/self/workspace", {
    method: "DELETE", body: JSON.stringify({ confirm }),
  });
}

/* ── Documents (real uploads) ─────────────────────────────────────────
   The Knowledge app used to simulate uploads against mock data. These
   talk to the real ingestion pipeline, with a demo-mode fallback so the
   app still works with no backend. */
export const UPLOAD_ACCEPT = ".pdf,.docx,.pptx,.xlsx,.csv,.txt,.md,.png,.jpg,.jpeg";
const ALLOWED_EXT = UPLOAD_ACCEPT.split(",");

export function isSupportedFile(name: string): boolean {
  const dot = name.lastIndexOf(".");
  return dot > -1 && ALLOWED_EXT.includes(name.slice(dot).toLowerCase());
}

interface ApiDoc {
  id: string; title: string; filename: string; doc_type: string; status: string;
  chunk_count: number; size_bytes: number; created_at: string; tags?: string;
}

function toDoc(d: ApiDoc): Doc {
  return {
    id: d.id, title: d.title, filename: d.filename,
    doc_type: (d.doc_type || "txt") as Doc["doc_type"],
    status: (d.status || "queued") as Doc["status"],
    chunk_count: d.chunk_count ?? 0,
    size_bytes: d.size_bytes ?? 0,
    created_at: (d.created_at || "").slice(0, 10),
    owner: "You",
    tags: (d.tags || "").split(",").map((t) => t.trim()).filter(Boolean),
  };
}

/** This workspace's documents. Falls back to the demo corpus offline. */
export async function apiDocuments(): Promise<Doc[]> {
  if (!useOS.getState().live) { await delay(300); return DOCS; }
  const rows = await request<ApiDoc[]>("/documents");
  return rows.map(toDoc);
}

/** Upload one file into the RAG pipeline. `onProgress` gets 0–100. */
export async function apiUploadDocument(file: File, onProgress?: (pct: number) => void): Promise<Doc> {
  if (!isSupportedFile(file.name)) {
    throw new Error(`“${file.name}” isn’t a supported type. Allowed: ${UPLOAD_ACCEPT.replace(/\./g, "")}`);
  }
  if (!useOS.getState().live) {
    // demo mode: fake the pipeline so the UI is never a dead end
    for (let p = 10; p <= 100; p += 30) { await delay(180); onProgress?.(p); }
    const ext = file.name.slice(file.name.lastIndexOf(".") + 1).toLowerCase();
    return {
      id: `up-${Date.now()}`, title: file.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " "),
      filename: file.name, doc_type: (ext === "jpg" || ext === "jpeg" || ext === "png" ? "image" : ext) as Doc["doc_type"],
      status: "processing", chunk_count: 0, size_bytes: file.size,
      created_at: new Date().toISOString().slice(0, 10), owner: "You", tags: ["new"],
    };
  }

  // A busy server (503 with Retry-After: every database connection in use
  // during a burst of uploads) is asked again instead of failing the file.
  for (let attempt = 0; ; attempt++) {
    try {
      return await sendUpload(file, onProgress);
    } catch (e) {
      const wait = e instanceof UploadBusy && attempt < 2 ? e.retryAfterMs : 0;
      if (!wait) throw e instanceof UploadBusy ? new Error(e.message) : e;
      await delay(wait);
    }
  }
}

class UploadBusy extends Error {
  constructor(message: string, readonly retryAfterMs: number) { super(message); }
}

function sendUpload(file: File, onProgress?: (pct: number) => void): Promise<Doc> {
  const form = new FormData();
  form.append("file", file);
  const { token } = useOS.getState();

  // XHR (not fetch) so we can report real upload progress on big files.
  return new Promise<Doc>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/documents/upload");
    if (token) xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress?.(Math.round((e.loaded / e.total) * 100));
    };
    xhr.onload = () => {
      if (xhr.status === 503) {
        const secs = Number(xhr.getResponseHeader("Retry-After")) || 3;
        reject(new UploadBusy("The server is busy. Please try again in a moment.", Math.min(secs, 10) * 1000));
        return;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(100);
        try { resolve(toDoc(JSON.parse(xhr.responseText))); }
        catch { reject(new Error("Upload succeeded but the response was unreadable")); }
      } else {
        let msg = `Upload failed (${xhr.status})`;
        try { const j = JSON.parse(xhr.responseText); if (j.detail) msg = typeof j.detail === "string" ? j.detail : msg; } catch { /* keep default */ }
        reject(new Error(msg));
      }
    };
    xhr.onerror = () => { demoteToDemo(); reject(new Error("Network error — switched to demo mode")); };
    xhr.send(form);
  });
}

export async function apiDeleteDocument(id: string): Promise<void> {
  if (!useOS.getState().live) { await delay(250); return; }
  await request<void>(`/documents/${id}`, { method: "DELETE" });
}

/* ── Industry personalisation ─────────────────────────────────────────
   Asked once, right after a company signs up: the answer configures the
   workspace with specialist agents and an intake automation. */
export interface Industry {
  id: string; name: string; tagline: string; icon: string; hue: number; value: string;
  agents: { name: string; description: string }[];
  prompts: string[]; workflow: string; analyzer: string;
}

export async function apiIndustries(): Promise<Industry[]> {
  return request<Industry[]>("/orgs/industries");
}

/** What the workspace actually gained — the reveal screen reads this. */
export interface IndustryResult {
  industry: string; name: string; hue: number; value: string;
  agents_created: string[]; workflows_created: string[];
  documents_created: string[]; tasks_created: string[];
  prompts: string[]; analyzer: string; compliance_note: string;
}

export async function apiSetIndustry(industry: string, withSamples = true) {
  return request<IndustryResult>("/orgs/self/industry", {
    method: "POST", body: JSON.stringify({ industry, with_samples: withSamples }),
  });
}

/** Drop the starter corpus once the customer has their own documents. */
export async function apiClearSamples() {
  return request<{ removed: number }>("/orgs/self/industry/samples", { method: "DELETE" });
}

/* ── Plans ─────────────────────────────────────────────────────────────
   The limits are enforced on the server; these calls are what lets the
   interface show the ceiling coming rather than only announce it. */
export interface PlanRow {
  id: string; name: string; price_month: number; blurb: string; highlights: string[];
  current: boolean; documents: number; custom_agents: number; seats: number;
  automations: number; connectors: boolean; video: boolean;
  audit_export: boolean; ai_daily_tokens: number;
}

export interface UsageRow {
  key: string; label: string; used: number; limit: number; unlimited: boolean;
}

export interface Billing {
  plan: { id: string; name: string; price_month: number; blurb: string; highlights: string[] };
  usage: UsageRow[];
  features: Record<string, number | boolean>;
  plans: PlanRow[];
}

export async function apiBilling(): Promise<Billing> {
  return request<Billing>("/orgs/self/billing");
}

export async function apiChangePlan(plan: string): Promise<Billing & { previous: string }> {
  return request<Billing & { previous: string }>("/orgs/self/billing/plan", {
    method: "POST", body: JSON.stringify({ plan }),
  });
}

/* ── Email ownership ───────────────────────────────────────────────────
   Anyone can type an address; these prove they can receive at it. Google
   asserts it outright; otherwise a six-digit code is emailed. */
interface AuthResponse {
  token: { access_token: string }; user: SessionUser;
  org?: { name: string; industry?: string };
  is_platform_owner?: boolean; email_verified?: boolean; verification_sent?: boolean;
  demo?: boolean; demo_expires_in?: number | null;
}

function toSession(data: AuthResponse, fallbackOrg = ""): Session {
  return {
    user: data.user, token: data.token.access_token, live: true,
    orgName: data.org?.name ?? fallbackOrg, isOwner: !!data.is_platform_owner,
    industry: data.org?.industry ?? "",
    emailVerified: data.email_verified !== false,
    verificationSent: !!data.verification_sent,
    demo: !!data.demo,
    demoExpiresIn: data.demo_expires_in ?? null,
  };
}

/** Start a private throwaway workspace — no password, no signup. Everything in
 *  it is real; it is deleted when it expires, and reloading starts a new one. */
export async function apiStartDemo(): Promise<Session> {
  const data = await request<AuthResponse>("/auth/demo", { method: "POST" });
  return toSession(data, "Demo Workspace");
}

/** Sign in — or create a workspace — with a Google account. */
export async function apiGoogleAuth(credential: string, companyName?: string): Promise<Session> {
  const data = await request<AuthResponse>("/auth/google", {
    method: "POST",
    body: JSON.stringify({ credential, company_name: companyName || null }),
  });
  return toSession(data, companyName);
}

/** Submit the emailed code. */
export async function apiVerifyEmail(email: string, code: string): Promise<Session> {
  const data = await request<AuthResponse>("/auth/verify", {
    method: "POST", body: JSON.stringify({ email, code }),
  });
  return toSession(data);
}

export async function apiResendCode(email: string) {
  return request<{ ok: boolean; detail: string }>("/auth/verify/resend", {
    method: "POST", body: JSON.stringify({ email }),
  });
}

/** Is Google sign-in configured on this deployment? */
export interface AuthConfig {
  google_client_id: string;
  email_verification?: boolean;
  demo_sandbox?: boolean;
  /** "email": a code can be emailed. "admin": the workspace admin issues one. */
  password_reset?: "email" | "admin";
}

/** Ask for a reset code by email. The reply never says whether the address exists. */
export async function apiForgotPassword(email: string) {
  return request<{ ok: boolean; detail: string }>("/auth/password/forgot", {
    method: "POST", body: JSON.stringify({ email }),
  });
}

/** Redeem an emailed or admin-issued code; signs in on success. */
export async function apiResetPassword(email: string, code: string, new_password: string): Promise<Session> {
  const data = await request<AuthResponse>("/auth/password/reset", {
    method: "POST", body: JSON.stringify({ email, code, new_password }),
  });
  return toSession(data);
}

/** Change your own password; returns a fresh token (other sessions end). */
export async function apiChangePassword(current_password: string, new_password: string) {
  return request<{ detail: string; token: { access_token: string } }>("/me/password", {
    method: "POST", body: JSON.stringify({ current_password, new_password }),
  });
}

/** Admin/HR: a one-time code for a locked-out teammate (shown once, 24 h). */
export async function apiIssueResetCode(userId: string) {
  return request<{ code: string; email: string; expires_in_hours: number; instructions: string }>(
    `/users/${userId}/reset-code`, { method: "POST" });
}

export async function apiAuthConfig(): Promise<AuthConfig> {
  try {
    // /auth/config, not /connectors/config — the latter needs a bearer token,
    // and this runs on the screen you see before you have one.
    return await request<AuthConfig>("/auth/config");
  } catch {
    return { google_client_id: "", demo_sandbox: false };
  }
}

// ── Code app: projects, files, versions ───────────────────────────────
import type { CodeFile, CodeProject, FileVersionInfo } from "../types";

export const apiProjects = () => request<CodeProject[]>("/projects");

export const apiCreateProject = (name: string, description = "", language = "python") =>
  request<CodeProject>("/projects", {
    method: "POST", body: JSON.stringify({ name, description, language }),
  });

export const apiDeleteProject = (id: string) =>
  request<void>(`/projects/${id}`, { method: "DELETE" });

export const apiProjectFiles = (projectId: string) =>
  request<CodeFile[]>(`/projects/${projectId}/files`);

export const apiCreateFile = (projectId: string, path: string, content = "") =>
  request<CodeFile>(`/projects/${projectId}/files`, {
    method: "POST", body: JSON.stringify({ path, content }),
  });

export const apiReadFile = (fileId: string) =>
  request<CodeFile>(`/projects/files/${fileId}`);

export interface ImportResult {
  project: CodeProject;
  imported: number;
  skipped: { path: string; reason: string }[];
  skipped_total: number;
}

/** Import a set of files in one call. Omit `projectId` to create a new project. */
export const apiImportFiles = (
  files: { path: string; content: string }[],
  opts: { projectId?: string; name?: string } = {},
) =>
  request<ImportResult>("/projects/import", {
    method: "POST",
    body: JSON.stringify({ files, project_id: opts.projectId ?? null, name: opts.name ?? "" }),
  });

export const apiSaveFile = (fileId: string, content: string, note = "") =>
  request<CodeFile>(`/projects/files/${fileId}`, {
    method: "PUT", body: JSON.stringify({ content, note }),
  });

export const apiDeleteFile = (fileId: string) =>
  request<void>(`/projects/files/${fileId}`, { method: "DELETE" });

export const apiFileVersions = (fileId: string) =>
  request<FileVersionInfo[]>(`/projects/files/${fileId}/versions`);

export const apiRestoreVersion = (fileId: string, versionId: string) =>
  request<CodeFile>(`/projects/files/${fileId}/restore/${versionId}`, { method: "POST" });

// ── Version control ───────────────────────────────────────────────────
import type { GitBranch, GitCommit, GitDiffFile, GitStatus } from "../types";

export const apiGitStatus = (projectId: string, branch = "main") =>
  request<GitStatus>(`/projects/${projectId}/status?branch=${encodeURIComponent(branch)}`);

export const apiGitCommit = (projectId: string, message: string, branch = "main") =>
  request<GitCommit>(`/projects/${projectId}/commits`, {
    method: "POST", body: JSON.stringify({ message, branch }),
  });

export const apiGitHistory = (projectId: string, branch?: string) =>
  request<GitCommit[]>(`/projects/${projectId}/commits${branch ? `?branch=${encodeURIComponent(branch)}` : ""}`);

export const apiGitCommitDetail = (projectId: string, commitId: string) =>
  request<GitCommit & { diff: GitDiffFile[] }>(`/projects/${projectId}/commits/${commitId}`);

export const apiGitWorkingDiff = (projectId: string, branch = "main") =>
  request<{ kind: string; files: GitDiffFile[] }>(
    `/projects/${projectId}/diff?branch=${encodeURIComponent(branch)}`);

export const apiGitCheckout = (projectId: string, commitId: string) =>
  request<{ restored: string; files: number; rescued_to: string | null }>(
    `/projects/${projectId}/checkout/${commitId}`, { method: "POST" });

export const apiGitBranches = (projectId: string) =>
  request<GitBranch[]>(`/projects/${projectId}/branches`);

export const apiGitCreateBranch = (projectId: string, name: string, from_branch = "main") =>
  request<GitCommit>(`/projects/${projectId}/branches`, {
    method: "POST", body: JSON.stringify({ name, from_branch }),
  });

/** Which apps this workspace's field should surface, in order. */
export const apiWorkspaceApps = () =>
  request<{ industry: string; apps: string[] }>("/orgs/self/apps");

/** Ask the coding assistant about a file, or the selected lines. */
export const apiCodeAssist = (
  fileId: string,
  action: "explain" | "fix" | "test" | "document" | "refactor",
  selection = "",
  question = "",
) =>
  request<{ action: string; path: string; answer: string; degraded?: boolean }>(
    `/projects/files/${fileId}/assist`,
    { method: "POST", body: JSON.stringify({ action, selection, question }) },
  );


/* ══ Dec 2026 productivity features ══════════════════════════════════════ */
function needLive(): void {
  if (!useOS.getState().live) throw new Error("Sign in to a live workspace to use this.");
}

/* ── Notifications ── */
export interface Prefs { digest_enabled: boolean; reminders_enabled: boolean; email_available: boolean; last_digest_at: string | null }
export const apiPrefs = () => request<Prefs>("/me/preferences");
export const apiSetPrefs = (p: Partial<Pick<Prefs, "digest_enabled" | "reminders_enabled">>) =>
  request<Prefs>("/me/preferences", { method: "PUT", body: JSON.stringify(p) });
export interface DigestPreview { subject: string; text: string; empty: boolean; due: number; open_tasks: number; new_documents: number; closed_tasks: number; sent: boolean }
export const apiDigestPreview = (send = false) =>
  request<DigestPreview>(`/me/digest/preview${send ? "?send=true" : ""}`, { method: "POST" });

/* ── Notes ── */
export interface NoteRow { id: string; title: string; body: string; source_url: string; pinned: boolean; shared: boolean; document_id: string | null; created_at: string; updated_at: string }
export async function apiNotes(q = ""): Promise<NoteRow[]> { needLive(); return request(`/notes${q ? `?q=${encodeURIComponent(q)}` : ""}`); }
export async function apiNoteCreate(n: { title: string; body: string; shared?: boolean }): Promise<NoteRow> {
  needLive(); return request("/notes", { method: "POST", body: JSON.stringify(n) });
}
export const apiNotePatch = (id: string, patch: Partial<Pick<NoteRow, "title" | "body" | "pinned" | "shared">>) =>
  request<NoteRow>(`/notes/${id}`, { method: "PATCH", body: JSON.stringify(patch) });
export const apiNoteDelete = (id: string) => request<void>(`/notes/${id}`, { method: "DELETE" });
export async function apiNoteClip(url: string): Promise<NoteRow> {
  needLive(); return request("/notes/clip", { method: "POST", body: JSON.stringify({ url }) });
}

/* ── News feeds ── */
export interface FeedRow { id: string; url: string; title: string; item_count: number; last_fetched_at: string | null; last_error: string }
export async function apiFeeds(): Promise<FeedRow[]> { needLive(); return request("/feeds"); }
export const apiFeedAdd = (url: string) => request<FeedRow>("/feeds", { method: "POST", body: JSON.stringify({ url }) });
export const apiFeedSync = (id: string) => request<FeedRow>(`/feeds/${id}/sync`, { method: "POST" });
export const apiFeedRemove = (id: string) => request<void>(`/feeds/${id}`, { method: "DELETE" });

/* ── Learn ── */
export interface QuizQ { question: string; options: string[]; answer_index: number; explanation: string }
export interface Quiz { document_id: string; title: string; engine: "ai" | "rules"; questions: QuizQ[] }
export interface Cards { document_id: string; title: string; engine: "ai" | "rules"; cards: { front: string; back: string }[] }
export interface Attempt { id: string; document_id: string; document_title: string; kind: string; score: number; total: number; created_at: string }
export async function apiMakeQuiz(document_id: string, count = 5): Promise<Quiz> {
  needLive(); return request("/learn/quiz", { method: "POST", body: JSON.stringify({ document_id, count }) });
}
export async function apiMakeCards(document_id: string, count = 8): Promise<Cards> {
  needLive(); return request("/learn/flashcards", { method: "POST", body: JSON.stringify({ document_id, count }) });
}
export const apiRecordAttempt = (a: { document_id: string; kind: "quiz" | "flashcards"; score: number; total: number }) =>
  request<{ id: string }>("/learn/attempts", { method: "POST", body: JSON.stringify(a) });
export async function apiAttempts(): Promise<Attempt[]> { needLive(); return request("/learn/attempts"); }

/* ── Write ── */
export interface WritingMark { start: number; end: number; words: number; grade: number; level: "ok" | "hard" | "very_hard" }
export interface WritingIssue { start: number; end: number; kind: "passive" | "adverb" | "phrase"; text: string; suggestion: string }
export interface WritingReport {
  grade: number; reading_ease: number; label: "Good" | "OK" | "Hard"; words: number; sentences: number; reading_time_s: number;
  counts: { hard: number; very_hard: number; passive: number; adverb: number; phrase: number };
  sentence_marks: WritingMark[]; issues: WritingIssue[];
}
export async function apiAnalyzeWriting(text: string): Promise<WritingReport> {
  needLive(); return request("/writing/analyze", { method: "POST", body: JSON.stringify({ text }) });
}
export async function apiRewrite(text: string): Promise<{ text: string; engine: "ai" | "rules"; analysis: WritingReport }> {
  needLive(); return request("/writing/rewrite", { method: "POST", body: JSON.stringify({ text }) });
}

/* ── Mind map ── */
export interface MindNode { topic: string; children?: MindNode[] }
export async function apiMindMap(docId: string): Promise<{ doc_id: string; title: string; engine: "ai" | "rules"; root: MindNode }> {
  needLive(); return request(`/documents/${docId}/mindmap`);
}

/* ── Webhook trigger ── */
export const apiHookStatus = (wfId: string) =>
  request<{ exists: boolean; call_count?: number; created_at?: string; last_used_at?: string | null }>(`/workflows/${wfId}/hook`);
export const apiHookCreate = (wfId: string) =>
  request<{ url: string; example: string }>(`/workflows/${wfId}/hook`, { method: "POST" });
export const apiHookDelete = (wfId: string) => request<void>(`/workflows/${wfId}/hook`, { method: "DELETE" });
