/* Marketing landing page — shown before the OS boots.
   Premium-SaaS look: animated aurora hero, feature grid, tech stack,
   live architecture diagram, footer. "Get Started" boots the OS. */
import {
  Activity, ArrowRight, BarChart3, Bot, BookOpen, Briefcase, Building2, Cloud, Code2, Copy, Cpu, Database,
  Download, FileText, FolderSearch, Github, Image as ImageIcon, Landmark, LayoutDashboard, Mail, Mic,
  Loader2, Minus, Moon, PlayCircle, Share2, ShieldCheck, Sparkles, Square, Sun, Table2, TrendingUp, UserCog,
  Users, Video, Wand2, Workflow, X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { apiStartDemo } from "../lib/api";
import { readSession } from "../lib/session";
import { useOS } from "../store";
import InstallButton from "./InstallButton";
import Mark from "./Mark";

const GITHUB_URL = "https://github.com/darshan-dalvi-AI/K-OS";
const DOCS_ANCHOR = "#architecture";
const CONTACT_EMAIL = "darshanydalvi2005@gmail.com";

const FEATURES = [
  { Icon: Building2, hue: 265, title: "Multi-Tenant SaaS", text: "Every company signs up and gets its own isolated workspace — separate users, documents, chats and data. Isolation is enforced in the data layer itself, so one customer can never see another\u2019s information. One deployment serves them all." },
  { Icon: Download, hue: 200, title: "Installable App", text: "Install K-OS on Windows, macOS, Android or iOS and it opens like a native app \u2014 no browser tab, straight to sign-in, with an offline shell." },
  { Icon: FolderSearch, hue: 155, title: "Hybrid Multimodal RAG", text: "BM25 + dense vectors fused with RRF. PDFs, Office docs, spreadsheets, images — cited answers with confidence scores." },
  { Icon: Bot, hue: 265, title: "Multi-Agent AI", text: "9 specialist agents behind a graph orchestrator: an LLM router fans independent tasks out in parallel, and checkpointed state lets interrupted runs resume mid-graph." },
  { Icon: Table2, hue: 15, title: "Structured Table → SQL", text: "Complex, nested tables in PDFs, Word files and spreadsheets become real SQL tables at ingest — the SQL agent queries structured data directly, bypassing text chunking." },
  { Icon: ImageIcon, hue: 30, title: "Vision AI", text: "OCR plus VLM captioning at ingest: charts, scans, and screenshots become searchable, answerable knowledge." },
  { Icon: Mic, hue: 330, title: "Voice Assistant", text: "Speak questions, hear answers. Web Speech in, speech synthesis out — hands-free enterprise Q&A." },
  { Icon: Sparkles, hue: 200, title: "Enterprise Search", text: "One query across policies, financials, manuals, contracts — grounded strictly in authorized company knowledge." },
  { Icon: Database, hue: 130, title: "SQL Assistant", text: "Natural language to safe, read-only SQL with self-correcting retries, a live schema explorer, and direct queries over tables extracted from your documents." },
  { Icon: Cpu, hue: 285, title: "Any Model, One Key", text: "GPT, Claude, Gemini, DeepSeek, Qwen, Llama and Phi through a single OpenRouter key — switch live in Settings, or run fully local with Ollama." },
  { Icon: BarChart3, hue: 38, title: "Analytics", text: "Usage KPIs, adoption trends, agent workloads — dashboards that narrate their own insights." },
  { Icon: FileText, hue: 210, title: "Report Generator", text: "Executive summaries and structured business reports assembled from cited sources." },
  { Icon: ShieldCheck, hue: 358, title: "Security & PII Audit", text: "Sensitive entities — people, emails, phone numbers — are classified at ingest; every agent access is flagged to the append-only audit log and the live security feed." },
  { Icon: Share2, hue: 175, title: "Knowledge Graph", text: "Entities and relationships extracted automatically at ingest — explore the constellation, ask how things connect." },
  { Icon: Workflow, hue: 95, title: "Automations + MCP", text: "Drag-and-drop workflows with human-in-the-loop approval nodes, upload triggers, and MCP tools for AI interoperability." },
  { Icon: Cloud, hue: 175, title: "Connectors", text: "Pull Gmail, Google Drive and more into the same RAG pipeline as uploads — searchable, cited, entity-linked. Sample workspace works with zero setup." },
  { Icon: Wand2, hue: 285, title: "Agent Studio", text: "Compose custom AI agents with no code — a system prompt plus knowledge-base and web-search tools. They appear in Chat's route picker instantly." },
  { Icon: LayoutDashboard, hue: 260, title: "NL-to-BI Dashboards", text: "Describe a chart in plain English; the SQL agent writes the query and it renders as a bar, line or pie chart you can pin to a dashboard." },
  { Icon: Video, hue: 340, title: "AI Video Calls", text: "Built-in WebRTC mesh calls with live captions, virtual backgrounds, screen share, and Minutes-of-Meeting generated live or on hang-up." },
  { Icon: Code2, hue: 190, title: "Collaborative Code Editor", text: "A real editor inside the OS: several people type in the same file at once over a CRDT, with commits, branches and diffs, an AI assistant that works on your selection, and a Run button that executes Python and JavaScript in a sandboxed frame in your own browser — never on the server." },
];

/* Target market: mid-size, document-heavy teams (50–500 people) —
   enterprise knowledge problems without enterprise budgets. */
const VERTICALS = [
  { Icon: Briefcase, hue: 200, title: "IT services & consultancies", text: "Client docs, runbooks and policies become one cited brain. Chat answers from them, the Code app lets the delivery team pair on the same file with version control and an AI assistant, and Traces proves exactly what ran for every request." },
  { Icon: Users, hue: 150, title: "HR & staffing teams", text: "Leave policies and handbooks answered with citations instead of email chains. The Resume analyzer scores candidates, and every access to personal data is flagged in the audit log." },
  { Icon: Landmark, hue: 38, title: "Finance & accounting firms", text: "Invoices and contracts get instant scorecards, tables inside documents become real SQL, and “revenue by region as a bar chart” is a sentence, not a BI ticket." },
  { Icon: TrendingUp, hue: 340, title: "Sales & operations teams", text: "Spreadsheets turn into NL-to-BI dashboards, meetings end with auto-generated minutes, and upload-triggered workflows handle the busywork." },
];

const ROLES = [
  { Icon: Bot, hue: 200, title: "Employees", text: "Ask cited questions instead of pinging seniors — by text or voice — and export any answer as PDF or DOCX." },
  { Icon: BarChart3, hue: 260, title: "Managers", text: "Pin live dashboards, run meetings with automatic minutes, review analytics, and approve high-stakes workflow steps." },
  { Icon: UserCog, hue: 330, title: "HR", text: "Hire and manage staff from a scoped people-operations console \u2014 create accounts and set roles, without access to model keys or system configuration." },
  { Icon: ShieldCheck, hue: 350, title: "Admins", text: "Control users and roles, watch the append-only audit log, switch AI models live, connect Gmail or Drive, and manage the workspace itself." },
];

const TECH = [
  "React 18", "TypeScript", "Vite", "Zustand", "FastAPI", "Python 3.12", "SQLAlchemy 2",
  "StateGraph", "Supabase Postgres", "Supabase Storage", "SQLite WAL", "Qdrant", "Redis", "Ollama", "OpenRouter · 7 families",
  "Llama 3.3", "OpenAI", "Anthropic", "WebSockets", "OpenTelemetry", "Docker", "Kubernetes · Helm", "GitHub Actions", "MCP", "PWA", "Multi-tenant RLS",
  "Monaco", "Yjs CRDT", "WebAssembly · Pyodide",
];

export default function LandingPage() {
  const setPhase = useOS((s) => s.setPhase);
  const login = useOS((s) => s.login);
  const theme = useOS((s) => s.theme);
  const setTheme = useOS((s) => s.setTheme);

  /* A stored session means this browser has signed in before. The landing page
     still opens first — see the note on initialPhase in store.ts — but it does
     not make them retype a password to get past it: "restoring" verifies the
     token and drops them on the desktop. Read once at mount, because signing
     out mid-visit should not silently change what the button does under the
     cursor. */
  const [hasSession] = useState(() => !!readSession());
  const launch = () => setPhase(hasSession ? "restoring" : "boot");

  /* Straight into a private throwaway workspace — no password, no signup. A
     visitor who has to invent credentials before seeing anything mostly does
     not. If the deployment has no sandbox, fall back to the sign-in screen
     rather than showing them an error they can do nothing about. */
  const [demoBusy, setDemoBusy] = useState(false);
  async function tryDemo() {
    setDemoBusy(true);
    try {
      const s = await apiStartDemo();
      useOS.getState().setLive(s.live);
      login(s.user, s.token, s.orgName, s.isOwner, s.industry, s.emailVerified, s.demo, s.demoExpiresIn);
    } catch {
      launch();
    } finally {
      setDemoBusy(false);
    }
  }
  const [legal, setLegal] = useState<null | "privacy" | "terms" | "contact">(null);

  // A dialog a mouse user can dismiss by clicking the backdrop must also be
  // dismissible by keyboard, or a keyboard user is trapped in it (WCAG 2.1.1).
  useEffect(() => {
    if (!legal) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setLegal(null); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [legal]);

  // The page is dense with lucide icons that sit beside their own text labels —
  // decorative, so a screen reader should skip them rather than announce dozens
  // of unnamed "graphic"s. Mark every SVG that carries no label or <title> as
  // hidden, in one pass, instead of touching each of ~40 call sites.
  useEffect(() => {
    document
      .querySelectorAll("svg:not([aria-label]):not([aria-hidden])")
      .forEach((s) => { if (!s.querySelector("title")) s.setAttribute("aria-hidden", "true"); });
  }, []);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!legal) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setLegal(null);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [legal]);

  const copyEmail = async () => {
    try {
      await navigator.clipboard.writeText(CONTACT_EMAIL);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch { /* clipboard unavailable (http/file) — the address is shown as text */ }
  };

  return (
    <div className="landing">
      {/* ── nav ── */}
      <nav className="land-nav">
        <span className="land-logo"><Mark size={18} /> K-OS</span>
        <div className="land-links">
          <a href="#features">Features</a>
          <a href="#who-its-for">Who it's for</a>
          <a href="#how-it-works">How it works</a>
          <a href="#tech">Technology</a>
          <a href="#architecture">Architecture</a>
          <a href="#faq">FAQ</a>
          <a href={GITHUB_URL} target="_blank" rel="noreferrer">GitHub</a>
        </div>
        <button
          className="btn sm"
          onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
          aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}
          title={`${theme === "dark" ? "Light" : "Dark"} mode`}
        >
          {theme === "dark" ? <Sun size={13} /> : <Moon size={13} />}
        </button>
        <button className="btn primary sm" onClick={launch}>
          {hasSession ? "Open workspace" : "Launch"} <ArrowRight size={13} />
        </button>
      </nav>

      {/* ── hero ── */}
      <header className="land-hero">
        <div className="land-badge"><span className="dot pulse" style={{ background: "var(--good)" }} /> v0.5 — multi-tenant workspaces · installable app · parallel agents · table→SQL · collaborative code · audited</div>
        <h1>
          The AI <span className="land-grad">Operating System</span><br />for your enterprise
        </h1>
        <p>
          Hybrid multimodal RAG, nine parallel AI agents, structured table-to-SQL extraction, enterprise
          search, automations, observability and a collaborative code editor — running inside a full
          desktop OS in your browser. Create a workspace for your company in seconds; your data stays yours.
          Grounded. Cited. Audited. Isolated.
        </p>
        <div className="land-ctas">
          <button className="btn primary" data-testid="landing-demo" onClick={tryDemo} disabled={demoBusy}>
            {demoBusy ? <><Loader2 size={15} className="spin" /> Opening your workspace…</>
                      : <><PlayCircle size={15} /> Try the live demo</>}
          </button>
          <button className="btn" onClick={launch}>{hasSession ? "Open your workspace" : "Sign in"}</button>
          <InstallButton className="btn" label="Download app" />
          <a className="btn" href={GITHUB_URL} target="_blank" rel="noreferrer"><Github size={14} /> GitHub</a>
          <a className="btn" href={DOCS_ANCHOR}><BookOpen size={14} /> Documentation</a>
        </div>

        {/* mini OS preview — Windows-style caption bar (title left, controls right) */}
        <div className="land-preview" aria-hidden>
          <div className="lp-titlebar">
            <span className="lp-title"><Bot size={11} /> AI Chat</span>
            <span className="lp-caps"><Minus size={11} /><Square size={9} /><X size={11} /></span>
          </div>
          <div className="lp-row">
            <div className="lp-msg user">How many annual leave days do we get?</div>
          </div>
          <div className="lp-row">
            <div className="lp-msg ai">
              <span className="plan-chip done"><Bot size={10} /> document</span>
              &nbsp;24 days of paid annual leave per year, credited monthly. Up to 10 unused days carry
              forward <span className="cite" style={{ display: "inline-flex" }}><FileText size={10} /> HR Leave Policy · §Annual</span>
              <span className="pill good" style={{ marginLeft: 6 }}>confidence 91%</span>
            </div>
          </div>
          <div className="lp-glow" />
        </div>
      </header>

      {/* ── features ── */}
      <section className="land-section" id="features">
        <h2>Everything an enterprise brain needs</h2>
        <p className="land-sub">One OS, twenty subsystems — every card below is a working feature, not a mockup.</p>
        <div className="feature-grid">
          {FEATURES.map(({ Icon, hue, title, text }) => (
            <div key={title} className="feature-card" style={{ "--hue": hue } as React.CSSProperties}>
              <div className="app-icon md" style={{ "--hue": hue } as React.CSSProperties}><Icon size={16} /></div>
              <h3>{title}</h3>
              <p>{text}</p>
            </div>
          ))}
        </div>
      </section>

      {/* ── who it's for ── */}
      <section className="land-section" id="who-its-for">
        <h2>Who is K-OS built for?</h2>
        <p className="land-sub">
          Mid-size, document-heavy teams (50–500 people) — companies with enterprise knowledge problems,
          not enterprise budgets. Your company’s private ChatGPT that actually knows <i>your</i> files:
          no per-seat licensing, runs on one server, or fully offline with local models.
        </p>
        <div className="feature-grid">
          {VERTICALS.map(({ Icon, hue, title, text }) => (
            <div key={title} className="feature-card" style={{ "--hue": hue } as React.CSSProperties}>
              <div className="app-icon md" style={{ "--hue": hue } as React.CSSProperties}><Icon size={16} /></div>
              <h3>{title}</h3>
              <p>{text}</p>
            </div>
          ))}
        </div>
        <p className="land-sub" style={{ marginTop: 34 }}>And inside the company, every role gets its own surface:</p>
        <div className="feature-grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))" }}>
          {ROLES.map(({ Icon, hue, title, text }) => (
            <div key={title} className="feature-card" style={{ "--hue": hue } as React.CSSProperties}>
              <div className="app-icon md" style={{ "--hue": hue } as React.CSSProperties}><Icon size={16} /></div>
              <h3>{title}</h3>
              <p>{text}</p>
            </div>
          ))}
        </div>
      </section>

      {/* ── technology ── */}
      <section className="land-section" id="tech">
        <h2>Built on a production stack</h2>
        <p className="land-sub">Every dependency is isolated behind an interface with a working fallback.</p>
        <div className="tech-grid">
          {TECH.map((t) => <span key={t} className="tech-chip">{t}</span>)}
        </div>
      </section>

      {/* ── how it works ── */}
      <section className="land-section" id="how-it-works">
        <h2>How the knowledge operating system works</h2>
        <p className="land-sub">Three loops — add knowledge, ask anything, automate the rest — all grounded, cited and auditable.</p>
        <div className="land-prose">
          <p>
            <b>Create your workspace.</b> A company signs up from the login screen with its name and an
            administrator, and K-OS provisions an isolated tenant on the spot — its own users, documents,
            conversations, tasks and dashboards. Isolation is not a filter developers must remember to
            write: every read is automatically scoped to the caller’s workspace and every write is stamped
            with it inside the data layer, so one customer’s data is structurally unreachable from another’s.
            The new administrator lands on a setup checklist — invite the team, add knowledge, connect
            Gmail or Drive, ask the first question, install the app — and can hire managers, HR and
            employees with a role each. One deployment serves every customer.
          </p>
          <p>
            <b>Add knowledge.</b> Upload PDFs, Word documents, spreadsheets, presentations or images into the
            Knowledge app. The hybrid multimodal RAG pipeline parses every file (with OCR and vision captioning
            for images), splits it into semantic chunks, embeds them, and indexes everything twice — a BM25
            keyword index and a vector index. At the same time, an entity extractor builds a knowledge graph of
            the people, organisations, amounts and concepts inside your documents, so enterprise search
            understands not just words but relationships. Complex and nested tables get special treatment: they
            are lifted out as structured data and materialised into real SQL tables the SQL agent can query
            directly, while sensitive entities — people, email addresses, phone numbers — are classified as PII
            so any later access to them is flagged in the audit log.
          </p>
          <p>
            <b>Ask anything.</b> Every question flows through a graph orchestrator: an LLM semantic router reads
            the request and fans independent subtasks out to specialist AI agents — document, SQL, research,
            email, report, analytics, memory and coding — which run in parallel where possible. Retrieval fuses
            keyword and vector results with Reciprocal Rank Fusion, augments relational questions with
            knowledge-graph paths, and the answer streams back in real time with citations, a confidence score
            and the exact plan of agents that ran. The SQL agent repairs its own failed queries with a reflection
            loop, and every run is checkpointed per conversation, so an interrupted request resumes exactly where
            it stopped. The LLM layer speaks to GPT, Claude, Gemini, DeepSeek, Qwen, Llama and Phi through a
            single OpenRouter key — or fully local models via Ollama — and degrades gracefully so a demo can
            never crash.
          </p>
          <p>
            <b>Automate and observe.</b> The Automations app turns the same agents into drag-and-drop workflows —
            trigger, agent, condition, notify, plus human-in-the-loop approval nodes that pause high-stakes
            pipelines for an admin — firing on upload or on demand. A WebSocket hub streams presence
            and live agent activity to every window, and the Traces app records a span waterfall for each request,
            so latency and behaviour are never a mystery. Everything is protected by JWT authentication,
            role-based access control, rate limiting and an append-only audit log.
          </p>
        </div>
      </section>

      {/* ── architecture ── */}
      <section className="land-section" id="architecture">
        <h2>Architecture at a glance</h2>
        <p className="land-sub">React OS shell → FastAPI → graph orchestrator → agents → hybrid RAG + knowledge graph → pluggable LLMs.</p>
        <svg className="arch-svg" viewBox="0 0 860 300" role="img" aria-label="K-OS architecture diagram">
          <defs>
            <linearGradient id="lg" x1="0" y1="0" x2="1" y2="0">
              <stop offset="0" stopColor="#22d3ee" /><stop offset="1" stopColor="#8b5cf6" />
            </linearGradient>
          </defs>
          {[
            { x: 20, y: 110, w: 150, h: 80, t1: "React OS Shell", t2: "windows · dock · ⌘K" },
            { x: 220, y: 110, w: 140, h: 80, t1: "FastAPI", t2: "REST · WS · SSE" },
            { x: 410, y: 30, w: 160, h: 70, t1: "Graph Orchestrator", t2: "router → parallel agents" },
            { x: 410, y: 200, w: 160, h: 70, t1: "Hybrid RAG", t2: "BM25 + vectors · tables→SQL" },
            { x: 640, y: 30, w: 200, h: 70, t1: "LLM Layer", t2: "OpenRouter · Ollama · mock" },
            { x: 640, y: 200, w: 200, h: 70, t1: "Stores", t2: "Postgres · Qdrant · KG · checkpoints" },
          ].map((b) => (
            <g key={b.t1}>
              {/* boxes are always dark navy → label colors are fixed light values so
                  they stay readable in BOTH themes (var(--text) is dark in light mode) */}
              <rect x={b.x} y={b.y} width={b.w} height={b.h} rx="12" fill="rgba(22,29,48,0.85)" stroke="url(#lg)" strokeWidth="1" />
              <text x={b.x + b.w / 2} y={b.y + 32} textAnchor="middle" fill="#e8edf7" fontSize="13.5" fontWeight="600">{b.t1}</text>
              <text x={b.x + b.w / 2} y={b.y + 52} textAnchor="middle" fill="#9fb0c8" fontSize="10.5">{b.t2}</text>
            </g>
          ))}
          {[
            "M170,150 H220", "M360,150 L410,70", "M360,150 L410,235",
            "M570,65 H640", "M570,235 H640", "M490,100 V200",
          ].map((d, i) => (
            <path key={i} d={d} className="arch-flow" stroke="url(#lg)" strokeWidth="1.6" fill="none" />
          ))}
        </svg>
      </section>

      {/* ── faq ── */}
      <section className="land-section" id="faq">
        <h2>Frequently asked questions</h2>
        <p className="land-sub">Short answers about the platform, the AI agents and running it yourself.</p>
        <div className="faq-list">
          <details open>
            <summary>What is K-OS?</summary>
            <p>
              K-OS is a knowledge operating system that runs in the browser. It combines hybrid multimodal
              RAG, nine cooperating AI agents, a knowledge graph, enterprise search, visual automations and
              observability behind a desktop-style interface with windows, a taskbar and a command palette.
            </p>
          </details>
          <details open>
            <summary>Who is K-OS for?</summary>
            <p>
              Mid-size, document-heavy organisations of roughly 50–500 people — IT consultancies, HR and
              staffing teams, finance and accounting firms, and sales or operations teams that live in
              spreadsheets. They have enterprise knowledge problems but not enterprise budgets: K-OS gives
              them a private, cited company AI with no per-seat licensing that runs on a single server or
              fully offline.
            </p>
          </details>
          <details open>
            <summary>Can several companies use the same K-OS deployment?</summary>
            <p>
              Yes — K-OS is multi-tenant. Any company can create its own workspace from the login screen
              and gets an isolated tenant with its own administrator, staff, documents and dashboards, all
              served by a single deployment. The administrator can then hire managers, HR and employees,
              suspend or close the workspace, and export or delete the company’s data at any time.
            </p>
          </details>
          <details>
            <summary>Is my company’s data separated from other companies?</summary>
            <p>
              Yes. Every record carries the workspace that owns it, and the data layer automatically scopes
              each query to the signed-in user’s workspace and stamps each new record with it, so isolation
              cannot be forgotten in a single query. The natural-language SQL agent has its own fail-closed
              guard that refuses any statement it cannot prove stays inside one workspace, and the database
              is closed to public API access. Cross-tenant isolation is covered by an automated test suite.
            </p>
          </details>
          <details open>
            <summary>How does the hybrid RAG engine answer questions?</summary>
            <p>
              Uploaded documents are parsed, chunked, embedded and indexed twice — a BM25 keyword index and a
              vector index. At question time both are searched and fused with Reciprocal Rank Fusion, and the
              best passages are given to a large language model which must answer with citations and a
              confidence score.
            </p>
          </details>
          <details>
            <summary>What happens to tables inside my documents?</summary>
            <p>
              Complex and nested tables in PDFs, Word files, spreadsheets and slides are extracted as structured
              data and materialised into real SQL tables at ingest. The SQL agent queries them directly — precise
              aggregations instead of fuzzy text retrieval — and each table stays citable in search.
            </p>
          </details>
          <details>
            <summary>What do the nine AI agents do?</summary>
            <p>
              An LLM semantic router reads each request and fans independent subtasks out to specialists —
              document, SQL, research, email, report, analytics, memory and coding — which run in parallel where
              possible. Their results are merged into one cited answer, and every run is checkpointed so an
              interrupted request resumes where it stopped.
            </p>
          </details>
          <details>
            <summary>Can my team write code inside K-OS?</summary>
            <p>
              Yes. The Code app is a full editor with a file tree, tabs and syntax highlighting, and several
              people can hold the same file open and type at once — the text is a CRDT, so edits arrive in any
              order and still converge to identical text for everyone. It has its own version control with
              commits, branches, diffs and restore, and an AI assistant that will explain, review, document,
              refactor or write tests for whatever you have selected.
            </p>
          </details>
          <details>
            <summary>Where does my code actually run when I press Run?</summary>
            <p>
              In your own browser, never on the server. Python and JavaScript run inside a frame that is
              sandboxed to an opaque origin, which means the running code has no cookies, no storage, no access
              to the page around it and no way to call the K-OS API as you — a deliberate choice, because in a
              shared editor the code you press Run on may have been typed by a colleague. Python is real CPython
              compiled to WebAssembly, so <code>import numpy</code> or <code>pandas</code> works; a program that
              never finishes is stopped by a time limit instead of freezing the tab. Nothing your team writes is
              ever executed on K-OS infrastructure.
            </p>
          </details>
          <details>
            <summary>What is the knowledge graph used for?</summary>
            <p>
              At ingest time K-OS extracts entities such as people, organisations, amounts and concepts, and
              links them by co-occurrence. The graph can be explored visually and is used to answer relational
              questions like how two entities are connected, with evidence passages.
            </p>
          </details>
          <details>
            <summary>Which language models does K-OS support?</summary>
            <p>
              One OpenRouter key unlocks GPT, Claude, Gemini, DeepSeek, Qwen, Llama and Phi — switchable live
              from Settings. K-OS also runs fully local models through Ollama and keeps a deterministic mock
              fallback so the platform always answers.
            </p>
          </details>
          <details>
            <summary>How does K-OS protect sensitive data?</summary>
            <p>
              Every request passes JWT authentication, role-based access control and rate limiting. Sensitive
              entities in the knowledge graph — people, email addresses, phone numbers — are classified as PII,
              and any agent or API access to them is flagged in an append-only audit log and on the live
              security feed.
            </p>
          </details>
          <details>
            <summary>Is K-OS open source and can I run it myself?</summary>
            <p>
              Yes. The full source is on <a href={GITHUB_URL} target="_blank" rel="noreferrer">GitHub</a> with
              one-command local start, Docker Compose, a Render blueprint for free cloud deployment and a Helm
              chart for Kubernetes.
            </p>
          </details>
        </div>
      </section>

      {/* ── cta band ── */}
      <section className="land-cta-band">
        <h2>Boot the OS. Ask anything.</h2>
        <button className="btn primary" onClick={launch}><PlayCircle size={15} /> Launch K-OS</button>
        <span className="faint" style={{ fontSize: 11.5 }}>Works fully offline in demo mode — no keys, no setup.</span>
      </section>

      {/* ── footer ── */}
      <footer className="land-footer">
        <span className="land-logo" style={{ fontSize: 14 }}><Mark size={14} /> K-OS</span>
        <div className="land-links">
          <a href={GITHUB_URL} target="_blank" rel="noreferrer"><Github size={12} /> GitHub</a>
          <a href={DOCS_ANCHOR}>Documentation</a>
          <button className="land-flink" onClick={() => setLegal("privacy")}>Privacy</button>
          <button className="land-flink" onClick={() => setLegal("terms")}>Terms</button>
          <button className="land-flink" onClick={() => setLegal("contact")}>Contact</button>
        </div>
        <span className="faint" style={{ fontSize: 11 }}>
          <Activity size={11} style={{ verticalAlign: -1.5 }} /> B.E. Computer Engineering capstone · © {new Date().getFullYear()} Darshan Dalvi
        </span>
      </footer>

      {/* ── privacy / terms / contact ── */}
      {legal && (
        <div className="land-modal-backdrop" onClick={() => setLegal(null)} role="dialog" aria-modal="true">
          <div className="land-modal card" onClick={(e) => e.stopPropagation()}>
            <div className="land-modal-head">
              <h3>
                {legal === "privacy" && "Privacy Policy"}
                {legal === "terms" && "Terms of Use"}
                {legal === "contact" && "Contact"}
              </h3>
              <button className="btn sm" onClick={() => setLegal(null)} aria-label="Close dialog"><X size={13} /></button>
            </div>

            {legal === "privacy" && (
              <div className="land-modal-body">
                <p><b>What K-OS stores.</b> Documents you upload, the chunks and embeddings derived from
                them, your account (name, email, role), chat history, and an append-only audit log. In the
                hosted demo this lives in an ephemeral database that resets periodically; in demo mode
                (no backend) nothing leaves your browser at all.</p>
                <p><b>Where AI processing happens.</b> When a language-model key is configured, your
                questions and relevant document passages are sent to the configured provider (e.g.
                OpenRouter or a fully local Ollama model) solely to generate answers. No data is sold or
                used for advertising, and there is no third-party tracking on this site.</p>
                <p><b>PII protection.</b> People, email addresses and phone numbers detected in your
                documents are classified as sensitive; every agent or API access to them is recorded in
                the audit log and surfaced on the live security feed.</p>
                <p><b>Your choices.</b> Delete your documents any time from the Knowledge app — vectors,
                extracted SQL tables and graph entities are removed with them. Questions or removal
                requests: use the Contact link.</p>
              </div>
            )}

            {legal === "terms" && (
              <div className="land-modal-body">
                <p><b>What this is.</b> K-OS is an open-source B.E. Computer Engineering capstone
                project demonstrating enterprise AI architecture. It is provided free of charge for
                evaluation, learning and demonstration purposes.</p>
                <p><b>No warranty.</b> The software is provided “as is”, without warranty of any kind.
                AI-generated answers can be wrong — verify anything important against the cited sources
                before acting on it.</p>
                <p><b>Acceptable use.</b> Don’t upload confidential production data, personal data you
                have no right to share, or unlawful content to the public demo — it is a shared,
                periodically-reset environment with per-user rate limits. For real workloads, deploy
                your own instance from the GitHub repository.</p>
                <p><b>Source code.</b> The full source is available on{" "}
                <a href={GITHUB_URL} target="_blank" rel="noreferrer">GitHub</a>; your use of the code is
                governed by the license in that repository.</p>
              </div>
            )}

            {legal === "contact" && (
              <div className="land-modal-body">
                <p>Questions, feedback, bug reports or collaboration — pick whichever is easiest:</p>
                <div className="land-contact-row">
                  <Mail size={14} />
                  <span className="mono-email">{CONTACT_EMAIL}</span>
                  <button className="btn sm" onClick={copyEmail}><Copy size={12} /> {copied ? "Copied!" : "Copy"}</button>
                  <a className="btn sm" href={`mailto:${CONTACT_EMAIL}`}>Open mail app</a>
                </div>
                <div className="land-contact-row">
                  <Github size={14} />
                  <span>Bugs & feature requests:</span>
                  <a className="btn sm" href={`${GITHUB_URL}/issues`} target="_blank" rel="noreferrer">GitHub Issues</a>
                </div>
                <p className="faint" style={{ fontSize: 11.5 }}>Built by Darshan Dalvi · B.E. Computer Engineering capstone.</p>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
