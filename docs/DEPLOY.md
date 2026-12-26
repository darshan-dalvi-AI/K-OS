# Deploying K-OS live

The repo ships a single-container web build (`Dockerfile.web`): the React OS
shell, FastAPI API, and WebSocket all served from **one process, one port,
one URL** — no CORS, no reverse proxy needed.

**The live site runs on Northflank** (Path A) at
https://app--k-os--bysjfqj4xb8r.code.run, with its data in Supabase. People use
the short address **https://kos-ai.pages.dev**: a free Cloudflare Pages project
that passes every request on (`deploy/cloudflare/_worker.js`). K-OS moved
from Render on 26 December 2026; the `render.yaml` in the
repo root now only forwards the old `k-os.onrender.com` link (a free static site,
no app behind it).

## Path A — Northflank free Sandbox (what the live site uses)

Free, always on, no monthly hours. A card is required for verification; the
free project allows 2 services of up to 0.2 vCPU / 512 MB, in US Central or
London. Northflank says not to use it for production.

1. **Create new → Service → Combined**, name `k-os`, repository `K-OS`, branch
   `main`. Give Northflank's GitHub app access to that one repository.
2. **Build**: Dockerfile, location `/Dockerfile.web`.
3. **Resources**: `nf-compute-20` (0.2 vCPU / 512 MB).
4. **Networking**: port 8000, HTTP, public.
5. **Runtime variables**: the ones in `deploy/render/render.yaml`, except
   `KEEPALIVE_*`; `PUBLIC_URL` = the public address; and the secrets listed in
   Path B, step 4, plus a `SECRET_KEY` of 32+ random characters.
6. **Health check**: readiness, HTTP, `/api/health`, port 8000 — so a deploy
   switches over only when the new version answers.

Every push to `main` builds and deploys by itself.

**A short address (optional).** Cloudflare → Workers & Pages → Create → Pages →
*Drag and drop your files* → pick the project name (it becomes
`<name>.pages.dev`) → upload a zip holding only `_worker.js`, with `HOME` set to
the service's own address. Then set `PUBLIC_URL` to the short one, so emails link
to it (for the live site, `app/core/deployment.py` does this). Free up to 100,000 requests a day. An installed phone app belongs to the
address it was installed from, so settle this before people install it.

## Path B — Render.com free tier

Uses `deploy/render/render.yaml`; the one in the repo root only forwards.
Prereqs: repo published on GitHub (GitHub Desktop → Publish repository).

1. **Database (5 min)** — create a free Supabase project; copy the
   *session pooler* connection string. Production **refuses to start on
   SQLite**: a container's disk is wiped on every deploy, and that once
   deleted every account without an error.
2. **LLM key (2 min)** — create an OpenRouter key at https://openrouter.ai/keys.
   (Skip it and the site runs on the deterministic extractive engine — still
   demoable, and Chat says so on every reply.)
3. **Create the service** — https://render.com → sign in with GitHub →
   **New → Blueprint** → select the repo → set the Blueprint path to
   `deploy/render/render.yaml` → **Apply**. First build takes ~5–8 min.
4. **Paste the secrets** — service → **Environment**: `DATABASE_URL`,
   `OPENAI_API_KEY`, `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`,
   `PLATFORM_OWNER_EMAILS` (your email), and for email `BREVO_API_KEY` +
   `MAIL_FROM` (see *Turning it on* below) → **Save, rebuild, and deploy**.
5. **Check it** — open `https://<service>.onrender.com/api/health`. It should
   show `"database": "postgresql"`, the live `commit`, `"email": "brevo"`, the
   AI `state`, and the last backup.

Render's free tier behaves like this:
- **Awake 08:00–24:00 IST, resting at night.** Free services idle out after
  ~15 min; in those hours K-OS pings its own public URL every 10 min, and a
  GitHub Action pings it too. At night the first visitor waits about a minute.
- **Why not 24/7: 750 free hours a month, shared by the whole workspace.** When
  they run out Render suspends *every* free service until the 1st. One service
  awake around the clock uses 744; 16 hours a day uses about 496. On
  24 December 2026 two always-on services did exactly that. So: no
  round-the-clock pinger (UptimeRobot, cron-job.org) on **any** free service in
  the same workspace. To be up 24/7, move the service to a paid instance and set
  `KEEPALIVE_HOURS=always`.
