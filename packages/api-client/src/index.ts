// Same-origin API client. The session lives in an httpOnly cookie set by FastAPI; state-changing
// requests must echo the CSRF token returned by /api/v1/auth/me.

export type Me = {
  id: string;
  email: string;
  display_name: string | null;
  role: "admin" | "member";
  has_password?: boolean;
  microsoft_connected?: boolean;
  /** "desktop" for sessions opened through the paired desktop app. */
  client?: "desktop" | "web";
  /** Members on the website when the server is desktop-only: show the download screen. */
  desktop_only?: boolean;
  /** Two-step verification (authenticator app) is on for this account. */
  mfa_enabled?: boolean;
  /** Two-step verification is mandatory for this account and not set up yet: show set-up first. */
  mfa_setup_required?: boolean;
  /** Web sessions are signed out after this many minutes without user input. */
  idle_minutes?: number;
  csrf_token: string;
};

/** Result of the first sign-in step (email + password). */
export type PasswordLoginResult = { status: "ok" } | { status: "mfa_required"; challenge: string };

export type MfaStatus = {
  enabled: boolean;
  /** Mandatory for this account: it can't be turned off. */
  required: boolean;
  recovery_codes_left: number;
  enabled_at: string | null;
};

export type MfaSetup = { secret: string; otpauth_uri: string; qr_svg: string };

/** Which fields the "Confirm it's you" dialog should ask for. */
export type ReauthNeeds = { password: boolean; code: boolean };

export type LibraryDocument = {
  id: string;
  filename: string;
  media_type: string;
  kind: "pdf" | "docx" | "xlsx" | "pptx" | "text" | "image";
  size_bytes: number;
  pages: number | null;
  text_chars: number;
  readable: boolean;
  conversation_id: string | null;
  created_at: string | null;
};

export type AccessRole = "admin" | "member";
export type AccessStatus = "invited" | "active" | "suspended";

export type AccessUser = {
  id: string;
  email: string;
  role: AccessRole;
  status: AccessStatus;
  source: "admin" | "config";
  note: string | null;
  bootstrap: boolean;
  invited_by: string | null;
  created_at: string;
  last_login_at: string | null;
  name: string | null;
  principal_id: string | null;
  active_devices: number;
  has_password: boolean;
  mfa_enabled?: boolean;
  /** Which AI model this person's chat uses (set by them or an administrator). */
  ai: AiChoice;
};

/**
 * Where a person's chat goes: the organisation's Claude account, Claude with their own API key,
 * one of the organisation's OpenAI-compatible endpoints, or the person's own OpenAI-compatible
 * endpoint ("custom"). Keys are write-only: only the last four characters (`key_hint`) ever come
 * back.
 */
export type AiProviderKind = "org" | "anthropic" | "endpoint" | "custom";

/** A person's own OpenAI-compatible endpoint (provider "custom"). */
export type AiCustom = { base_url: string; model: string; tools: boolean };

/** A change a person asked for in Settings; nothing changes until an administrator approves it. */
export type AiRequest = {
  provider: AiProviderKind;
  endpoint_id: string | null;
  base_url: string | null;
  model: string | null;
  tools: boolean | null;
  has_key: boolean;
  key_hint: string | null;
  requested_at: string;
};

export type AiChoice = {
  provider: AiProviderKind;
  endpoint_id: string | null;
  /** Set for provider "custom". */
  custom: AiCustom | null;
  has_key: boolean;
  key_hint: string | null;
  set_by: "admin" | "user" | null;
  /** A pending request (waiting for an administrator), or null. */
  request: AiRequest | null;
};

/**
 * `api_key`: a new key; "" removes the stored one; omitted keeps it (changing provider clears it).
 * `base_url`, `model`, `tools`: provider "custom" only.
 */
export type AiChoiceUpdate = {
  provider: AiProviderKind;
  endpoint_id?: string | null;
  base_url?: string;
  model?: string;
  tools?: boolean;
  api_key?: string;
};

export type MyAi = AiChoice & {
  /** The server has an organisation Claude account configured. */
  org_available: boolean;
  endpoints: { id: string; name: string; model: string }[];
};

/** An organisation's OpenAI-compatible model endpoint (vLLM, Ollama, LM Studio, a gateway…). */
export type AiEndpoint = {
  id: string;
  name: string;
  base_url: string;
  model: string;
  /** The model can call tools (mail, calendar, documents). */
  tools: boolean;
  has_key: boolean;
  key_hint: string | null;
};

export type AiEndpointInput = { name: string; base_url: string; model: string; api_key?: string; tools?: boolean };

export type AiTestResult = { ok: boolean; message: string };

/** The model chat uses for me; with an endpoint there's no model to pick in chat. */
export type ChatProviderInfo = { kind: AiProviderKind; label: string; available: boolean };

export type AuditEvent = {
  id: number;
  ts: string;
  action: string;
  actor_type: string;
  user: string | null;
  target: string | null;
  details: Record<string, unknown> | null;
};

export type CalendarEvent = {
  id: string;
  subject: string | null;
  start: string;
  end: string | null;
  is_all_day: boolean | null;
  is_cancelled: boolean | null;
  location: string | null;
  join_url: string | null;
  response: string | null;
  web_link: string | null;
  attendees: { name: string | null; email: string | null }[];
};

export type MailSummary = {
  id: string;
  subject: string | null;
  from: string | null;
  from_email: string | null;
  received: string;
  preview: string | null;
  is_read: boolean | null;
  importance: string | null;
  inference: string | null;
  web_link: string | null;
};

export type SourceStatus = {
  connected: boolean;
  items: number;
  realtime: boolean;
  backfill_complete: boolean;
  last_synced_at: string | null;
  errors: string[];
  cursors: string[];
};

export type Citation = {
  id: string;
  source: string;
  subject: string | null;
  occurred_at: string;
  web_link: string | null;
  /** Where it opens in this app, e.g. a meeting page at the cited moment ("…#t=750"). */
  app_link?: string | null;
  author: string | null;
};

export type ApiTokenInfo = {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  created_at: string | null;
  expires_at: string | null;
  last_used_at: string | null;
};

/** Admin console: AI usage per person (UTC day or month). */
export type AdminUsageRow = {
  principal_id: string;
  email: string | null;
  name: string | null;
  replies: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  /** Chat plus background work, estimated. */
  cost_usd: number;
  background_cost_usd: number;
  /** This month's spend on the organisation's key (null for "today"). */
  allowance_spent_usd?: number | null;
};
export type AdminUsage = {
  period: "today" | "month";
  since: string;
  people: AdminUsageRow[];
  totals: { replies: number; input_tokens: number; output_tokens: number; cost_usd: number };
  /** Each person's monthly AI allowance on the organisation's key; 0 = no cap. */
  allowance_usd?: number;
};
/** This month's AI allowance on the organisation's key (cap 0 = no cap). */
/** A request for more AI allowance this month, decided by an administrator. */
export type AllowanceRequest = {
  id: string;
  month: string;
  amount_usd: number;
  reason: string | null;
  status: "pending" | "approved" | "declined";
  /** "topup" (this month only) or "raise" (a new monthly limit). */
  decision: "topup" | "raise" | null;
  granted_usd: number | null;
  note: string | null;
  created_at: string;
  decided_at: string | null;
};
/** This month's AI allowance on the organisation's key (cap 0 = no cap). */
export type AiAllowance = {
  cap_usd: number;
  spent_usd: number;
  left_usd: number | null;
  reached: boolean;
  renews_on: string;
  /** The monthly limit before top-ups, and where it comes from. */
  base_usd?: number;
  topup_usd?: number;
  source?: "default" | "custom" | "none";
  percent?: number | null;
  /** A request for more that an administrator hasn't answered yet. */
  request?: AllowanceRequest | null;
};

