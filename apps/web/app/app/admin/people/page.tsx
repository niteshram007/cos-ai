"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  errorText,
  type AccessRole,
  type AccessUser,
  type AiChoice,
  type AiEndpoint,
  type AdminAllowanceRow,
} from "@cos/api-client";
import { Badge, Card, ErrorBox, btn, btnPrimary, fmtAgo, input } from "@cos/ui";
import { useMe } from "@/components/Authed";
import { AiCustomFields, AiKeyField, PersonAiDialog, aiLabel, requestLabel, useAiChoiceForm } from "@/components/admin/ai";
import { LimitBar, PersonDialog, usd } from "@/components/admin/console";

const STATUS_TONE = { active: "good", invited: "info", suspended: "bad" } as const;

const NO_AI: AiChoice = {
  provider: "org",
  endpoint_id: null,
  custom: null,
  has_key: false,
  key_hint: null,
  set_by: null,
  request: null,
};

function InviteForm({ onDone }: { onDone: (u: AccessUser) => void }) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<AccessRole>("member");
  const [note, setNote] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Their AI model from the start: organisation Claude, their own Claude key, an organisation
  // endpoint, or their own endpoint.
  const ai = useAiChoiceForm(NO_AI);
  const [endpoints, setEndpoints] = useState<AiEndpoint[]>([]);
  useEffect(() => {
    api
      .adminAiEndpoints()
      .then((r) => setEndpoints(r.endpoints))
      .catch(() => setEndpoints([]));
  }, []);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (ai.missing) {
      setError(ai.missing);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const u = await api.inviteUser({
        email,
        role,
        note: note.trim() || null,
        password: password || null,
        ai: ai.provider === "org" ? null : ai.body(),
      });
      setEmail("");
      setNote("");
      setPassword("");
      setRole("member");
      ai.setChoice("org");
      onDone(u);
    } catch (err) {
      setError(errorText(err, "Could not add this person."));
    } finally {
      // Keys are never kept in the page.
      ai.setKey("");
      setBusy(false);
    }
  };

  return (
    <Card title="Give someone access">
      <form onSubmit={submit} className="grid gap-3 sm:grid-cols-[1fr_9rem]">
        <label className="text-sm">
          <span className="mb-1 block text-slate-600 dark:text-slate-300">Work email</span>
          <input
            type="email"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="name@company.com"
            className={input}
            autoComplete="off"
          />
        </label>
        <label className="text-sm">
          <span className="mb-1 block text-slate-600 dark:text-slate-300">Role</span>
          <select value={role} onChange={(e) => setRole(e.target.value as AccessRole)} className={input}>
            <option value="member">Member</option>
            <option value="admin">Admin</option>
          </select>
        </label>
        <label className="text-sm sm:col-span-2">
          <span className="mb-1 block text-slate-600 dark:text-slate-300">
            Password (for email sign-in; at least 12 characters)
          </span>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
            minLength={12}
            maxLength={128}
            placeholder="Share it with them privately"
            className={input}
          />
        </label>
        <div className="grid gap-3 rounded-md border border-line p-3 sm:col-span-2">
          <label className="text-sm">
            <span className="mb-1 block text-slate-600 dark:text-slate-300">AI model</span>
            <select value={ai.choice} onChange={(e) => ai.setChoice(e.target.value)} className={input}>
              <option value="org">Organisation Claude</option>
              <option value="anthropic">Claude with their own API key</option>
              {endpoints.map((ep) => (
                <option key={ep.id} value={`endpoint:${ep.id}`}>
                  {ep.name} ({ep.model})
                </option>
              ))}
              <option value="custom">Their own endpoint (local LLM)</option>
            </select>
          </label>
          <AiCustomFields form={ai} />
          <AiKeyField
            form={ai}
            anthropicLabel="Their Claude API key"
            anthropicHelp="Checked with Anthropic before the person is added. Stored encrypted."
            endpointHelp="Only if they have a key of their own for this endpoint; otherwise the shared key is used."
          />
        </div>
        <label className="text-sm sm:col-span-2">
          <span className="mb-1 block text-slate-600 dark:text-slate-300">Note (optional)</span>
          <input
            value={note}
            onChange={(e) => setNote(e.target.value)}
            maxLength={300}
            placeholder="e.g. Executive assistant"
            className={input}
          />
        </label>
        <div className="flex flex-wrap items-center gap-3 sm:col-span-2">
          <button type="submit" disabled={busy || !email.trim()} className={btnPrimary}>
            {busy ? "Adding…" : "Add"}
          </button>
          <p className="text-xs text-slate-500">
            They can sign in straight away with this email and password (or their Microsoft account, once it is
            connected). Nobody else can.
          </p>
        </div>
        {error && (
          <div className="sm:col-span-2">
            <ErrorBox>{error}</ErrorBox>
          </div>
        )}
      </form>
    </Card>
  );
}