- To change the hours, change `KEEPALIVE_HOURS` in `deploy/render/render.yaml` and the default
  in `config.py` (a test fails if they disagree), and set `AWAKE_HOURS` in
  `keepalive.yml` to match.
- **Durable data.** Accounts and documents live in PostgreSQL, uploaded files
  and daily backups in private Supabase Storage — a redeploy loses nothing.
- **Slow CPU.** 0.1 CPU makes logins take ~3 s (PBKDF2 at 600k rounds);
  the $7 Starter plan removes that.
- **No SMTP.** Free Render blocks ports 25/465/587, which is why email goes
  over Brevo's HTTPS API.
- WebSockets (presence, live agent feed) work on Render free.

### Knowing when something breaks
- `verify-deploy.yml` waits after every push for `/api/health` to report the
  pushed commit, and **fails** (GitHub emails the pusher) if it never does —
  the check that would have caught months of deploys silently crashing on boot.
- `keepalive.yml` runs every half hour (GitHub often runs it later) and **fails** if the
  site is down, off PostgreSQL or still on old code an hour after a push. GitHub
  emails you, at most once per 12 h. A degraded model, a failed backup or a
  Render suspension (Render emails about that itself) is only a warning.

### Backups and restore
Every 24 h the app writes a gzipped snapshot of every table to the private
`backups` bucket and keeps the newest 7 (owner: Settings → *Database backups*
→ *Back up now* / *Download latest*). To restore into a fresh, **empty**
database:

```bash
cd backend
DATABASE_URL=postgresql+psycopg://…new-db… python -m app.services.backup restore k-os-YYYYMMDD-HHMMSS.json.gz
```
It refuses to run against a database that already has users.

### Moving to another Supabase project
Keep the database in the same part of the world as the server: a chat answer
needs about sixty round trips, so 170 ms each way was ten seconds of waiting.

1. Create the new project (Supabase → New project → region near the server).
2. Next to the existing settings add `DATABASE_URL_US` (the *session pooler*
   string), `SUPABASE_URL_US`, `SUPABASE_SERVICE_KEY_US` and `DATABASE_SET=us`.
   The site keeps using the old database until a finished copy exists.
3. In the server's shell: `python -m app.services.move check`, then `rehearse`
   (copies and compares; nothing changes for users), then `finish` (the old
   database becomes read-only, everything is copied and compared by checksum).
4. Restart the service. `… move undo` and a restart go back.

### Custom domain (optional)
Service → Settings → Custom Domains → add `k-os.yourdomain.com`, create the
CNAME it shows, TLS is automatic.

## Path B — Hugging Face Spaces (free, AI-community visibility)

1. https://huggingface.co/new-space → SDK: **Docker** → create.
2. Push the repo to the Space (or upload), add a `Dockerfile` that is just
   `Dockerfile.web`'s content, and set Space secrets `OPENAI_API_KEY`,
   `OPENAI_BASE_URL=https://api.groq.com/openai/v1`,
   `OPENAI_MODEL=llama-3.1-8b-instant`, `SECRET_KEY=<random>`.
3. Spaces expose port 7860: set `PORT=7860` as a Space variable.

## Path C — any Docker host / VPS

```bash
docker build -f Dockerfile.web -t k-os-web .
docker run -d -p 80:8000 \
  -e SECRET_KEY=$(openssl rand -hex 32) \
  -e OPENAI_API_KEY=gsk_... \
  -e OPENAI_BASE_URL=https://api.groq.com/openai/v1 \
  -e OPENAI_MODEL=llama-3.1-8b-instant \
  -v k-os-data:/app  \
  k-os-web
```
The named volume keeps SQLite + uploads across restarts.

## Path D — Kubernetes (production story)

`deploy/helm/k-os` — HPA, Qdrant StatefulSet, TLS ingress, nightly backups:
```bash
helm upgrade --install k-os deploy/helm/k-os -n k-os --create-namespace \
  --set ingress.host=k-os.yourdomain.com
```
CI can do this for you: push to GitHub → Actions → **CI → Run workflow**
(after adding a `KUBE_CONFIG` secret). See `.github/workflows/ci.yml`.

## Troubleshooting

- **Health shows `mock`** → `OPENAI_API_KEY` missing/typo'd, or
  `LLM_PROVIDER` isn't `auto`/`openai`.