/** Admin console: one person's limit and spend this month. */
export type AdminAllowanceRow = {
  grant_id: string;
  principal_id: string | null;
  email: string;
  name: string | null;
  source: "default" | "custom" | "none";
  cap_usd: number | null;
  base_usd?: number;
  topup_usd?: number;
  spent_usd: number;
  percent?: number | null;
  reached?: boolean;
  request?: AllowanceRequest | null;
};
export type AdminPersonAllowance = AiAllowance & {
  grant_id: string;
  topups: { amount_usd: number; reason: string | null; created_at: string }[];
  requests: AllowanceRequest[];
};
export type SpendKind = "chat" | "meetings" | "reports" | "background";
export type SpendSummary = {
  cost_usd: number;
  org_key_cost_usd: number;
  input_tokens: number;
  output_tokens: number;
  parts: Record<SpendKind, number>;
  daily: { day: string; cost_usd: number }[];
  by_model: { model: string; cost_usd: number; input_tokens: number; output_tokens: number }[];
};
export type AdminUsageHistory = {
  month: string;
  current: boolean;
  months: string[];
  kinds: SpendKind[];
  totals: SpendSummary;
  people: {
    principal_id: string;
    grant_id: string | null;
    email: string | null;
    name: string | null;
    replies: number;
    cost_usd: number;
    org_key_cost_usd: number;
    input_tokens: number;
    output_tokens: number;
    parts: Record<SpendKind, number>;
    allowance: AdminAllowanceRow | null;
  }[];
};
export type AdminOverview = {
  people: { active: number; invited: number; suspended: number; signed_in_7d: number; admins_without_2step: number };
  spend: {
    month: string;
    this_month: SpendSummary;
    last_month_usd: number;
    last_month_to_date_usd: number;
    last_month_daily: { day: string; cost_usd: number }[];
    budget_usd: number;
    budget_percent: number | null;
  };
  limits: { default_usd: number; near: AdminAllowanceRow[]; reached: number };
  top_spenders: { grant_id: string; principal_id: string | null; email: string; name: string | null; cost_usd: number }[];
  pending: {
    allowance_requests: (AllowanceRequest & { grant_id: string; email: string; name: string | null })[];
    model_requests: number;
  };
  health: {
    transcribe_queue: number | null;
    recordings_working: number;
    recordings_failed_7d: number;
    accurate_passes_waiting: number;
    anthropic_configured: boolean;
    teams_call_detection: string;
  };
  recent_activity: { id: number; ts: string; action: string; user: string | null; target: string | null }[];
};
/** GET /admin/graph-permissions: Microsoft Graph permissions granted now, read from tokens. */
export type GraphPermissions = {
  delegated: string[];
  application: string[];
  catalog: { permission: string; kind: "delegated" | "application"; enables: string; in_use: boolean; granted: boolean }[];
};
export type OrgSettingInfo = {
  key: string;
  kind: "money" | "bool" | "int" | "words";
  label: string;
  help: string;
  min: number | null;
  max: number | null;
  value: number | boolean | string[];
  default: number | boolean | string[];
  overridden: boolean;
  updated_by: string | null;
  updated_at: string | null;
};
export type AdminDevice = {
  id: string;
  name: string;
  platform: string;
  kind: string;
  app_version: string | null;
  status: string;
  last_seen_at: string | null;
  created_at: string | null;
  revoked_at: string | null;
};
export type AdminSecurityRow = {
  grant_id: string;
  principal_id: string | null;
  email: string;
  name: string | null;
  role: AccessRole;
  status: "active" | "invited" | "suspended";
  mfa_enabled: boolean;
  has_password: boolean;
  microsoft: boolean;
  last_login_at: string | null;
  sessions: number;
  devices: number;
};
export type AdminRecording = {
  id: string;
  owner: string;
  origin: string;
  status: string;
  error: string | null;
  created_at: string;
  updated_at: string;
  duration_seconds: number | null;
  has_audio: boolean;
  /** The accurate second transcription: "pending", "done", "failed", "skipped" or null. */
  accurate_pass: string | null;
  can_retry: boolean;
};
export type AuditFilter = {
  scope?: "access" | "all";
  user?: string;
  action?: string;
  since?: string;
  until?: string;
  before?: number;
  limit?: number;
};
export type AdminApiToken = ApiTokenInfo & { owner_email: string; owner_name: string | null; revoked_at: string | null };

export type WebhookInfo = {
  id: string;
  name: string;
  /** Only the host: the full URL is a credential (Slack) and is never sent back. */
  host: string;
  format: "json" | "slack";
  events: string[];
  last_sent_at: string | null;
  last_status: string | null;
};

export type Integrations = {
  tokens: ApiTokenInfo[];
  webhooks: WebhookInfo[];
  api_tokens_enabled: boolean;
  webhooks_enabled: boolean;
  webhook_events: string[];
  mcp_url: string;
};

export type MeetingShare = { id: string; email: string; include_transcript: boolean; created_at: string | null };

export type SharedReportSummary = {
  id: string;
  subject: string | null;
  start: string;
  end?: string | null;
  owner: string;
  has_digest: boolean;
  include_transcript: boolean;
};

export type SharedReport = {
  id: string;
  subject: string | null;
  start: string;
  end: string | null;
  owner: string;
  attendees: (string | null)[];
  digest: Omit<MeetingDigest, "follow_up_email"> | null;
  transcripts: { id: string; text: string }[];
};

export type ChatMessage = {
  role: "user" | "assistant";
  text: string;
  citations: Record<string, Citation>;
  kind?: "notice";
  task_id?: string | null;
  attachments?: { id: string; filename: string }[];
};

/** The day's summary cards (GET /chat/home), built from the person's data with no AI call;
 *  the Today page uses the headline. */
export type HomeCardKey = "brief" | "commitments" | "todo" | "planner";

export type HomeCard = {
  key: HomeCardKey;
  title: string;
  count: number;
  preview: string[];
  empty: boolean;
  overdue?: number;
  clashes?: number;
  replies?: number;
  stale?: boolean;
  date?: string;
};

export type ChatHome = { cards: HomeCard[]; headline: string | null };

export type ConversationSummary = { id: string; title: string | null; updated_at: string };

export type KnowledgeCategory = "preference" | "person" | "project" | "goal" | "fact";

export type KnowledgeFact = {
  id: string;
  category: KnowledgeCategory;
  content: string;
  source: "agent" | "user";
  pinned: boolean;
  conversation_id: string | null;
  created_at: string | null;
  updated_at: string | null;
};

export type SituationDevice = {
  id: string;
  name: string;
  platform: string;
  kind: string;
  online: boolean;
  computer_control: boolean;
  unhinged: boolean;
};

export type SituationTask = {
  id: string;
  title: string;
  state: string;
  device: string | null;
  updated_at: string | null;
  summary: string;
};

export type AttentionItem = {
  kind: "approval" | "task" | "device";
  tone: "warn" | "live" | "good" | "bad" | "muted";
  title: string;
  detail: string | null;
  link: string;
};

export type Briefing = {
  greeting: string;
  situation: {
    devices: SituationDevice[];
    active_tasks: SituationTask[];
    recent_tasks: SituationTask[];
    approvals: { id: string; summary: string; tool: string }[];
    microsoft_connected: boolean;
  };
  attention: AttentionItem[];
  memory_count: number;
};

/** Which model tier answered a chat message (see the `route` chat event). */
export type RouteTier = "local" | "light" | "standard" | "deep";

export type ChatEvent =
  | { type: "conversation"; data: { id: string; title: string } }
  | { type: "route"; data: { tier: RouteTier; model: string | null } }
  | { type: "text"; data: { text: string } }
  | { type: "tool_start"; data: { name: string } }
  | { type: "tool_end"; data: { name: string } }
  | { type: "done"; data: { citations: Record<string, Citation> } }
  | { type: "error"; data: { message: string } }
  | { type: "approval"; data: ApprovalCard }
  | { type: "memory"; data: { action: "saved" | "updated" | "forgotten"; content: string } }
  | { type: "task"; data: Task }
  | { type: "document"; data: LibraryDocument };

export type ApprovalCard = {
  id: string;
  tool: string;
  summary: string;
  warnings: string[];
  payload: Record<string, unknown>;
};

export type SourceName = "mail" | "calendar" | "teams_chat" | "teams_channel" | "transcript" | "call";

export type Brief = { date: string; content: string; citations: Record<string, Citation>; created_at: string };

export type TriageItem = {
  id: string;
  source: string;
  subject: string | null;
  from: string | null;
  received: string;
  summary: string | null;
  score: number;
  priority: string;
  category: string | null;
  risk_flags: string[];
  web_link: string | null;
};

export type Triage = Record<"needs_reply" | "important" | "fyi" | "low", TriageItem[]>;

export type MeetingSummary = {
  id: string;
  /** "calendar", or "adhoc_meeting" for a conversation recorded without a calendar event. */
  source?: string;
  subject: string | null;
  start: string;
  end: string | null;
  is_cancelled: boolean | null;
  is_online: boolean;
  join_url: string | null;
  location: string | null;
  response: string | null;
  web_link: string | null;
  attendees: MeetingAttendee[];
  transcript_status: string | null;
  has_prep: boolean;
  has_digest: boolean;
  /** All-day calendar entries (holidays, out of office). */
  is_all_day?: boolean;
  /** Outlook's free/busy: "busy", "tentative", "free", "oof", "workingElsewhere". */
  show_as?: string | null;
  organizer?: { name: string | null; email: string | null } | null;
};

export type MeetingAttendee = {
  name: string | null;
  email: string | null;
  /** Reply to the invitation: "accepted", "tentativelyAccepted", "declined", "none"... */
  response?: string | null;
  is_organizer?: boolean;
};

