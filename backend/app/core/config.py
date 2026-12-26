"""Central configuration. Every setting has a dev-safe default so the
platform boots with zero external services (SQLite + in-memory vectors + mock LLM)."""
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "K-OS — A Knowledge Operating System for the Enterprise"
    VERSION: str = "0.1.0"
    SECRET_KEY: str = "dev-secret-change-in-production"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    DATABASE_URL: str = "sqlite:///./eaios.db"
    # Which DATABASE_URL_<SET>, SUPABASE_URL_<SET>, SUPABASE_SERVICE_KEY_<SET> to
    # use instead, once services/move.py has copied everything there. "" = none.
    DATABASE_SET: str = ""
    # Production refuses SQLite unless this is set — see verify_production_secrets.
    ALLOW_SQLITE_IN_PRODUCTION: bool = False
    QDRANT_URL: str = ""            # empty → in-memory vector store
    REDIS_URL: str = ""

    LLM_PROVIDER: str = "auto"      # auto | mock | ollama | openai | anthropic
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "llama3.1"
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o-mini"
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"  # any OpenAI-compatible endpoint (Groq, vLLM…)
    # Tried in order when OPENAI_MODEL is refused (retired id, free tier
    # withdrawn, provider outage). Comma-separated. Without this, one retired
    # model id silently downgraded every answer to the extractive fallback for
    # months while /api/health kept reporting the provider as configured.
    OPENAI_FALLBACK_MODELS: str = ""
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-sonnet-4-5"

    EMBEDDING_PROVIDER: str = "auto"  # auto | hash | ollama | sentence-transformers
    EMBEDDING_DIM: int = 384

    CORS_ORIGINS: str = "http://localhost:3000,http://localhost:5173"
    UPLOAD_DIR: str = "./uploads"

    # Deployment environment. Set ENVIRONMENT=production to enable fail-closed
    # checks (a weak SECRET_KEY refuses to boot, API docs are hidden).
    ENVIRONMENT: str = "development"

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.strip().lower() in ("production", "prod")

    RATE_LIMIT_ENABLED: bool = True  # token buckets on auth/chat/upload (see core/ratelimit.py)

    # ── Rate-limit thresholds ────────────────────────────────────────────
    # Every limit is tunable per deployment: 0 keeps the built-in default.
    # Names map to rules in core/ratelimit.py as RL_<NAME>_CAPACITY/_WINDOW.
    RL_LOGIN_CAPACITY: int = 0
    RL_LOGIN_WINDOW: int = 0
    RL_SIGNUP_CAPACITY: int = 0
    RL_SIGNUP_WINDOW: int = 0
    RL_REGISTER_CAPACITY: int = 0
    RL_REGISTER_WINDOW: int = 0
    RL_DEMO_CAPACITY: int = 0
    RL_DEMO_WINDOW: int = 0
    RL_UPLOAD_CAPACITY: int = 0
    RL_UPLOAD_WINDOW: int = 0
    RL_CONNECTOR_CAPACITY: int = 0
    RL_CONNECTOR_WINDOW: int = 0
    RL_CHAT_CAPACITY: int = 0
    RL_CHAT_WINDOW: int = 0
    RL_SQL_CAPACITY: int = 0
    RL_SQL_WINDOW: int = 0
    RL_SEARCH_CAPACITY: int = 0
    RL_SEARCH_WINDOW: int = 0
    RL_WF_RUN_CAPACITY: int = 0
    RL_WF_RUN_WINDOW: int = 0
    RL_REPORT_CAPACITY: int = 0
    RL_REPORT_WINDOW: int = 0
    RL_ORG_DEL_CAPACITY: int = 0
    RL_ORG_DEL_WINDOW: int = 0

    # ── Upload limits ────────────────────────────────────────────────────
    # Without a cap, one request can fill the disk. Enforced while streaming,
    # so an oversized body is refused before it is written.
    # SQL Studio is a developer-facing tool, so a deployment may choose to
    # show database errors there. Off by default: they describe the schema.
    SQL_SHOW_DB_ERRORS: bool = False

    # ── LLM cost controls ────────────────────────────────────────────────
    # A ceiling on every generation, and a rolling daily budget per user so a
    # compromised or abusive account cannot run up an unbounded bill.
    LLM_MAX_TOKENS: int = 1500
    LLM_DAILY_TOKEN_BUDGET: int = 200_000   # 0 disables the budget

    MAX_UPLOAD_MB: int = 25
    MAX_UPLOAD_FILENAME: int = 255

    # Agent routing: auto = LLM semantic router when a real model is available,
    # regex otherwise · llm = always try the LLM router · regex = never use it
    ROUTER_MODE: str = "auto"

    TEMPERATURE: float = 0.3  # generation temperature for all providers (0.0–1.0)

    # LangGraph-style checkpointer: persist orchestrator graph state to the DB
    # after every super-step (keyed by conversation) so interrupted runs resume
    GRAPH_CHECKPOINTS: bool = True

    # Scheduled workflows: background loop firing trigger=schedule automations
    SCHEDULER_ENABLED: bool = True
    SCHEDULER_INTERVAL: int = 60  # seconds between due-checks

    # Keep-alive: the app requests its own PUBLIC url on a timer so a free-tier
    # host never sees enough idle time to suspend it. Empty = off, which is
    # right for local development and any host that does not sleep. Must be the
    # external address — a localhost url never reaches the platform's router
    # and so does nothing (services/keepalive.py refuses one).
    KEEPALIVE_URL: str = ""
    KEEPALIVE_INTERVAL_MINUTES: int = 10   # free hosts idle out around 15
    # The hours it stays awake, local time. NOT around the clock: Render's free
    # plan gives a whole workspace 750 instance hours a month and suspends every
    # free service in it once they are gone. One service awake 24/7 uses 744.
    # Keep in step with AWAKE_HOURS in .github/workflows/keepalive.yml.
    # "always" = no rest, for a host that does not count hours.
    KEEPALIVE_HOURS: str = "08:00-24:00"
    KEEPALIVE_TIMEZONE: str = "Asia/Kolkata"

    # Compliance: auto-purge conversations older than N days (0 = keep forever)
    RETENTION_DAYS: int = 0

    # Blob storage: local disk by default. Set SUPABASE_URL + SUPABASE_SERVICE_KEY
    # to ALSO mirror uploaded files to a Supabase Storage bucket so they survive
    # container redeploys (the DB already persists via DATABASE_URL).
    SUPABASE_URL: str = ""            # e.g. https://<ref>.supabase.co
    SUPABASE_SERVICE_KEY: str = ""    # service_role key (secret) — server-side only
    STORAGE_BUCKET: str = "documents"

    # Database backups (see app/services/backup.py). Stored in a private
    # Supabase Storage bucket when SUPABASE_* is set, else a local folder.
    # Morning digest email (services/digest.py). 03:00 UTC = 08:30 IST.
    DIGEST_ENABLED: bool = True
    DIGEST_HOUR_UTC: int = 3

    BACKUP_ENABLED: bool = True
    BACKUP_INTERVAL_HOURS: int = 24
    BACKUP_KEEP: int = 7               # newest N kept; Supabase free storage is 1 GB
    BACKUP_BUCKET: str = "backups"

    # One-click "Connect with Google" for the Connectors app (Drive/Gmail).
    # Create an OAuth *Web application* client ID in Google Cloud Console,
    # add your site to Authorized JavaScript origins, and set it here.
    # Empty → the Connectors UI falls back to paste-an-access-token.
    GOOGLE_CLIENT_ID: str = ""

    # ── Email delivery (verification codes) ──────────────────────────────
    # Configure ONE of these. With neither, codes are written to the server
    # log instead of sent, so signup still works offline and in tests.
    RESEND_API_KEY: str = ""
    BREVO_API_KEY: str = ""           # HTTPS API; no domain needed (verify one sender)
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    MAIL_FROM: str = ""               # e.g. "K-OS <noreply@yourdomain.com>"

    # Require a new signup to prove it can receive mail at the address given.
    #
    # Left empty this follows whether mail can actually be delivered (see the
    # validator below). Turning it on with no provider configured would send
    # every code to the server log and lock out every new signup — a gate
    # nobody can pass is an outage, not a security control. Set it to "1"
    # explicitly to demand verification regardless (the tests do this).
    REQUIRE_EMAIL_VERIFICATION: bool | None = None

    # Password hashing cost. OWASP's current figure for PBKDF2-HMAC-SHA256.
    # Configurable so the test suite — which creates hundreds of accounts —
    # can use a low cost instead of spending minutes deriving keys.
    PASSWORD_HASH_ITERATIONS: int = 600_000

    # Public demo sandbox. On a deployment anyone can reach, a visitor who
    # signs in with the published demo credentials gets a private throwaway
    # workspace instead of a shared one — otherwise the next visitor sees the
    # last one's uploads. Off by default so a local or self-hosted install
    # behaves normally; render.yaml turns it on for the public site.
    DEMO_SANDBOX: bool = False
    DEMO_TTL_MINUTES: int = 120

    # Plan every new workspace starts on. "free" is the SaaS default; a
    # self-hosted or on-premise deployment has no billing relationship, so it
    # sets DEFAULT_PLAN=business and the limits stop applying.
    DEFAULT_PLAN: str = "free"

    # Platform owner(s) — the vendor running this multi-tenant deployment.
    # Comma-separated emails. These accounts get the Workspaces console: list,
    # suspend and delete ANY company workspace. Empty (the default) disables
    # the console entirely, so a stolen demo login can never reach it.
    PLATFORM_OWNER_EMAILS: str = ""

    @property
    def platform_owners(self) -> set[str]:
        return {e.strip().lower() for e in self.PLATFORM_OWNER_EMAILS.split(",") if e.strip()}

    def is_platform_owner(self, email: str | None) -> bool:
        owners = self.platform_owners
        return bool(owners and (email or "").lower() in owners)

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def can_send_email(self) -> bool:
        """True when a code would actually leave the building."""
        return bool(self.RESEND_API_KEY or self.BREVO_API_KEY or self.SMTP_HOST)

    @model_validator(mode="after")
    def _resolve_verification(self) -> "Settings":
        # Unset → follow the mail provider. Set → the operator meant it.
        if self.REQUIRE_EMAIL_VERIFICATION is None:
            object.__setattr__(self, "REQUIRE_EMAIL_VERIFICATION", self.can_send_email)
        return self