function UserRow({
  user,
  isMe,
  busy,
  onChange,
  onWithdraw,
  onPassword,
  onResetMfa,
  aiText,
  aiRequestText,
  onAi,
  limit,
  onPerson,
  now,
}: {
  user: AccessUser;
  isMe: boolean;
  busy: boolean;
  onChange: (patch: { role?: AccessRole; status?: "active" | "suspended" }) => void;
  onWithdraw: () => void;
  onPassword: (password: string) => Promise<boolean>;
  onResetMfa: () => void;
  aiText: string;
  /** What they asked for, waiting for approval. */
  aiRequestText: string | null;
  onAi: () => void;
  /** Their AI limit this month (null before they sign in). */
  limit: AdminAllowanceRow | undefined;
  onPerson: (start: "limit" | "devices") => void;
  now: number;
}) {
  const [settingPw, setSettingPw] = useState(false);
  const [pw, setPw] = useState("");
  const locked = user.bootstrap || isMe;
  const lockReason = user.bootstrap
    ? "Set in ADMIN_EMAILS on the server; change it there."
    : isMe
      ? "You can't change your own access."
      : undefined;
  return (
    <li className="flex flex-col gap-3 py-3 md:flex-row md:items-center">
      <div className="min-w-0 flex-1 md:min-w-[13rem]">
        <div className="flex flex-wrap items-center gap-2">
          <span className="truncate font-medium">{user.name ?? user.email}</span>
          <Badge tone={STATUS_TONE[user.status]}>{user.status}</Badge>
          {user.role === "admin" && <Badge tone="warn">admin</Badge>}
          {user.mfa_enabled && (
            <span title="Two-step verification is on">
              <Badge tone="good">2-step</Badge>
            </span>
          )}
          {aiRequestText && (
            <button
              type="button"
              onClick={onAi}
              disabled={busy}
              title={`Asked for: ${aiRequestText}`}
              aria-label={`Review the pending AI model request from ${user.email}`}
              className="disabled:opacity-40"
            >
              <Badge tone="warn">Pending AI request</Badge>
            </button>
          )}
          {user.bootstrap && <Badge>server config</Badge>}
          {isMe && <Badge>you</Badge>}
        </div>
        <div className="mt-0.5 truncate text-xs text-slate-500">
          {user.name ? `${user.email} · ` : ""}
          {user.last_login_at ? `last sign-in ${fmtAgo(user.last_login_at, now)}` : "never signed in"}
          {user.active_devices > 0 && ` · ${user.active_devices} device${user.active_devices > 1 ? "s" : ""}`}
          {user.invited_by && ` · added by ${user.invited_by}`}
        </div>
        {user.note && <div className="mt-0.5 text-xs text-slate-600 dark:text-slate-300">{user.note}</div>}
        <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-xs text-slate-500">
          <span>
            AI model: <span className="text-slate-700">{aiText}</span>
          </span>
          {aiRequestText && <span className="text-amber-800">· asked for {aiRequestText}</span>}
          <button
            type="button"
            disabled={busy}
            onClick={onAi}
            aria-label={`Change AI model for ${user.email}`}
            className="text-slate-600 underline-offset-2 hover:text-slate-900 hover:underline disabled:opacity-40"
          >
            {aiRequestText ? "Review" : "Change"}
          </button>
        </div>
        {limit?.principal_id && (
          <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-500">
            <LimitBar spent={limit.spent_usd} cap={limit.cap_usd} compact />
            <span>
              {limit.source === "custom" ? "personal limit" : limit.source === "none" ? "" : "organisation limit"}
              {limit.topup_usd ? ` + ${usd.format(limit.topup_usd)} this month` : ""}
            </span>
            {limit.request && (
              <button type="button" onClick={() => onPerson("limit")} disabled={busy} className="disabled:opacity-40">
                <Badge tone="warn">Asks for {usd.format(limit.request.amount_usd)} more</Badge>
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() => onPerson("limit")}
              aria-label={`AI limit for ${user.email}`}
              className="text-slate-600 underline-offset-2 hover:text-slate-900 hover:underline disabled:opacity-40"
            >
              Limit
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onPerson("devices")}
              aria-label={`Devices and sessions for ${user.email}`}
              className="text-slate-600 underline-offset-2 hover:text-slate-900 hover:underline disabled:opacity-40"
            >
              Devices
            </button>
          </div>
        )}
        {settingPw && (
          <form
            className="mt-2 flex flex-wrap items-center gap-2"
            onSubmit={async (e) => {
              e.preventDefault();
              if (await onPassword(pw)) {
                setPw("");
                setSettingPw(false);
              }
            }}
          >
            <input
              type="password"
              aria-label={`New password for ${user.email}`}
              autoComplete="new-password"
              minLength={12}
              maxLength={128}
              required
              autoFocus
              value={pw}
              onChange={(e) => setPw(e.target.value)}
              placeholder="New password (12+ characters)"
              className={`${input} w-56`}
            />
            <button type="submit" disabled={busy || pw.length < 12} className={btnPrimary}>
              Save
            </button>
            <button type="button" onClick={() => setSettingPw(false)} className={btn}>
              Cancel
            </button>
          </form>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2 md:justify-end" title={lockReason}>
        <select
          aria-label={`Role for ${user.email}`}
          value={user.role}
          disabled={locked || busy || user.status === "suspended"}
          onChange={(e) => onChange({ role: e.target.value as AccessRole })}
          className={`${input} w-auto`}
        >
          <option value="member">Member</option>
          <option value="admin">Admin</option>
        </select>
        {!isMe && !settingPw && user.status !== "suspended" && (
          <button disabled={busy} onClick={() => setSettingPw(true)} className={btn}>
            {user.has_password ? "Reset password" : "Set password"}
          </button>
        )}
        {!isMe && user.mfa_enabled && (
          <button
            disabled={busy}
            onClick={() => {
              if (
                window.confirm(
                  `Reset two-step verification for ${user.email}?\n\nTheir authenticator app and recovery codes stop working. They sign in with their password and set it up again.`,
                )
              )
                onResetMfa();
            }}
            className={btn}
          >
            Reset two-step verification
          </button>
        )}
        {user.status === "suspended" ? (
          <button disabled={busy} onClick={() => onChange({ status: "active" })} className={btn}>
            Restore
          </button>
        ) : user.status === "invited" && !user.last_login_at ? (
          <button disabled={busy || locked} onClick={onWithdraw} className={btn}>
            Remove
          </button>
        ) : (
          <button
            disabled={busy || locked}
            onClick={() => {
              if (
                window.confirm(
                  `Suspend ${user.email}?\n\nThey are signed out everywhere, their paired devices are revoked and their running tasks are paused.`,
                )
              )
                onChange({ status: "suspended" });
            }}
            className={`${btn} text-rose-700 dark:text-rose-300`}
          >
            Suspend
          </button>
        )}
      </div>
    </li>
  );
}

export default function AdminPage() {
  const me = useMe();
  const [users, setUsers] = useState<AccessUser[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [pendingOnly, setPendingOnly] = useState(false);
  const [now] = useState(() => Date.now());
  const [endpoints, setEndpoints] = useState<AiEndpoint[] | null>(null);
  const [aiFor, setAiFor] = useState<AccessUser | null>(null);
  const [limits, setLimits] = useState<Map<string, AdminAllowanceRow>>(new Map());
  const [person, setPerson] = useState<{ user: AccessUser; start: "limit" | "devices" } | null>(null);
  const [filter, setFilter] = useState<"all" | "pending" | "near" | "asks">("all");

  useEffect(() => {
    // Only for showing endpoint names; the AI models page reports load errors.
    api
      .adminAiEndpoints()
      .then((r) => setEndpoints(r.endpoints))
      .catch(() => undefined);
  }, []);

  const load = useCallback(() => {
    api
      .adminUsers()
      .then((r) => {
        setUsers(r.users);
        setError(null);
      })
      .catch((err) => setError(errorText(err, "Could not load users.")));
  }, []);

  const loadLimits = useCallback(() => {
    api
      .adminAllowances()
      .then((r) => setLimits(new Map(r.people.map((p) => [p.grant_id, p]))))
      .catch(() => undefined); // the row simply shows no limit; Usage reports errors
  }, []);

  useEffect(load, [load]);
  useEffect(loadLimits, [loadLimits]);

  const change = async (u: AccessUser, patch: { role?: AccessRole; status?: "active" | "suspended" }) => {
    setBusy(u.id);
    setNotice(null);
    try {
      const r = await api.updateUser(u.id, patch);
      const fx = r.effects ?? {};
      if (patch.status === "suspended")
        setNotice(
          `${u.email} is suspended: ${fx.sessions ?? 0} session(s) signed out, ${fx.devices ?? 0} device(s) revoked, ${fx.tasks_paused ?? 0} task(s) paused.`,
        );
      load();
    } catch (err) {
      setError(errorText(err, "Could not update access."));
    } finally {
      setBusy(null);
    }
  };

  const setPassword = async (u: AccessUser, password: string): Promise<boolean> => {
    setBusy(u.id);
    setNotice(null);
    try {
      const r = await api.updateUser(u.id, { password });
      const signedOut = r.effects?.sessions ?? 0;
      setNotice(
        `Password ${u.has_password ? "reset" : "set"} for ${u.email}.${signedOut ? ` ${signedOut} session(s) signed out.` : ""} Share it with them privately.`,
      );
      load();
      return true;
    } catch (err) {
      setError(errorText(err, "Could not set the password."));
      return false;
    } finally {
      setBusy(null);
    }
  };

  const resetMfa = async (u: AccessUser) => {
    setBusy(u.id);
    setNotice(null);
    setError(null);
    try {
      const r = await api.updateUser(u.id, { reset_mfa: true });
      const signedOut = r.effects?.sessions ?? 0;
      setNotice(
        `Two-step verification was reset for ${u.email}.${signedOut ? ` ${signedOut} session(s) signed out.` : ""} They can sign in with their password and set it up again.`,
      );
      load();
    } catch (err) {
      setError(errorText(err, "Could not reset two-step verification."));
    } finally {
      setBusy(null);
    }
  };

  const withdraw = async (u: AccessUser) => {
    if (!window.confirm(`Remove access for ${u.email}?`)) return;
    setBusy(u.id);
    try {
      await api.withdrawInvite(u.id);
      load();
    } catch (err) {
      setError(errorText(err, "Could not remove this person."));
    } finally {
      setBusy(null);
    }
  };

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (users ?? []).filter(
      (u) =>
        (!pendingOnly || u.ai?.request) &&
        (filter === "all" ||
          (filter === "pending" && u.status === "invited") ||
          (filter === "near" && (limits.get(u.id)?.percent ?? 0) >= 80) ||
          (filter === "asks" && !!limits.get(u.id)?.request)) &&
        (!q || u.email.includes(q) || (u.name ?? "").toLowerCase().includes(q) || (u.note ?? "").toLowerCase().includes(q)),
    );
  }, [users, query, pendingOnly, filter, limits]);

  if (me.role !== "admin")
    return <ErrorBox>Only administrators can open this page.</ErrorBox>;

  const counts = (users ?? []).reduce<Record<string, number>>((acc, u) => ({ ...acc, [u.status]: (acc[u.status] ?? 0) + 1 }), {});
  const pending = (users ?? []).filter((u) => u.ai?.request).length;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">People</h1>
        <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">
          Only the people listed here can sign in. Administrators manage this console in a browser; everyone uses the
          assistant in the desktop app.
        </p>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {notice && (
        <div role="status" className="rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">
          {notice}
        </div>
      )}
      <InviteForm
        onDone={(u) => {
          setNotice(`${u.email} can now sign in.`);
          load();
          loadLimits();
        }}
      />
      <Card
        title={`People${users ? ` (${counts.active ?? 0} active, ${counts.invited ?? 0} invited, ${counts.suspended ?? 0} suspended)` : ""}`}
        action={
          <div className="flex items-center gap-2">
            {(pending > 0 || pendingOnly) && (
              <button
                type="button"
                onClick={() => setPendingOnly((p) => !p)}
                aria-pressed={pendingOnly}
                title={pendingOnly ? "Show everyone" : "Show only people waiting for approval"}
                className={`rounded-full border px-2.5 py-1 text-xs font-medium whitespace-nowrap transition ${
                  pendingOnly
                    ? "border-amber-300 bg-amber-100 text-amber-900"
                    : "border-amber-200 bg-amber-50 text-amber-800 hover:bg-amber-100"
                }`}
              >
                {pending} pending AI request{pending === 1 ? "" : "s"}
              </button>
            )}
            <select
              aria-label="Show"
              value={filter}
              onChange={(e) => setFilter(e.target.value as typeof filter)}
              className={`${input} w-auto`}
            >
              <option value="all">Everyone</option>
              <option value="pending">Invited, not signed in</option>
              <option value="near">Near or at their AI limit</option>
              <option value="asks">Asking for more AI allowance</option>
            </select>
            <input
              type="search"
              aria-label="Filter people"
              placeholder="Filter"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className={`${input} w-40`}
            />
          </div>
        }
      >
        {!users && !error && <p className="text-sm text-slate-500">Loading…</p>}
        {users && shown.length === 0 && (
          <p className="text-sm text-slate-500">{pendingOnly && !query.trim() ? "No AI model requests are waiting." : "Nobody matches."}</p>
        )}
        <ul className="divide-y divide-slate-100 dark:divide-slate-800">
          {shown.map((u) => (
            <UserRow
              key={u.id}
              user={u}
              isMe={u.principal_id === me.id}
              busy={busy === u.id}
              now={now}
              onChange={(patch) => change(u, patch)}
              onWithdraw={() => withdraw(u)}
              onPassword={(pw) => setPassword(u, pw)}
              onResetMfa={() => resetMfa(u)}
              aiText={aiLabel(u.ai, endpoints)}
              aiRequestText={u.ai?.request ? requestLabel(u.ai.request, endpoints) : null}
              onAi={() => {
                setNotice(null);
                setAiFor(u);
              }}
              limit={limits.get(u.id)}
              onPerson={(start) => {
                setNotice(null);
                setPerson({ user: u, start });
              }}
            />
          ))}
        </ul>
      </Card>
      {person && (
        <PersonDialog
          grantId={person.user.id}
          who={person.user.name ?? person.user.email}
          email={person.user.email}
          isMe={person.user.principal_id === me.id}
          start={person.start}
          onClose={() => setPerson(null)}
          onChanged={loadLimits}
        />
      )}
      {aiFor && (
        <PersonAiDialog
          user={aiFor}
          endpoints={endpoints}
          onClose={() => setAiFor(null)}
          onSaved={(ai, how) => {
            setNotice(
              how === "rejected"
                ? `Rejected ${aiFor.email}'s AI model request. They still use ${aiLabel(ai, endpoints)}.`
                : `${aiFor.email} now uses ${aiLabel(ai, endpoints)}.`,
            );
            setAiFor(null);
            load();
          }}
        />
      )}
    </div>
  );
}