export type PrepPack = {
  summary: string;
  suggested_objective: string;
  attendees: { name: string; context: string }[];
  open_items: { description: string; source_id: string | null }[];
  talking_points: string[];
  risks: string[];
  /** Recurring meetings: the previous session in one or two sentences. */
  last_time?: string | null;
  /** Recurring meetings: action items and questions still open from last time. */
  carried_over?: string[];
  sources?: Record<string, Citation>;
};

export type MeetingDigest = {
  summary: string;
  decisions: { description: string; decided_by: string | null }[];
  action_items: { owner_name: string | null; owner_is_ceo: boolean; description: string; due_date: string | null }[];
  open_questions: string[];
  follow_up_email: { subject: string; body: string };
  /** Detailed notes by topic, in order (digests from 2026-12-18). */
  notes?: { topic: string; start: string | null; points: string[] }[];
  /** Topics in order with the transcript timestamp where each starts (digests from 2026-12-08). */
  chapters?: { start: string; title: string }[];
  key_questions?: { question: string; answered: boolean; answer: string | null }[];
};

export type MeetingDetail = MeetingSummary & {
  body: string;
  prep: PrepPack | null;
  prep_generated_at: string | null;
  digest: MeetingDigest | null;
  digest_generated_at: string | null;
  transcripts: {
    id: string;
    subject: string | null;
    excerpt: string;
    /** The whole transcript ("[mm:ss] Speaker: text" lines), on servers with recordings. */
    text?: string;
    recording_id?: string | null;
    /** Uploads: "pending" while the accurate transcription runs, then "done" or "failed". */
    accuracy?: "pending" | "done" | "failed" | null;
  }[];
  recordings?: Recording[];
  /** Only for the meeting's owner, and only after they turned analytics on. */
  analytics?: MeetingAnalytics | null;
  analytics_enabled?: boolean;
  related: (Citation & { snippet: string })[];
};

/** A meeting recorded by the desktop app or uploaded as a file; transcribed on the server. */
export type Recording = {
  id: string;
  origin: "desktop" | "browser" | "upload";
  title: string | null;
  status: "recording" | "uploaded" | "transcribing" | "done" | "failed" | "deleted";
  started_at: string;
  ended_at: string | null;
  duration_seconds: number | null;
  has_audio: boolean;
  meeting_id: string | null;
  transcript_item_id: string | null;
  error: string | null;
};

/** A recording made in the browser, uploaded in pieces while it runs (POST /recordings/live). */
export type LiveRecording = Recording & {
  /** Largest chunk the server accepts, in bytes. */
  chunk_max_bytes: number;
};

/** "What did I miss?" during a live recording: a summary of its last minutes (a server job). */
export type CatchUpJob = {
  status: "queued" | "working" | "done" | "failed";
  summary?: string | null;
  error?: string | null;
};

/** Meetings the browser recorder may offer to record as they start (the desktop app records
 * them by itself). `action` follows the person's recording settings. */
/** Whether Teams shows the person in a call (the browser records calls by it). */
export type CallStatus = {
  /** Their "when a meeting starts" setting, within the organisation's rules. */
  mode: "auto" | "ask" | "off";
  available: boolean;
  in_call?: boolean;
  activity?: string | null;
  /** When not available: "off", "permission_missing" (Presence.Read.All not granted), "no_microsoft_account", "unavailable". */
  reason?: string;
};

export type LiveRecordingSchedule = {
  mode: "auto" | "ask" | "off";
  /** Ad hoc conversation detection setting (used by the desktop app). */
  adhoc?: unknown;
  refresh_seconds: number;
  meetings: {
    id: string;
    title: string | null;
    start: string;
    end: string;
    action: "auto" | "ask" | "skip";
    external: boolean;
  }[];
};

/** The awareness core (backend app.mind): background thoughts and what was noticed. */
export type MindThought = {
  id: string;
  kind: "observation" | "concern" | "intention" | "question";
  text: string;
  salience: number;
  event_ids: number[];
  surfaced: boolean;
  dismissed: boolean;
  created_at: string;
  /** "rules": written by the built-in reasoner (no model); "model": by the light model. */
  source: "rules" | "model";
  rule: string | null;
  confidence: number | null;
  situation_id: string | null;
  /** What became of it; "merged" means the model folded it into a combined thought. */
  outcome: "dismissed" | "acted" | "opened" | "ignored" | "merged" | null;
  why: MindWhy;
};

/** Why a thought was thought (backend app.mind.loop). */
export type MindWhy = {
  by?: "rules" | "model";
  rule?: string;
  confidence?: number;
  situation?: string | null;
  focus?: string[];
  adjustments?: string[];
  events?: { kind: string; subject: string; importance: number; reasons: string[] }[];
  rule_text?: string;
  voiced_by?: string;
  merged?: string[];
  merged_into?: string;
};

/** How a situation scored for focus (backend app.mind.focus). */
export type MindFocusWhy = {
  score?: number;
  salience?: number;
  urgency?: number;
  goal?: number;
  novelty?: number;
  goals?: string[];
  reasons?: string[];
};

/** Live events bound together because they share a person, organisation, task, meeting or thread. */
export type MindSituation = {
  id: string;
  title: string;
  salience: number;
  kinds: string[];
  event_ids: number[];
  status: "open" | "closed";
  opened_at: string;
  updated_at: string;
  /** 1..4 while in focus; null in the background. */
  focus_rank: number | null;
  focus_score: number;
  focused_at: string | null;
  why: MindFocusWhy;
};

/** Something the person is in the middle of (backend app.mind.goals). */
export type MindGoal = { id: string; kind: "commitment" | "meeting" | "task"; label: string };

/** How useful a rule's notes have been (backend app.mind.feedback). */
export type MindRuleScore = {
  rule: string;
  label: string;
  acted: number;
  opened: number;
  ignored: number;
  dismissed: number;
  notes: number;
  score: number;
  /** Too few settled notes yet for the score to count. */
  learning: boolean;
  /** Marked quieter by the nightly reflection. */
  quiet: boolean;
};

/** What is normal for the person (backend app.mind.beliefs). */
export type MindBaselines = {
  days: number;
  mail_per_hour: { wd: number[]; we: number[] };
  approval_hours: { n: number; median?: number; p90?: number };
  task_minutes: { n: number; median?: number; p90?: number };
  brief_days_of_7: number;
  preps_14d: number;
  computed_at: string;
};

export type MindEvent = {
  id: number;
  kind: string;
  subject: string;
  salience: number;
  reasons: string[];
  occurred_at: string;
  appraised: boolean;
};

/** A reminder or watch the assistant is keeping (backend app.mind.intentions). */
export type MindPromise = {
  id: string;
  kind: "reminder" | "watch" | "self_check";
  text: string;
  due_at: string | null;
  watch_for: string[];
  expires_at: string | null;
  task_goal: string | null;
  origin: "chat" | "mind";
  status: "open" | "done" | "cancelled" | "expired";
  result: string | null;
  created_at: string;
  fired_at: string | null;
};

/** One remembered meeting, conversation or finished task (backend app.mind.reflection). */
export type MindEpisode = {
  id: string;
  kind: "meeting" | "conversation" | "task";
  title: string;
  summary: string;
  people: string[];
  day: string;
  when: string;
  occurred_at: string;
  by_model: boolean;
};

/** A lesson from a reflection: what to do differently, or a preference the person made clear. */
export type MindLesson = { kind: "about_me" | "about_user"; source: "rules" | "model"; text: string };

/** The mind's diary: one entry per day. */
export type MindReflection = {
  id: string;
  day: string;
  summary: string;
  lessons: MindLesson[];
  quiet_rules: string[];
  complete: boolean;
  by_model: boolean;
  episodes: number;
};

export type MindReflect = {
  day: string;
  episodes: number;
  lessons: number;
  facts: number;
  model: boolean;
  skipped: string | null;
  cost_usd: number;
};

export type MindState = {
  goals: MindGoal[];
  rules: MindRuleScore[];
  baselines: MindBaselines | null;
  diary: MindReflection[];
  episodes: MindEpisode[];
  reflect_hour: number;
  enabled: boolean;
  autonomy: "suggest" | "ask" | "auto";
  promises: MindPromise[];
  thinking_available: boolean;
  pulse_minutes: number;
  think_threshold: number;
  budget_usd: number;
  spent_today_usd: number;
  thoughts: MindThought[];
  situations: MindSituation[];
  events: MindEvent[];
};

export type MindPulse = {
  noticed: number;
  kept: number;
  situations: number;
  focus: number;
  thoughts: number;
  by_rules: number;
  voiced: number;
  merged: number;
  alerts: number;
  skipped: string | null;
};