- **Health shows `"state": "degraded"`** → the model was refused; `last_error`
  says why (credential, credits, model unavailable, rate limit). Requests
  already fall through `OPENAI_FALLBACK_MODELS`, and Chat marks extracted
  answers "AI model unavailable" instead of passing them off as the model's.
- **Deploy failed** → Render → k-os → Events → the failed deploy's log. The
  common one: `No module named …` means a driver is missing from
  `requirements.txt`.
- **First request after idle is slow** → free-tier cold start; open the URL
  a minute before presenting.

## Connectors — Google Drive / Gmail OAuth

The Connectors app ingests external data into the knowledge base. The **Sample
Workspace** provider works out of the box (bundled demo data, no setup). To
connect **real** Google Drive / Gmail you supply an OAuth *access token*; the
providers then call the Drive API v3 (`files.list` + export Docs as text) and
the Gmail API (recent message snippets).

### One-click "Connect with Google" (recommended)

Set `GOOGLE_CLIENT_ID` and users just click **Connect with Google** — a popup
asks for consent and the sync starts automatically. One-time setup (~3 min):

1. [Google Cloud Console](https://console.cloud.google.com/apis/credentials) →
   **Create credentials → OAuth client ID → Web application**.
2. Under **Authorized JavaScript origins** add your URLs, e.g.
   `https://k-os.onrender.com` and `http://localhost:5173`.
   (No redirect URI needed — the token flow uses a popup.)
3. Enable the **Google Drive API** and **Gmail API**
   (APIs & Services → Library) and add yourself as a test user on the
   OAuth consent screen.
4. Set the env var — Render: Environment → `GOOGLE_CLIENT_ID=…apps.googleusercontent.com`;
   local: add the same line to `backend/.env` — and restart/redeploy.

### Paste-a-token fallback (no setup)

Without `GOOGLE_CLIENT_ID` the cards show a token field instead.
Getting a token for a demo (fastest):

1. Open the [OAuth 2.0 Playground](https://developers.google.com/oauthplayground/).
2. In *Step 1*, authorize the scopes
   `https://www.googleapis.com/auth/drive.readonly` and
   `https://www.googleapis.com/auth/gmail.readonly`.
3. *Step 2* → **Exchange authorization code for tokens** → copy the **Access
   token**.
4. Paste it into the Google Drive / Gmail card in the Connectors app and hit
   **Connect & sync**.

Access tokens expire in ~1 hour — fine for a live demo. For a production
consent flow, register an OAuth client in Google Cloud Console (APIs &
Services → Credentials), add your deployed URL to the authorized redirect
URIs, request the read-only scopes, and store the refresh token server-side.
K-OS never stores the token: it's used only for the single sync request.


## Persistent file storage (Supabase Storage)

The database persists via `DATABASE_URL` (Supabase Postgres). Uploaded files
persist the same way once you point storage at Supabase — otherwise they live
on the container disk and are lost on redeploy.

1. Supabase dashboard → Project Settings → **API** → copy the **Project URL**
   (`https://<ref>.supabase.co`) and the **service_role** key (secret).
2. On Render → Environment add two variables:
   - `SUPABASE_URL` = the project URL
   - `SUPABASE_SERVICE_KEY` = the service_role key
   (Optional `STORAGE_BUCKET`, default `documents`.)
3. Redeploy. On boot the app creates the private `documents` bucket
   (idempotent). Every upload is written locally **and** mirrored to Supabase
   Storage; after a redeploy, files are re-fetched on demand. Remote calls use
   `trust_env=False` so a host proxy can't break them, and fail soft — a
   storage hiccup never breaks an upload.

Leave both unset for local/demo: storage transparently uses the disk.


## Managing workspaces (the platform-owner console)

As the vendor running this deployment you can list, suspend and delete any
company workspace — useful for clearing out test signups and abandoned trials.

Set one environment variable on Render:

```
PLATFORM_OWNER_EMAILS = you@yourcompany.com      # comma-separated for several
```

Then sign in with that account → **Admin → Workspaces**. You get every
workspace with its user/document/chat/task counts and two actions:

| Action | Effect |
|---|---|
| **Suspend** | Members can't log in (403 with a clear message). All data is kept; reactivate any time. |
| **Delete** | Permanently removes the workspace and every row it owns — users, documents, chunks, chats, tasks, workflows, agent runs, audit entries, the `dt_*` tables from its spreadsheets, and its uploaded files. Requires typing the workspace name. |

A company's own admin can close their workspace themselves from
**Admin → Users → Danger zone** (same typed confirmation). The shared demo
workspace is protected and can't be deleted.

**Security note:** leave `PLATFORM_OWNER_EMAILS` unset and the console is
disabled entirely — the API returns 403 to everyone, so the published demo
login can never reach it. The guard is server-side; hiding the tab is only
cosmetic.


## Supabase security advisors ("RLS Disabled in Public")

Supabase auto-publishes **every table in the `public` schema** through its
PostgREST API, reachable with the project's anon key — so a fresh project
raises a CRITICAL *RLS Disabled in Public* advisory per table. K-OS never uses
that API (the backend talks to Postgres directly over SQLAlchemy), so the fix
is to **close the REST surface**, not to write policies for it:

1. **RLS on, with no policies** → deny-by-default for `anon`/`authenticated`.
2. **Grants revoked** from those roles, including via `ALTER DEFAULT
   PRIVILEGES`, so tables created later — including the dynamic `dt_*` tables
   built from uploaded spreadsheets — are never exposed in the first place.

This does not affect the app: it connects as `postgres`, which **owns** every
table and carries `BYPASSRLS`, and no table uses `FORCE ROW LEVEL SECURITY`.
Isolation *between companies* is enforced in the application layer (`org_id`
auto-scoping — see `app/core/database.py`), which is what a multi-tenant SaaS
needs; database RLS here exists purely to shut an API surface we don't use.

Nothing to do by hand — `init_db()` applies it on every boot
(`harden_public_schema`), and `rag/tables.py` hardens each `dt_*` table as it
is created. To apply it immediately without waiting for a deploy, paste
[`supabase_harden.sql`](supabase_harden.sql) into the Supabase **SQL Editor**;
it is idempotent and ends with a verification query (expect `rls_enabled =
true` and `— none —` for every row).

## Verifying that a signup owns its email address

A workspace is a tenant with its own data, so handing one to an unproven
address is how you end up hosting someone else's mailbox typo — or a hundred
throwaway tenants. Two routes, both ending verified:

| Route | What proves the address | Code sent? |
|---|---|---|
| **Continue with Google** | Google's signed ID token, re-verified server-side (`aud`, `iss`, `email_verified`) | no |
| **Password signup** | a six-digit code emailed to the address | yes |

Codes are stored as a PBKDF2 hash salted with the address itself, expire after
15 minutes, and allow 6 attempts before the code is burned. `/auth/verify` and
`/auth/verify/resend` answer identically for registered and unknown addresses,
so neither can be used to discover who has an account.

Until the address is verified, **every** authenticated endpoint returns `403`
with `X-Verification-Required: 1` — the check lives in `get_current_user`, not
on the role guard, because the token issued at signup is a real token.

### Turning it on

Set these in **Render → Environment**, then redeploy:

```
BREVO_API_KEY=xkeysib-...          # brevo.com — no domain needed, 300/day free
MAIL_FROM=K-OS <you@gmail.com>     # the sender you verified in Brevo
```

In Brevo: add the sender under **Senders**, then **SMTP & API → API keys** →
*Generate*, with **Restricted** access and only *Transactional email* set.
Use the API key (`xkeysib-`), not the SMTP key. Alternatives:
`RESEND_API_KEY` (if you own a domain) or SMTP (`SMTP_HOST`, …) on a host that
allows it — Render's free plan does not. Confirm with Settings → *Send test
email to me* (platform owner).

The same email powers **Forgot password?**: a 6-digit code, 30 minutes, six
guesses, single use. With no provider configured, admins issue a one-time
code instead (Admin → Users → *Reset password*, valid 24 h).

**Verification switches itself on once one of those is present.** With neither
set it stays off deliberately: codes would only be written to the server log,
and a gate whose key nobody receives is an outage, not a security control.
Override either way with `REQUIRE_EMAIL_VERIFICATION=1` or `=0`.

For Google, create an OAuth client (**Web application**) at
[console.cloud.google.com/apis/credentials](https://console.cloud.google.com/apis/credentials),
add `https://<your-app>.onrender.com` as an authorised JavaScript origin, and
set `GOOGLE_CLIENT_ID`. The button appears only when that variable is set.

Existing accounts are grandfathered by the migration, so switching this on
never locks out the demo logins or anyone who signed up earlier.
