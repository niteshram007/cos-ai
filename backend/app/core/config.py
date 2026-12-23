"""Application settings, loaded from environment variables (and `.env` in development)."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

CsvList = Annotated[list[str], NoDecode]
_DEFAULT_PORTS = {"https": 443, "http": 80}


def _origin_key(url: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) of a URL or Origin, with the default port filled in."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port or _DEFAULT_PORTS.get(parts.scheme.lower())
    except ValueError:
        return None
    if not parts.scheme or not parts.hostname or port is None:
        return None
    return parts.scheme.lower(), parts.hostname.lower(), port


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- App ---------------------------------------------------------------
    app_env: Literal["local", "test", "staging", "production"] = "local"
    app_name: str = "AI Chief of Staff"
    # Public HTTPS origin that Microsoft Graph and the browser reach (Nginx). In local
    # development this is your dev-tunnel URL, e.g. https://abc123.devtunnels.ms
    public_base_url: str = "http://localhost:8080"
    # Other addresses people open the web app at, comma-separated: e.g. the internal
    # https://172.16.5.123 when PUBLIC_BASE_URL is the Microsoft Entra application proxy address
    # (or the other way round). Sign-in and live updates accept these origins too; links and
    # Microsoft sign-in redirects still use PUBLIC_BASE_URL.
    additional_origins: CsvList = Field(default_factory=list)
    log_level: str = "INFO"

    # --- Data stores -------------------------------------------------------
    database_url: str = "postgresql+asyncpg://cos:cos@localhost:5432/cos"
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str | None = None

    # --- Microsoft Entra ID -----------------------------------------------
    entra_tenant_id: str = ""
    entra_client_id: str = ""
    # Use a certificate in staging/production; a client secret is accepted for local dev only.
    entra_client_secret: str | None = None
    entra_client_cert_path: str | None = None
    entra_client_cert_thumbprint: str | None = None
    # Pilot servers on a test tenant only: accept a client secret outside local/test.
    entra_allow_client_secret: bool = False
    # Single-use sign-in links from `python -m app.cli login-link` (testing before Microsoft
    # sign-in is configured). Off by default; also lets the app start without Entra settings.
    link_login_enabled: bool = False
    # Email + password sign-in, with passwords set by administrators (works without Entra).
    password_login_enabled: bool = False
    # Members may use the product only through their paired desktop app (device-bound sessions);
    # in a browser they can only sign in and see "use the desktop app". Admins are unaffected.
    desktop_only_members: bool = False

    # --- Documents -------------------------------------------------------------
    documents_dir: str = "/data/documents"
    document_max_mb: int = Field(default=25, ge=1, le=100)
    # Delegated scopes requested at sign-in. MSAL adds openid/profile/offline_access itself.
    graph_delegated_scopes: CsvList = Field(default_factory=lambda: ["User.Read"])
    graph_base_url: str = "https://graph.microsoft.com/v1.0"
    # Max concurrent Graph requests per mailbox from one process (Outlook allows 4 per mailbox).
    graph_max_concurrency_per_mailbox: int = 4

    # Who may sign in. At least one list must be non-empty outside local/test.
    allowed_user_emails: CsvList = Field(default_factory=list)
    # Bootstrap administrators: always allowed, always admin, cannot be suspended in the UI.
    admin_emails: CsvList = Field(default_factory=list)
    allowed_user_oids: CsvList = Field(default_factory=list)

    # --- Security ----------------------------------------------------------
    # Base64-encoded 32-byte key-encryption key (KEK). In production, source it from Key Vault.
    token_encryption_key: str = ""
    token_encryption_key_version: str = "v1"  # noqa: S105 (key label, not a secret)
    # During a local-key rotation: "v1:<b64>,v0:<b64>" so rows under old keys still decrypt.
    token_encryption_previous_keys: str = ""
    # Azure Key Vault wrap/unwrap (preferred in production; replaces TOKEN_ENCRYPTION_KEY).
    key_vault_url: str | None = None
    key_vault_key_name: str | None = None
    key_vault_key_version: str | None = None
    key_vault_identity_client_id: str | None = None
    # Ed25519 seed (base64, 32 bytes) that signs device-tool approvals. Optional: derived from
    # TOKEN_ENCRYPTION_KEY when unset; required when only Key Vault is configured.
    approval_signing_key: str = ""
    session_cookie_name: str = "cos_session"
    session_cookie_secure: bool = True
    session_ttl_hours: int = 12  # absolute lifetime of a session, however active
    # A session not used for this long ends (the desktop app re-opens one silently).
    session_idle_minutes: int = Field(default=30, ge=5, le=24 * 60)
    # Whether that idle limit also signs members out of the browser workspace. Off since
    # 2026-12-23: a browser tab records Teams calls only while it stays signed in, and a call is
    # exactly when nobody touches it. Admin console sessions still end when idle, and every
    # session still ends SESSION_TTL_HOURS after sign-in.
    web_idle_sign_out: bool = False
    # Sensitive actions (admin changes, turning off two-step verification) need a sign-in or
    # re-check within this window.
    step_up_minutes: int = Field(default=10, ge=1, le=120)
    # Two-step verification (authenticator app codes) is mandatory for: admins | all | none.
    mfa_required_for: Literal["admins", "all", "none"] = "admins"

    # --- Webhooks ----------------------------------------------------------
    # Window in which repeated notifications for the same resource are coalesced. The fetch task
    # is delayed by the same amount, so a coalesced notification is always covered by the fetch.
    webhook_dedupe_seconds: int = 10
    # Graph must reach PUBLIC_BASE_URL over public HTTPS to deliver change notifications. On a
    # private network turn this off: the delta poller still keeps mail/calendar/Teams fresh.
    graph_webhooks_enabled: bool = True
    # Periodic delta sync (the safety net behind webhooks, or the only refresh without them).
    delta_sync_interval_seconds: int = Field(default=20 * 60, ge=60)

    # --- Ingestion (Phase 1) ---------------------------------------------
    # "app": application permissions scoped by Exchange RBAC (recommended). "delegated": use the
    # principal's own token (useful in a sandbox before RBAC scoping is set up).
    graph_sync_auth: Literal["app", "delegated"] = "app"
    # Well-known folder names synced for mail (delta runs per folder).
    mail_sync_folders: CsvList = Field(default_factory=lambda: ["inbox", "sentitems"])
    mail_backfill_days: int = 90
    calendar_past_days: int = 90
    calendar_future_days: int = 180
    # Email domains treated as internal (defaults to the principal's own domain).
    internal_domains: CsvList = Field(default_factory=list)

    # --- Teams, meetings, calls (Phase 2) -------------------------------------
    teams_chat_enabled: bool = True
    teams_channels_enabled: bool = True
    transcripts_enabled: bool = True
    # Call records need application permission CallRecords.Read.All (app sync mode only).
    call_records_enabled: bool = True
    teams_chat_lookback_days: int = 30
    teams_max_chats: int = 200
    transcript_lookback_days: int = 7
    # Stop looking for a transcript this long after a meeting ends.
    transcript_give_up_hours: int = 48
    call_records_lookback_days: int = 14

    # --- Meeting recordings (master plan phase 1) -----------------------------
    # The desktop app records system audio + microphone and uploads it in chunks; a dedicated
    # worker (queue "transcribe") turns it into a transcript on this server. Audio never leaves it.
    recordings_enabled: bool = True
    # faster-whisper model and CPU settings. On 2 vCPUs (spikes/stt/results/2026-12-08-server.json)
    # "large-v3-turbo" int8 halves the word error rate of "small" (3.5% vs 6.7%) and takes about
    # 33 minutes per hour of audio (small: ~9) with a peak of ~2.2 GB, inside the transcriber's
    # 3 GB cap. Set STT_MODEL=small to go back to the faster, less accurate model.
    stt_model: str = "large-v3-turbo"
    # Uploaded audio/video files use this faster model (~9 minutes per hour of audio on 2 vCPUs)
    # so a long file doesn't hold the single transcriber for half its length. Empty = STT_MODEL.
    # The transcriber keeps one model in memory at a time: switching between the two (an upload
    # after a meeting) unloads one and loads the other, a few seconds.
    stt_upload_model: str | None = "small"
    # After the fast upload transcript, transcribe the file again with `stt_model` in
    # 10-minute pieces (live calls go between pieces) and replace transcript and summary.
    stt_upload_refine: bool = True
    # Desktop recordings are transcribed while they are recorded: every ~STT_LIVE_WINDOW_SECONDS
    # of uploaded audio becomes one job on the transcribe queue (large-v3-turbo runs at ~0.55x
    # real time, so it keeps up), cut at the quietest moment of the window's last
    # STT_LIVE_CUT_SEARCH_SECONDS so no word is split. On complete only the rest is transcribed,
    # so a 1-hour meeting's transcript is ready ~2-5 minutes after it ends instead of ~35.
    # false = transcribe everything after the recording ends, as before.
    stt_live: bool = True
    stt_live_window_seconds: int = Field(default=240, ge=30, le=1200)
    stt_live_cut_search_seconds: int = Field(default=10, ge=1, le=60)
    stt_compute_type: str = "int8"
    stt_threads: int = 2
    stt_language: str | None = None  # None = detect
    # 1 = greedy decoding. 5 (beam search) is a little more accurate but roughly 2x slower.
    stt_beam_size: int = Field(default=1, ge=1, le=10)
    # Bias recognition towards the meeting's subject and attendee names (Whisper initial prompt,
    # plus faster-whisper hotwords where supported).
    stt_context_prompt: bool = True
    # Upload limits: one chunk is ~30 s of 16 kHz 16-bit audio (~1-2 MB).
    recording_chunk_max_bytes: int = 4 * 1024 * 1024
    # Starting a recording when a meeting starts (desktop app). Each person chooses Off, Ask or
    # Auto in Settings → Meetings; these are the organisation's limits on that choice.
    # Allow "Auto" at all (false: people can only choose Ask or Off).
    auto_record_allow_auto: bool = True
    # Ask first for meetings with anyone from outside INTERNAL_DOMAINS, even in Auto mode.
    auto_record_external_ask: bool = True
    # Never offer to record meetings whose title contains one of these (case-insensitive).
    auto_record_skip_keywords: CsvList = Field(default_factory=list)
    # Longest recording, and how much of an uploaded file is transcribed (the rest is ignored).
    recording_max_seconds: int = 4 * 60 * 60
    # Raw audio is deleted this many working days (Monday to Friday, in the person's timezone)
    # after the recording ended; transcripts and notes stay and follow retention_days like every
    # other item. 0 = use only the calendar-day limit below.
    recording_audio_retention_working_days: int = 3
    # Backstop: any audio older than this many calendar days is deleted whatever state the
    # recording is in (e.g. stuck before transcription). 0 = no backstop.
    recording_audio_retention_days: int = 7

    # --- Integrations (master plan phase 5) -----------------------------------
    # Personal API tokens: read-only external API (/api/v1/ext/*) and MCP server (/api/v1/mcp).
    # Off until an administrator turns them on: like webhooks, they let data leave the server.
    api_tokens_enabled: bool = False
    api_token_rate_per_minute: int = 120
    # Outbound webhooks send meeting notes off this server: off until an administrator turns
    # them on. Private/loopback/link-local hosts are refused unless explicitly allowed.
    outbound_webhooks_enabled: bool = False
    webhook_allow_private_hosts: bool = False

    # --- Intelligence (Phase 3) -------------------------------------------------
    extraction_enabled: bool = True
    # Only items this recent are sent for LLM extraction (bounds backfill cost).
    extraction_lookback_days: int = 14
    extraction_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    brief_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    meeting_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    # Post-meeting summary and notes: detail and accuracy matter more than speed.
    digest_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    default_brief_time: str = "07:30"  # principal's local time; overridable per principal
    prep_lead_minutes: int = 30
    important_score_threshold: int = 70

    # --- Actions (Phase 4) --------------------------------------------------------
    approval_ttl_hours: int = 24
    # Master switch: when false, action tools can only draft and queue approvals are refused.
    actions_enabled: bool = True

    # --- LLM / embeddings ----------------------------------------------------
    anthropic_api_key: str | None = None
    # Only for API keys that are not scoped to a workspace: the workspace requests run in.
    anthropic_workspace_id: str | None = None
    anthropic_model: str = "claude-opus-5-5"
    # Effort for ordinary requests ("standard" route) and for heavy ones ("deep" route).
    chat_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    deep_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    # Cheap model for short general questions (and reports, if generated by hand).
    light_model: str = "claude-haiku-5-5"
    # Models people may pick in chat ("Auto" lets the router choose). First = most capable.
    chat_models: list[str] = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    router_enabled: bool = True
    chat_max_tool_iterations: int = 20
    # Estimated model spend after which a background task pauses (USD, from agent/pricing.py).
    # Resuming it grants this much again.
    task_max_cost_usd: float = 3.0
    # Each person's monthly AI allowance on the organisation's key (USD, estimated from
    # agent/pricing.py; chat, reports and the background assistant). 0 = no cap. app.agent.allowance
    ai_monthly_cap_usd: float = 10.0
    # Organisation's monthly AI budget: admins are told at 80% and 100%; 0 = none.
    ai_org_budget_usd: float = 0.0
    # Chat is for work: clearly personal or leisure requests are pointed to the Claude app.
    chat_work_only: bool = True
    # Awareness core (app.mind): background senses, attention and thoughts.
    mind_enabled: bool = True
    mind_pulse_seconds: int = 300
    mind_daily_budget_usd: float = 0.20  # per person, light model only
    mind_think_threshold: int = 40  # events scoring below this are noticed, not thought about
    mind_alert_threshold: int = 70  # thoughts at or above this may become an alert
    mind_max_alerts_per_day: int = 6
    # Phase B: what the mind may do when a promise with background work comes due.
    # suggest: only offer it; ask: start it, but its plan waits for approval; auto: start it.
    mind_autonomy: Literal["suggest", "ask", "auto"] = "ask"
    mind_max_open_intentions: int = 50
    # Phase C: the nightly reflection (episodes, diary, lessons) runs after this local hour and
    # may spend at most this much of the light model per run (it also counts towards the daily
    # budget above). With no model it still writes episodes and tunes itself, in plain code.
    mind_reflect_hour: int = 2
    mind_reflect_max_usd: float = 0.05
    # Phase D: short voice clips transcribed on this server (the `voice` worker) for devices
    # whose browser has no speech recognition of its own (desktop app, Firefox).
    voice_enabled: bool = True
    # Voice clips need an answer in seconds and the voice worker has 1.5 GB: keep them on "small"
    # whatever STT_MODEL is. Empty also means "small"; name STT_MODEL's model to share its cache.
    voice_stt_model: str | None = "small"
    voice_max_bytes: int = 2_000_000
    voice_rate_per_hour: int = 120
    voice_timeout_seconds: int = 45
    # Anthropic-hosted web search and web fetch for the agent (needs web search enabled for the
    # organization in the Claude Console).
    agent_web_tools: bool = True
    # "voyage" (default), "local_hash" (dev/test only: NOT semantic), or "none" (full-text only).
    embedding_provider: Literal["voyage", "local_hash", "none"] = "voyage"
    embedding_model: str = "voyage-3.5"
    embedding_dim: int = 1024
    voyage_api_key: str | None = None

    # --- Telemetry ---------------------------------------------------------
    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "cos-api"
    # Prometheus port for each Celery worker process (base + process index); None disables.
    worker_metrics_port: int | None = None

    # --- Hardening (Phase 5) ------------------------------------------------------
    # Delete ingested items older than this many days (0 = keep). Audit log is never purged.
    retention_days: int = 0
    conversation_retention_days: int = 0
    chat_rate_limit_per_10min: int = 40
    # Calendar sensitivity values whose content is never sent to the LLM.
    llm_excluded_sensitivity: CsvList = Field(default_factory=lambda: ["private", "confidential"])

    @field_validator(
        "graph_delegated_scopes",
        "allowed_user_emails",
        "additional_origins",
        "allowed_user_oids",
        "admin_emails",
        "mail_sync_folders",
        "internal_domains",
        "llm_excluded_sensitivity",
        "auto_record_skip_keywords",
        mode="before",
    )
    @classmethod
    def _split_csv(cls, v: object) -> object:
        if isinstance(v, str):
            return [item.strip() for item in v.split(",") if item.strip()]
        return v

    @model_validator(mode="after")
    def _check_production_safety(self) -> Settings:
        if self.app_env in ("staging", "production"):
            missing = (
                []
                if (self.link_login_enabled or self.password_login_enabled)
                and not self.entra_configured
                else [n for n in ("entra_tenant_id", "entra_client_id") if not getattr(self, n)]
            )
            if not (self.token_encryption_key or self.key_vault_url):
                missing.append("token_encryption_key or key_vault_url")
            if self.key_vault_url and not (self.token_encryption_key or self.approval_signing_key):
                missing.append("approval_signing_key (needed when only Key Vault is configured)")
            if missing:
                raise ValueError(f"Missing required settings for {self.app_env}: {missing}")
            if not (self.admin_emails or self.allowed_user_emails or self.allowed_user_oids):
                raise ValueError("Set ADMIN_EMAILS (or ALLOWED_USER_EMAILS) outside local/test")
            if (
                self.entra_client_secret
                and not self.entra_client_cert_path
                and not self.entra_allow_client_secret
            ):
                raise ValueError(
                    "Use a certificate credential (ENTRA_CLIENT_CERT_PATH) outside local"
                )
            if not self.session_cookie_secure:
                raise ValueError("SESSION_COOKIE_SECURE must be true outside local/test")
        if self.session_cookie_secure and not self.session_cookie_name.startswith("__Host-"):
            # The __Host- prefix makes browsers refuse the cookie unless it is Secure, for this
            # exact host and path "/": it can't be planted by another subdomain or over http.
            self.session_cookie_name = "__Host-" + self.session_cookie_name
        return self

    # --- Derived -----------------------------------------------------------
    @property
    def anthropic_headers(self) -> dict[str, str]:
        ws = self.anthropic_workspace_id
        return {"anthropic-workspace-id": ws} if ws else {}

    @property
    def entra_configured(self) -> bool:
        return bool(self.entra_tenant_id and self.entra_client_id)

    @property
    def authority(self) -> str:
        return f"https://login.microsoftonline.com/{self.entra_tenant_id}"

    def origin_allowed(self, origin: str) -> bool:
        """Whether a browser Origin is this app: PUBLIC_BASE_URL or one of ADDITIONAL_ORIGINS."""
        got = _origin_key(origin)
        return got is not None and any(
            got == _origin_key(o) for o in [self.public_base_url, *self.additional_origins]
        )

    @property
    def oauth_redirect_uri(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/api/v1/auth/callback"

    @property
    def webhook_notification_url(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/api/v1/webhooks/graph"

    @property
    def webhook_lifecycle_url(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/api/v1/webhooks/graph/lifecycle"

    def is_user_allowed(self, *, oid: str | None, email: str | None) -> bool:
        if not self.allowed_user_emails and not self.allowed_user_oids:
            # Open only in local/test; the validator blocks this configuration elsewhere.
            return self.app_env in ("local", "test")
        if oid and oid in self.allowed_user_oids:
            return True
        allowed = {e.lower() for e in self.allowed_user_emails}
        return email is not None and email.lower() in allowed


@lru_cache
def get_settings() -> Settings:
    return Settings()