export type Commitment = {
  id: string;
  direction: "i_owe" | "owed_to_me";
  description: string;
  counterparty: string | null;
  due_date: string | null;
  status: "open" | "done" | "dismissed";
  origin: string;
  confidence: number | null;
  source: { id: string; subject: string | null; web_link: string | null; source: string; occurred_at?: string | null } | null;
  created_at: string;
  /** Detail fields (added for the two-pane commitments page; absent from older servers). */
  counterparty_email?: string | null;
  user_edited?: boolean;
  /** The meeting it came from; `id` is the calendar item id that /app/meetings/<id> uses. */
  meeting?: { id: string; subject: string | null; starts_at: string | null } | null;
  updated_at?: string | null;
  completed_at?: string | null;
};

export type Approval = {
  id: string;
  tool: string;
  summary: string;
  rationale: string | null;
  warnings: string[];
  payload: Record<string, unknown>;
  edited: boolean;
  status: string;
  created_at: string;
  expires_at: string;
  decided_at: string | null;
  result: Record<string, unknown> | null;
  error: string | null;
  reject_reason: string | null;
  source_item_ids: string[];
  task_id?: string | null;
  conversation_id?: string | null;
};

export type Notification = {
  id: string;
  kind: string;
  title: string;
  body: string | null;
  link: string | null;
  read: boolean;
  created_at: string;
};

/** Pushed on the live socket the moment a notification is created. */
export type NotificationEvent = {
  id: string;
  /** e.g. "task_completed", "task_failed", "approval", "report". */
  kind: string;
  title: string;
  body: string | null;
  link: string | null;
  created_at: string;
};

export type Preferences = {
  timezone: string;
  brief_time: string | null;
  vip_emails: string[];
  brief_email: boolean;
  /** Meeting analytics + private speaking coach (off until turned on). */
  meeting_analytics?: boolean;
  /** Cost of one attendee-hour for "meeting cost"; 0 hides it. */
  meeting_hourly_cost?: number;
  /** When a meeting starts, the desktop app does nothing, asks to record, or records. */
  auto_record?: "off" | "ask" | "auto";
  /** Meetings whose title contains one of these are never offered for recording. */
  auto_record_skip?: string[];
  /** The organisation's limits (read-only). */
  auto_record_policy?: { allow_auto: boolean; external_ask: boolean; skip_keywords: string[] };
};

export type MeetingAnalytics = {
  speakers: {
    speaker: string;
    talk_seconds: number;
    talk_share: number;
    words: number;
    words_per_minute: number | null;
    turns: number;
    questions: number;
    longest_turn_seconds: number;
  }[];
  meeting: {
    duration_minutes: number;
    speakers: number;
    questions: number;
    longest_monologue: { speaker: string; seconds: number };
    late_start_minutes?: number;
    cost?: number;
    cost_people?: number;
  };
  coach: {
    speaker: string;
    talk_share: number;
    words_per_minute: number | null;
    fillers_per_100_words: number;
    fillers: Record<string, number>;
    questions_asked: number;
    longest_turn_seconds: number;
    tips: string[];
  } | null;
};

export type TeamsListing = {
  teams: { id: string; name: string | null; channels: { id: string; name: string | null; membership: string | null; opted_in: boolean }[] }[];
};

// --- Phase 6: tasks, devices, live events -----------------------------------------------
export type TaskState =
  | "created"
  | "planning"
  | "ready"
  | "running"
  | "awaiting_approval"
  | "paused"
  | "failed"
  | "retry"
  | "completed"
  | "rejected"
  | "cancelled";

export type TaskAutonomy = "auto" | "ask_plan";

export type TaskPlan = { summary: string; steps: { description: string; tool_hint: string | null }[] };

export type Task = {
  id: string;
  title: string;
  goal: string;
  state: TaskState;
  device_id: string | null;
  autonomy: TaskAutonomy | string;
  plan: TaskPlan | null;
  usage: { steps: number; tokens: number; cost_usd?: number };
  budget: { max_steps: number; max_seconds: number; max_cost_usd?: number };
  error: string | null;
  result: { summary: string } | null;
  paused_reason: string | null;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
  /** The chat that started the task, when the server reports it. */
  conversation_id?: string | null;
};

export type TaskStep = {
  id: string;
  index: number;
  kind: "plan" | "tool" | "message" | "approval";
  tool: string | null;
  state: "pending" | "running" | "done" | "failed" | "awaiting_approval" | "skipped";
  summary: string | null;
  error: string | null;
  approval_id: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export type TaskEvent = { id: string; type: string; data: Record<string, unknown>; created_at: string };

export type TaskDetail = Task & { steps: TaskStep[]; events: TaskEvent[] };

export const ACTIVE_TASK_STATES: TaskState[] = [
  "created",
  "planning",
  "ready",
  "running",
  "awaiting_approval",
  "paused",
  "failed",
  "retry",
];

export type DevicePlatform = "macos" | "windows" | "linux" | "android" | "ios" | "wearos";

export type Device = {
  id: string;
  name: string;
  platform: DevicePlatform;
  kind: "desktop" | "mobile" | "watch";
  status: "active" | "revoked";
  online: boolean;
  last_seen_at: string | null;
  app_version: string | null;
  created_at: string;
};

// --- Reports and usage ------------------------------------------------------------------
export type ReportKind = "morning" | "afternoon" | "manual" | "weekly";

export type ReportStats = {
  completed_tasks: number;
  pending_tasks: number;
  approvals_pending: number;
  conversations: number;
  documents_created: number;
  memories_added: number;
  // Weekly meetings digest
  meetings?: number;
  decisions?: number;
  open_actions?: number;
  overdue?: number;
};

export type Report = {
  id: string;
  kind: ReportKind;
  title: string;
  period_start: string;
  period_end: string;
  created_at: string;
  markdown: string;
  stats: ReportStats;
  model: string | null;
};

export type Usage = {
  requests: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cost_usd: number;
  /** Replies answered by each tier. */
  by_tier: Record<RouteTier, number>;
};

/** This month's AI spend by kind, in USD (servers from 2026-12-18). */
export type UsageParts = { chat: number; reports: number; meetings: number; background: number };

/** Messages pushed on the /api/v1/ws socket. */
export type LiveEvent =
  | { type: "task.updated"; data: Task }
  | { type: "task.event"; data: { task_id: string; event: TaskEvent } }
  | { type: "approval.created"; data: Record<string, unknown> }
  | { type: "notification"; data: NotificationEvent }
  | { type: "device.status"; data: { device_id: string; online: boolean } }
  | { type: "microsoft.connected"; data: { email: string } }
  /** New mail, meetings or chats were synced: the Today page refreshes. */
  | { type: "today.changed"; data: { items: number } }
  | { type: "report.created"; data: { id: string; title: string } }
  | {
      type: "conversation.notice";
      data: { conversation_id: string; text: string; task_id: string; state: string };
    }
  | { type: "conversation.updated"; data: { conversation_id: string; client_id: string | null } };

/**
 * WebSocket URL for live events. In local development the page is served by Next.js on :3000,
 * whose rewrites don't proxy WebSockets, so connect straight to the API on :8000 (the session
 * cookie is host-scoped, so it is still sent). Everywhere else use the same origin (Nginx
 * proxies the upgrade).
 */
export function liveEventsUrl(loc: { protocol: string; hostname: string; host: string; port: string }): string {
  const scheme = loc.protocol === "https:" ? "wss" : "ws";
  if (loc.port === "3000" && (loc.hostname === "localhost" || loc.hostname === "127.0.0.1")) {
    return `ws://${loc.hostname}:8000/api/v1/ws`;
  }
  return `${scheme}://${loc.host}/api/v1/ws`;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown,
  ) {
    super(`API ${status}`);
  }
}

let csrfToken: string | null = null;

/** `detail` of the error thrown when the user cancels the "Confirm it's you" dialog. */
export const REAUTH_CANCELLED = "reauth_cancelled";

type ReauthHandler = () => Promise<boolean>;
let reauthHandler: ReauthHandler | null = null;
let reauthPending: Promise<boolean> | null = null;
const mfaSetupListeners = new Set<() => void>();

/**
 * Register the UI that confirms it's you when the server answers 401 "reauth_required" (a
 * sensitive action needs a fresh password/code check). It resolves true once confirmed; the
 * original request is then retried once. Returns an unregister function.
 */
export function onReauthRequired(handler: ReauthHandler): () => void {
  reauthHandler = handler;
  return () => {
    if (reauthHandler === handler) reauthHandler = null;
  };
}

/** Called whenever any call is refused with 403 "mfa_setup_required". Returns an unsubscribe. */
export function onMfaSetupRequired(listener: () => void): () => void {
  mfaSetupListeners.add(listener);
  return () => {
    mfaSetupListeners.delete(listener);
  };
}