DEV_SECRET = "dev-secret-change-in-production"


def verify_production_secrets(s: "Settings") -> list[str]:
    """Return blocking misconfigurations for a production deployment.

    Signing tokens with a public default means anyone who has read this
    repository can mint an admin session, so production refuses to start
    rather than running in a state that only *looks* secure."""
    problems: list[str] = []
    if not s.is_production:
        return problems
    if s.SECRET_KEY == DEV_SECRET or len(s.SECRET_KEY) < 32:
        problems.append(
            "SECRET_KEY is the shipped default or too short — set a random value "
            "of at least 32 characters (e.g. `python -c \"import secrets;print(secrets.token_urlsafe(48))\"`)."
        )
    if s.CORS_ORIGINS.strip() == "*":
        problems.append("CORS_ORIGINS must not be '*' in production.")
    # The default DATABASE_URL is a SQLite file inside the working directory.
    # On a container platform that directory is rebuilt on every deploy, so
    # every account, workspace and document vanishes each time code ships —
    # and nothing errors, because a fresh empty database is a perfectly valid
    # database. That happened: a service was moved to a new name without its
    # DATABASE_URL, and users discovered it by finding their logins gone.
    if s.DATABASE_URL.strip().lower().startswith("sqlite") and not s.ALLOW_SQLITE_IN_PRODUCTION:
        problems.append(
            "DATABASE_URL is SQLite. On a container host that file is wiped on every "
            "deploy, taking every account with it. Point DATABASE_URL at PostgreSQL, "
            "or set ALLOW_SQLITE_IN_PRODUCTION=1 if this machine has a persistent disk."
        )
    return problems


@lru_cache
def get_settings() -> Settings:
    chosen = Settings()
    if chosen.DATABASE_SET.strip():
        from app.services.move import choose

        choose(chosen)
    return chosen


settings = get_settings()