/** Several requests may need the check at once: ask only once and share the answer. */
function confirmItsYou(): Promise<boolean> {
  if (!reauthHandler) return Promise.resolve(false);
  if (!reauthPending) {
    reauthPending = reauthHandler()
      .catch(() => false)
      .finally(() => {
        reauthPending = null;
      });
  }
  return reauthPending;
}

function headersFor(method: string, init: RequestInit): Headers {
  const headers = new Headers(init.headers);
  if (method !== "GET" && csrfToken) headers.set("X-CSRF-Token", csrfToken);
  // FormData bodies set their own multipart boundary.
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type"))
    headers.set("Content-Type", "application/json");
  return headers;
}

async function failure(res: Response): Promise<ApiError> {
  let detail: unknown = null;
  try {
    detail = (await res.json()).detail;
  } catch {
    /* non-JSON error body */
  }
  if (res.status === 403 && detail === "mfa_setup_required") mfaSetupListeners.forEach((l) => l());
  return new ApiError(res.status, detail);
}

/**
 * Behind the Microsoft Entra application proxy, the proxy's own sign-in for this site expires
 * from time to time. Background requests are then redirected to login.microsoftonline.com, which
 * the browser refuses to follow (cross-origin), so they fail with a network error and the page
 * stops working. A full page load lets Entra renew the sign-in (usually without asking) and
 * return here. Reloads at most once a minute, and only when a redirect is what's in the way
 * (not when the network is simply down).
 */
const SIGN_IN_RELOAD_KEY = "cos.signInReloadAt";
const SIGN_IN_RELOAD_GAP_MS = 60_000;
let signInCheck: Promise<void> | null = null;
let signInReloadBlocker: (() => boolean) | null = null;

/**
 * While `blocked()` returns true, an expired proxy sign-in does not reload the page (the browser
 * meeting recorder keeps unsent audio in memory; a reload would lose it). Returns an unregister
 * function.
 */
export function blockSignInReload(blocked: () => boolean): () => void {
  signInReloadBlocker = blocked;
  return () => {
    if (signInReloadBlocker === blocked) signInReloadBlocker = null;
  };
}

export function recoverProxySignIn(): Promise<void> {
  if (typeof window === "undefined") return Promise.resolve();
  signInCheck ??= (async () => {
    try {
      const probe = await fetch("/api/v1/auth/me", { credentials: "same-origin", redirect: "manual", cache: "no-store" });
      if (probe.type !== "opaqueredirect") return;
      if (signInReloadBlocker?.()) return;
      let last = 0;
      try {
        last = Number(window.sessionStorage.getItem(SIGN_IN_RELOAD_KEY) ?? 0);
        if (Date.now() - last < SIGN_IN_RELOAD_GAP_MS) return;
        window.sessionStorage.setItem(SIGN_IN_RELOAD_KEY, String(Date.now()));
      } catch {
        /* storage unavailable: still reload once */
      }
      window.location.reload();
    } catch {
      /* offline: nothing to renew */
    } finally {
      signInCheck = null;
    }
  })();
  return signInCheck;
}

/** fetch, checking for an expired proxy sign-in when the request fails at the network level. */
async function send(path: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(path, init);
  } catch (err) {
    void recoverProxySignIn();
    throw err;
  }
}

async function request<T>(path: string, init: RequestInit = {}, retried = false): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const res = await send(path, {
    ...init,
    method,
    headers: headersFor(method, init),
    credentials: "same-origin",
  });
  if (!res.ok) {
    const err = await failure(res);
    if (err.status === 401 && err.detail === "reauth_required") {
      // Not a signed-out session: the action needs a fresh check. Ask, then retry once.
      if (!retried && (await confirmItsYou())) return request<T>(path, init, true);
      if (!retried) throw new ApiError(401, REAUTH_CANCELLED);
    }
    throw err;
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/** POST and parse a Server-Sent Events response, calling onEvent for each event. */
async function streamEvents(path: string, body: unknown, onEvent: (e: ChatEvent) => void) {
  const init: RequestInit = { method: "POST", body: JSON.stringify(body) };
  const res = await send(path, {
    ...init,
    headers: headersFor("POST", init),
    credentials: "same-origin",
  });
  if (!res.ok || !res.body) throw await failure(res);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const raw = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      let type = "message";
      let data = "";
      for (const line of raw.split("\n")) {
        if (line.startsWith("event: ")) type = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (data) onEvent({ type, data: JSON.parse(data) } as ChatEvent);
    }
  }
}

const browserTz = () => Intl.DateTimeFormat().resolvedOptions().timeZone;

export const api = {
  async me(): Promise<Me> {
    const me = await request<Me>("/api/v1/auth/me");
    csrfToken = me.csrf_token;
    return me;
  },
  logout: () => request<void>("/api/v1/auth/logout", { method: "POST" }),
  /** With `origin`: also whether sign-in is allowed from that address, and the app's address. */
  signInMethods: (origin?: string) =>
    request<{ microsoft: boolean; password: boolean; origin_ok?: boolean; public_url?: string }>(
      `/api/v1/auth/methods${origin ? `?origin=${encodeURIComponent(origin)}` : ""}`,
    ),
  /** First sign-in step; `mfa_required` means a second step with `passwordVerify` follows. */
  passwordLogin: (email: string, password: string) =>
    request<PasswordLoginResult>("/api/v1/auth/password", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  /** Second sign-in step: a 6-digit code from the authenticator app, or a recovery code. */
  passwordVerify: (challenge: string, code: string) =>
    request<{ status: "ok" }>("/api/v1/auth/password/verify", {
      method: "POST",
      body: JSON.stringify({ challenge, code }),
    }),

  // Two-step verification
  mfaStatus: () => request<MfaStatus>("/api/v1/auth/mfa"),
  mfaSetup: () => request<MfaSetup>("/api/v1/auth/mfa/setup", { method: "POST" }),
  mfaEnable: (code: string) =>
    request<{ status: "enabled"; recovery_codes: string[] }>("/api/v1/auth/mfa/enable", {
      method: "POST",
      body: JSON.stringify({ code }),
    }),
  mfaDisable: (code: string) =>
    request<{ status: string }>("/api/v1/auth/mfa/disable", { method: "POST", body: JSON.stringify({ code }) }),
  mfaRecoveryCodes: (code: string) =>
    request<{ recovery_codes: string[] }>("/api/v1/auth/mfa/recovery-codes", {
      method: "POST",
      body: JSON.stringify({ code }),
    }),
  /** What "Confirm it's you" asks for, and the check itself (never itself triggers a re-check). */
  reauthNeeds: () => request<ReauthNeeds>("/api/v1/auth/reauth", {}, true),
  reauth: (body: { password?: string; code?: string }) =>
    request<{ status: "ok"; valid_for_seconds?: number }>(
      "/api/v1/auth/reauth",
      { method: "POST", body: JSON.stringify(body) },
      true,
    ),
  graphDelegated: () => request<Record<string, unknown>>("/api/v1/diagnostics/graph/delegated"),
  graphApp: () => request<Record<string, unknown>>("/api/v1/diagnostics/graph/app"),
  webhookConfig: () => request<Record<string, string>>("/api/v1/diagnostics/webhook"),

  calendarDay: (day?: string) =>
    request<{ date: string; timezone: string; events: CalendarEvent[] }>(
      `/api/v1/calendar/day?tz=${encodeURIComponent(browserTz())}${day ? `&day=${day}` : ""}`,
    ),
  recentMail: (limit = 8) => request<{ messages: MailSummary[] }>(`/api/v1/mail/recent?limit=${limit}`),
  sources: () =>
    request<{ sources: Record<SourceName, SourceStatus>; timezone: string }>("/api/v1/sources"),
  microsoftLinkUrl: () => request<{ url: string }>("/api/v1/auth/microsoft/link-url", { method: "POST" }),
  connectMicrosoft: () => request<{ status: string }>("/api/v1/sources/microsoft/connect", { method: "POST" }),
  syncNow: (source: SourceName) =>
    request<{ status: string }>(`/api/v1/sources/${source}/sync`, { method: "POST" }),
  setTimezone: (timezone: string) =>
    request<{ timezone: string }>("/api/v1/me/preferences", {
      method: "PATCH",
      body: JSON.stringify({ timezone }),
    }),

  conversations: () =>
    request<{ conversations: ConversationSummary[] }>("/api/v1/chat/conversations"),
  renameConversation: (id: string, title: string) =>
    request<{ id: string; title: string }>(`/api/v1/chat/conversations/${id}`, { method: "PATCH", body: JSON.stringify({ title }) }),
  deleteConversation: (id: string) => request<{ status: string }>(`/api/v1/chat/conversations/${id}`, { method: "DELETE" }),
  conversation: (id: string) =>
    request<{ id: string; title: string | null; messages: ChatMessage[] }>(
      `/api/v1/chat/conversations/${id}`,
    ),
  /** `clientId`: this tab's id, echoed in `conversation.updated` so the sender can ignore it. */
  /** `model`: "auto" (the server picks per message) or an id from `chatModels()`. */
  chat: (
    message: string,
    conversationId: string | null,
    onEvent: (e: ChatEvent) => void,
    documentIds: string[] = [],
    clientId?: string,
    model: string = "auto",
  ) =>
    streamEvents(
      "/api/v1/chat",
      {
        message,
        conversation_id: conversationId,
        document_ids: documentIds,
        client_id: clientId ?? null,
        model,
      },
      onEvent,
    ),
  /** The day's summary (brief, commitments, to-do, planner) and a one-line headline. */
  chatHome: () => request<ChatHome>("/api/v1/chat/home"),
  /** With a model endpoint (`provider.kind` "endpoint") `models` is empty: nothing to choose. */
  chatModels: () =>
    request<{ default: string; models: { id: string; label: string }[]; provider?: ChatProviderInfo }>(
      "/api/v1/chat/models",
    ),

  // My AI model (Settings → AI model). A person's change is a request an administrator approves;
  // the current model keeps working meanwhile. An admin's own change applies at once
  // (`applied: true`). 422 `detail` says why a Claude key was refused (checked with Anthropic).
  myAi: () => request<MyAi>("/api/v1/me/ai"),
  /** Replaces any earlier request. */
  requestMyAi: (body: AiChoiceUpdate) =>
    request<AiChoice & { applied: boolean }>("/api/v1/me/ai", { method: "PUT", body: JSON.stringify(body) }),
  withdrawMyAiRequest: () => request<AiChoice>("/api/v1/me/ai/request", { method: "DELETE" }),
  /** Tries the current (approved) model. */
  testMyAi: () =>
    request<AiTestResult & { provider: AiProviderKind; label: string }>("/api/v1/me/ai/test", { method: "POST" }),

  // Voice input transcribed on the server (devices without speech recognition of their own)
  voice: () => request<{ server_transcription: boolean; max_seconds: number }>("/api/v1/voice"),
  transcribeVoice: (clip: Blob) => {
    const form = new FormData();
    const ext = clip.type.includes("ogg") ? "ogg" : clip.type.includes("mp4") ? "m4a" : "webm";
    form.append("audio", clip, `clip.${ext}`);
    return request<{ text: string; seconds: number; truncated: boolean }>("/api/v1/voice/transcribe", { method: "POST", body: form });
  },

  // Document library
  documents: (q = "") => request<{ documents: LibraryDocument[] }>(`/api/v1/documents${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  recordings: () => request<{ recordings: Recording[] }>("/api/v1/recordings"),
  /** Audio of a recording (same-origin, cookie-authenticated): use as an <audio> src. */
  recordingAudioUrl: (id: string) => `/api/v1/recordings/${id}/audio`,
  deleteRecording: (id: string) =>
    request<{ deleted: boolean }>(`/api/v1/recordings/${id}`, { method: "DELETE" }),
  /** Start a recording made in this browser; its audio follows in chunks (16 kHz s16le PCM,
   * interleaved; channel 0 = microphone, channel 1 = meeting sound when `channels` is 2). */
  startLiveRecording: (body: { started_at: string; title?: string; channels: 1 | 2 }) =>
    request<LiveRecording>("/api/v1/recordings/live", { method: "POST", body: JSON.stringify(body) }),
  /** One chunk of raw PCM (numbered 0, 1, 2…). Sending the same `seq` again is harmless. */
  putLiveRecordingChunk: (id: string, seq: number, data: ArrayBuffer) =>
    request<{ seq: number; stored: boolean; chunks: number }>(
      `/api/v1/recordings/live/${encodeURIComponent(id)}/chunks/${seq}`,
      { method: "PUT", body: data, headers: { "Content-Type": "application/octet-stream" } },
    ),
  /** All chunks are sent: the server assembles the audio and transcribes it. */
  completeLiveRecording: (id: string, chunkCount: number, endedAt: string) =>
    request<Recording>(`/api/v1/recordings/live/${encodeURIComponent(id)}/complete`, {
      method: "POST",
      body: JSON.stringify({ chunk_count: chunkCount, ended_at: endedAt }),
    }),
  /** Summarise the last `minutes` (1–15) of a live recording; poll liveCatchUpStatus with the job id. */
  liveCatchUp: (id: string, minutes: number) =>
    request<{ job_id: string }>(`/api/v1/recordings/live/${encodeURIComponent(id)}/catch-up`, {
      method: "POST",
      body: JSON.stringify({ minutes }),
    }),
  liveCatchUpStatus: (jobId: string) => request<CatchUpJob>(`/api/v1/recordings/live/catch-up/${encodeURIComponent(jobId)}`),
  /** Meetings starting soon, for the browser's "‹meeting› is starting — Record" prompt. */
  liveRecordingSchedule: () => request<LiveRecordingSchedule>("/api/v1/recordings/live/schedule"),
  callStatus: () => request<CallStatus>("/api/v1/recordings/live/call-status"),
  uploadRecording: (file: File, title?: string) => {
    const form = new FormData();
    form.append("file", file);
    if (title) form.append("title", title);
    return request<Recording>("/api/v1/recordings/upload", { method: "POST", body: form });
  },
  uploadDocument: (file: File, conversationId?: string | null) => {
    const form = new FormData();
    form.append("file", file);
    if (conversationId) form.append("conversation_id", conversationId);
    return request<LibraryDocument>("/api/v1/documents", { method: "POST", body: form });
  },
  deleteDocument: (id: string) => request<{ status: string }>(`/api/v1/documents/${id}`, { method: "DELETE" }),
  documentFileUrl: (id: string) => `/api/v1/documents/${id}/file`,
  /** One document; with `full`, also its extracted text as Markdown (up to 60k chars; a deck's slide outline). */
  document: (id: string, full = false) =>
    request<LibraryDocument & { text?: string }>(`/api/v1/documents/${encodeURIComponent(id)}${full ? "?full=true" : ""}`),

  // Phase 2
  meetings: (when: "upcoming" | "past", days = 7) =>
    request<{ meetings: MeetingSummary[] }>(`/api/v1/meetings?when=${when}&days=${days}`),
  /** Every meeting overlapping [start, end) (ISO date-times, at most 62 days apart), in time order. */
  meetingsBetween: (start: string, end: string) =>
    request<{ meetings: MeetingSummary[] }>(
      `/api/v1/meetings?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`,
    ),
  meeting: (id: string) => request<MeetingDetail>(`/api/v1/meetings/${id}`),
  integrations: () => request<Integrations>("/api/v1/integrations"),
  createToken: (name: string, scopes: string[], days = 90) =>
    request<ApiTokenInfo & { token: string }>("/api/v1/integrations/tokens", {
      method: "POST",
      body: JSON.stringify({ name, scopes, days }),
    }),
  revokeToken: (id: string) => request<{ revoked: boolean }>(`/api/v1/integrations/tokens/${id}`, { method: "DELETE" }),
  createWebhook: (w: { name: string; url: string; format: "json" | "slack"; events: string[] }) =>
    request<WebhookInfo & { secret: string }>("/api/v1/integrations/webhooks", { method: "POST", body: JSON.stringify(w) }),
  deleteWebhook: (id: string) => request<{ deleted: boolean }>(`/api/v1/integrations/webhooks/${id}`, { method: "DELETE" }),
  testWebhook: (id: string) =>
    request<{ status: number | null; result: string }>(`/api/v1/integrations/webhooks/${id}/test`, { method: "POST" }),
  /** 409 with detail "confirm_address:<email>" means: ask the user to type the address, then call again with it. */
  remindCommitment: (id: string, confirmEmail?: string) =>
    request<{ approval_id: string; to: string[] }>(`/api/v1/commitments/${id}/remind`, {
      method: "POST",
      body: JSON.stringify(confirmEmail ? { confirm_email: confirmEmail } : {}),
    }),
  followThrough: (id: string, opts: { recap?: boolean; next_meeting?: boolean; start?: string; end?: string } = {}) =>
    request<{
      queued: { kind: "recap" | "next_meeting"; approval_id: string; to: string[]; start?: string }[];
      skipped: { kind: string; reason: string }[];
    }>(`/api/v1/meetings/${id}/follow-through`, { method: "POST", body: JSON.stringify(opts) }),
  meetingShares: (id: string) =>
    request<{ shares: MeetingShare[]; can_share_with: string[] }>(`/api/v1/meetings/${id}/shares`),
  shareMeeting: (id: string, opts: { emails?: string[]; include_transcript?: boolean } = {}) =>
    request<{ shared_with: string[]; shares: MeetingShare[] }>(`/api/v1/meetings/${id}/shares`, {
      method: "POST",
      body: JSON.stringify(opts),
    }),
  revokeShare: (id: string, shareId: string) =>
    request<{ revoked: boolean }>(`/api/v1/meetings/${id}/shares/${shareId}`, { method: "DELETE" }),
  /** Meeting reports colleagues shared with me; with a range, only meetings overlapping it. */
  sharedWithMe: (range?: { start: string; end: string }) =>
    request<{ shared: SharedReportSummary[] }>(
      range
        ? `/api/v1/shared?start=${encodeURIComponent(range.start)}&end=${encodeURIComponent(range.end)}`
        : "/api/v1/shared",
    ),
  sharedReport: (shareId: string) => request<SharedReport>(`/api/v1/shared/${shareId}`),
  /** Queue the digest's follow-up email to internal attendees; it waits in Approvals. */
  proposeRecap: (id: string, opts: { subject?: string; body?: string; to?: string[] } = {}) =>
    request<{ approval_id: string; to: string[]; warnings: string[] }>(`/api/v1/meetings/${id}/recap`, {
      method: "POST",
      body: JSON.stringify(opts),
    }),
  generatePrep: (id: string) =>
    request<{ prep: PrepPack }>(`/api/v1/meetings/${id}/prep`, { method: "POST" }),
  teamsChannels: () => request<TeamsListing>("/api/v1/teams/channels"),
  optInChannel: (teamId: string, channelId: string, teamName: string, channelName: string) =>
    request<{ status: string }>(`/api/v1/teams/channels/${encodeURIComponent(teamId)}/${encodeURIComponent(channelId)}`, {
      method: "PUT",
      body: JSON.stringify({ team_name: teamName, channel_name: channelName }),
    }),
  optOutChannel: (teamId: string, channelId: string) =>
    request<{ status: string }>(`/api/v1/teams/channels/${encodeURIComponent(teamId)}/${encodeURIComponent(channelId)}`, {
      method: "DELETE",
    }),

  // Phase 3
  latestBrief: () => request<{ brief: Brief | null }>("/api/v1/briefs/latest"),
  generateBrief: () => request<{ brief: Brief }>("/api/v1/briefs/generate", { method: "POST" }),
  triage: (days = 7) => request<Triage>(`/api/v1/inbox/triage?days=${days}`),
  markHandled: (id: string) => request<{ handled: boolean }>(`/api/v1/inbox/${id}/handled`, { method: "POST" }),
  commitments: (status: "open" | "done" | "dismissed" | "all" = "open") =>
    request<Record<"i_owe" | "owed_to_me", Commitment[]>>(`/api/v1/commitments?status=${status}`),
  commitment: (id: string) => request<Commitment>(`/api/v1/commitments/${encodeURIComponent(id)}`),
  updateCommitment: (id: string, patch: Partial<Pick<Commitment, "status" | "description" | "due_date">>) =>
    request<{ id: string; status: string }>(`/api/v1/commitments/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  createCommitment: (body: { direction: Commitment["direction"]; description: string; counterparty_name?: string | null; due_date?: string | null }) =>
    request<{ id: string }>("/api/v1/commitments", { method: "POST", body: JSON.stringify(body) }),
  mind: (limit = 40) => request<MindState>(`/api/v1/mind?limit=${limit}`),
  mindPulse: () => request<MindPulse>("/api/v1/mind/pulse", { method: "POST" }),
  cancelPromise: (id: string) =>
    request<{ id: string; status: string }>(`/api/v1/mind/promises/${id}/cancel`, { method: "POST" }),
  reflectNow: () => request<MindReflect>("/api/v1/mind/reflect", { method: "POST" }),
  forgetEpisode: (id: string) =>
    request<{ id: string; forgotten: boolean }>(`/api/v1/mind/episodes/${id}`, { method: "DELETE" }),
  dismissThought: (id: string) =>
    request<{ id: string; dismissed: boolean }>(`/api/v1/mind/thoughts/${id}/dismiss`, { method: "POST" }),
  notifications: (unreadOnly = false) =>
    request<{ notifications: Notification[] }>(`/api/v1/notifications?unread_only=${unreadOnly}`),
  markNotificationsRead: () => request<{ updated: number }>("/api/v1/notifications/read", { method: "POST" }),
  preferences: () => request<Preferences>("/api/v1/me/preferences"),
  updatePreferences: (body: Partial<Omit<Preferences, "timezone">> & { timezone?: string }) =>
    request<Preferences>("/api/v1/me/preferences", { method: "PATCH", body: JSON.stringify(body) }),

  // Phase 4
  approvals: (view: "pending" | "history" = "pending") =>
    request<{ approvals: Approval[] }>(`/api/v1/approvals?view=${view}`),
  approve: (id: string, payload?: Record<string, unknown>, remember = false) =>
    request<Approval>(`/api/v1/approvals/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ payload: payload ?? null, remember }),
    }),
  reject: (id: string, reason?: string) =>
    request<Approval>(`/api/v1/approvals/${id}/reject`, { method: "POST", body: JSON.stringify({ reason: reason || null }) }),
  policy: () => request<{ auto_allow: { tool: string; scope: string }[] }>("/api/v1/policy"),
  deletePolicyRule: (index: number) =>
    request<{ auto_allow: { tool: string; scope: string }[] }>(`/api/v1/policy/rules/${index}`, { method: "DELETE" }),

  // Phase 6
  tasks: (state: "active" | "finished" | "all" = "active") =>
    request<{ tasks: Task[] }>(`/api/v1/tasks?state=${state}`),
  task: (id: string) => request<TaskDetail>(`/api/v1/tasks/${id}`),
  createTask: (body: { goal: string; title?: string; device_id?: string | null; autonomy?: TaskAutonomy }) =>
    request<Task>("/api/v1/tasks", { method: "POST", body: JSON.stringify(body) }),
  taskAction: (id: string, action: "pause" | "resume" | "cancel" | "retry") =>
    request<Task>(`/api/v1/tasks/${id}/${action}`, { method: "POST" }),
  stopAllTasks: () => request<{ paused: number }>("/api/v1/tasks/stop-all", { method: "POST" }),
  devices: () => request<{ devices: Device[] }>("/api/v1/devices"),
  pairingCode: () => request<{ code: string; expires_at: string }>("/api/v1/devices/pairing-codes", { method: "POST" }),
  revokeDevice: (id: string) => request<{ status: string }>(`/api/v1/devices/${id}`, { method: "DELETE" }),

  // Agent presence and long-term memory
  briefing: () => request<Briefing>("/api/v1/agent/briefing"),
  memoryFacts: () => request<{ facts: KnowledgeFact[]; categories: KnowledgeCategory[] }>("/api/v1/agent/memory"),
  addMemory: (body: { content: string; category: KnowledgeCategory; pinned?: boolean }) =>
    request<KnowledgeFact>("/api/v1/agent/memory", { method: "POST", body: JSON.stringify(body) }),
  editMemory: (id: string, patch: Partial<Pick<KnowledgeFact, "content" | "category" | "pinned">>) =>
    request<KnowledgeFact>(`/api/v1/agent/memory/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteMemory: (id: string) => request<{ status: string }>(`/api/v1/agent/memory/${id}`, { method: "DELETE" }),
  usage: () =>
    request<{ today: Usage; month: Usage; month_parts?: UsageParts; allowance?: AiAllowance }>("/api/v1/agent/usage"),
  /** Ask an administrator for more AI allowance this month (409: one is already waiting, or no limit). */
  askForMoreAllowance: (body: { amount_usd: number; reason?: string | null }) =>
    request<AllowanceRequest>("/api/v1/agent/allowance-requests", { method: "POST", body: JSON.stringify(body) }),

  // Daily reports (morning and afternoon, or generated on demand; 429 within 10 minutes of the last)
  reports: (limit = 30) => request<{ reports: Report[] }>(`/api/v1/reports?limit=${limit}`),
  report: (id: string) => request<Report>(`/api/v1/reports/${encodeURIComponent(id)}`),
  generateReport: () => request<Report>("/api/v1/reports/generate", { method: "POST" }),
  /** This week's meetings digest, now (one per week; replaces an earlier one). */
  generateWeekly: () => request<Report>("/api/v1/reports/weekly", { method: "POST" }),

  // Admin
  adminUsers: () => request<{ users: AccessUser[]; me: string }>("/api/v1/admin/users"),
  /** `ai`: their AI model from the start (a Claude key is checked with Anthropic; 422 says why). */
  inviteUser: (body: {
    email: string;
    role: AccessRole;
    note?: string | null;
    password?: string | null;
    ai?: AiChoiceUpdate | null;
  }) =>
    request<AccessUser>("/api/v1/admin/users", { method: "POST", body: JSON.stringify(body) }),
  updateUser: (
    id: string,
    patch: { role?: AccessRole; status?: "active" | "suspended"; note?: string; password?: string; reset_mfa?: boolean },
  ) =>
    request<AccessUser & { effects: Record<string, number> }>(`/api/v1/admin/users/${id}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  withdrawInvite: (id: string) => request<{ status: string }>(`/api/v1/admin/users/${id}`, { method: "DELETE" }),
  adminAudit: (scope: "access" | "all" = "access", limit = 100) =>
    request<{ events: AuditEvent[] }>(`/api/v1/admin/audit?scope=${scope}&limit=${limit}`),
  adminActivity: (f: AuditFilter) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(f)) if (v !== undefined && v !== "") q.set(k, String(v));
    return request<{ events: AuditEvent[] }>(`/api/v1/admin/audit?${q}`);
  },
  adminOverview: () => request<AdminOverview>("/api/v1/admin/overview"),
  adminCheckAnthropic: () => request<{ ok: boolean; message: string }>("/api/v1/admin/health/anthropic", { method: "POST" }),
  adminGraphPermissions: (refresh = false) => request<GraphPermissions>(`/api/v1/admin/graph-permissions${refresh ? "?refresh=true" : ""}`),
  adminAllowances: () =>
    request<{ default_usd: number; renews_on: string; people: AdminAllowanceRow[] }>("/api/v1/admin/allowances"),
  adminPersonAllowance: (grantId: string) =>
    request<AdminPersonAllowance>(`/api/v1/admin/users/${encodeURIComponent(grantId)}/allowance`),
  /** mode "default": the organisation's limit; "custom": amount_usd a month; "none": no limit. */
  adminSetLimit: (grantId: string, body: { mode: "default" | "custom" | "none"; amount_usd?: number | null; reason?: string | null }) =>
    request<AdminPersonAllowance>(`/api/v1/admin/users/${encodeURIComponent(grantId)}/allowance`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  /** Extra allowance for this month only. */
  adminAddTopup: (grantId: string, body: { amount_usd: number; reason?: string | null }) =>
    request<AdminPersonAllowance>(`/api/v1/admin/users/${encodeURIComponent(grantId)}/allowance/topups`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  adminAllowanceRequests: (status: "pending" | "all" = "pending") =>
    request<{ requests: (AllowanceRequest & { grant_id: string | null; email: string | null })[] }>(
      `/api/v1/admin/allowance-requests?status=${status}`,
    ),
  adminDecideRequest: (id: string, body: { action: "topup" | "raise" | "decline"; amount_usd?: number | null; note?: string | null }) =>
    request<AllowanceRequest>(`/api/v1/admin/allowance-requests/${encodeURIComponent(id)}/decide`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  adminUsageHistory: (month?: string) =>
    request<AdminUsageHistory>(`/api/v1/admin/usage/history${month ? `?month=${encodeURIComponent(month)}` : ""}`),
  adminSettings: () => request<{ settings: OrgSettingInfo[] }>("/api/v1/admin/settings"),
  /** null puts a setting back to the server's value. */
  adminUpdateSettings: (changes: Record<string, number | boolean | string[] | null>) =>
    request<{ settings: OrgSettingInfo[]; changed: string[] }>("/api/v1/admin/settings", {
      method: "PUT",
      body: JSON.stringify({ changes }),
    }),
  adminPersonDevices: (grantId: string) =>
    request<{ devices: AdminDevice[]; sessions: number }>(`/api/v1/admin/users/${encodeURIComponent(grantId)}/devices`),
  adminRevokeDevice: (id: string) =>
    request<AdminDevice>(`/api/v1/admin/devices/${encodeURIComponent(id)}/revoke`, { method: "POST" }),
  adminSignOutEverywhere: (grantId: string) =>
    request<{ sessions: number }>(`/api/v1/admin/users/${encodeURIComponent(grantId)}/sign-out`, { method: "POST" }),
  adminSecurity: () => request<{ people: AdminSecurityRow[] }>("/api/v1/admin/security"),
  adminRecordings: (state: "attention" | "recent" = "attention") =>
    request<{ recordings: AdminRecording[] }>(`/api/v1/admin/recordings?state=${state}`),
  adminRetryRecording: (id: string) =>
    request<{ status: string }>(`/api/v1/admin/recordings/${encodeURIComponent(id)}/retry`, { method: "POST" }),
  adminUsage: (period: "today" | "month" = "month") =>
    request<AdminUsage>(`/api/v1/admin/usage?period=${period}`),
  adminApiTokens: () => request<{ tokens: AdminApiToken[] }>("/api/v1/admin/api-tokens"),
  adminRevokeApiToken: (id: string) =>
    request<{ revoked: boolean }>(`/api/v1/admin/api-tokens/${id}`, { method: "DELETE" }),
  adminAiEndpoints: () => request<{ endpoints: AiEndpoint[] }>("/api/v1/admin/ai-endpoints"),
  /** 409: the name is taken; 422: the base URL isn't usable (see `detail`). */
  adminCreateAiEndpoint: (body: AiEndpointInput) =>
    request<AiEndpoint>("/api/v1/admin/ai-endpoints", { method: "POST", body: JSON.stringify(body) }),
  /** `api_key`: a new key; "" removes the stored one; omitted keeps it. */
  adminUpdateAiEndpoint: (id: string, patch: Partial<AiEndpointInput>) =>
    request<AiEndpoint>(`/api/v1/admin/ai-endpoints/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  /** People who used it go back to the organisation's Claude account. */
  adminDeleteAiEndpoint: (id: string) =>
    request<{ deleted: boolean; people_moved_to_org: number }>(`/api/v1/admin/ai-endpoints/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  /** Try a saved endpoint (`endpoint_id`), with any given fields overriding it, or unsaved form values. */
  adminTestAiEndpoint: (body: { endpoint_id?: string; base_url?: string; model?: string; api_key?: string }) =>
    request<AiTestResult>("/api/v1/admin/ai-endpoints/test", { method: "POST", body: JSON.stringify(body) }),
  /** A person's AI model (works before they first sign in); `id` is the access entry's id. */
  adminSetUserAi: (id: string, body: AiChoiceUpdate) =>
    request<AiChoice>(`/api/v1/admin/users/${encodeURIComponent(id)}/ai`, { method: "PUT", body: JSON.stringify(body) }),
  /** Apply the person's pending AI model request. */
  adminApproveUserAi: (id: string) =>
    request<AiChoice>(`/api/v1/admin/users/${encodeURIComponent(id)}/ai/approve`, { method: "POST" }),
  adminRejectUserAi: (id: string) =>
    request<AiChoice>(`/api/v1/admin/users/${encodeURIComponent(id)}/ai/reject`, { method: "POST" }),
  /** Try what the person asked for, before approving it. */
  adminTestUserAiRequest: (id: string) =>
    request<AiTestResult>(`/api/v1/admin/users/${encodeURIComponent(id)}/ai/test-request`, { method: "POST" }),

  browserTz,
};

export const loginUrl = (next = "/") => `/api/v1/auth/login?next=${encodeURIComponent(next)}`;

/** Human-readable message for an API failure (FastAPI `detail` may be a string, list or object). */
export function errorText(err: unknown, fallback = "Something went wrong."): string {
  if (!(err instanceof ApiError)) return fallback;
  const d = err.detail;
  if (d === REAUTH_CANCELLED) return "Nothing was changed: you need to confirm it's you to do that.";
  if (d === "reauth_required") return "Confirm it's you, then try again.";
  if (d === "mfa_setup_required") return "Set up two-step verification to continue.";
  if (typeof d === "string") return `${d} (${err.status})`;
  if (Array.isArray(d)) {
    const msgs = d.map((x) => (x && typeof x === "object" && "msg" in x ? String((x as { msg: unknown }).msg) : String(x)));
    return `${msgs.join("; ")} (${err.status})`;
  }
  if (d && typeof d === "object") return `${JSON.stringify(d)} (${err.status})`;
  return `${fallback} (${err.status})`;
}


/** True inside the COS AI desktop app's workspace window. */
export function inDesktopApp(): boolean {
  return typeof navigator !== "undefined" && /ChiefOfStaffDesktop\//.test(navigator.userAgent);
}

/** The desktop app's version from its user agent (" ChiefOfStaffDesktop/0.5.5"), or null. */
export function desktopAppVersion(): string | null {
  if (typeof navigator === "undefined") return null;
  return /ChiefOfStaffDesktop\/([0-9][0-9A-Za-z.+-]*)/.exec(navigator.userAgent)?.[1] ?? null;
}

/** Ask the desktop shell to do something (see apps/desktop: navigation interception). */
export function desktopAction(action: "reauth" | "controls" | "permissions" | "activity" | "update"): void {
  window.location.href = `/__desktop/${action}`;
}
