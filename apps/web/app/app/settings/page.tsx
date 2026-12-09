"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Card, useMe, useSession } from "@/components/Authed";
import { Dialog } from "@/components/Dialog";
import { CodeConfirmForm, MfaSetupFlow, RecoveryCodes } from "@/components/mfa";
import {
  api,
  ApiError,
  desktopAction,
  errorText,
  type Integrations,
  type MfaStatus,
  type Preferences,
  type SourceName,
  type SourceStatus,
  type TeamsListing,
} from "@cos/api-client";
import { Badge as Pill, ErrorBox, btn, btnPrimary, input } from "@cos/ui";

type Check = { status: "idle" | "running" | "ok" | "error"; detail?: string };

const LABELS: Record<SourceName, string> = {
  mail: "Outlook mail",
  calendar: "Outlook calendar",
  teams_chat: "Teams chats",
  teams_channel: "Teams channels (opted-in)",
  transcript: "Meeting transcripts",
  call: "Call records",
};
const SOURCE_ORDER: SourceName[] = ["mail", "calendar", "teams_chat", "teams_channel", "transcript", "call"];

function Badge({ ok, children }: { ok: boolean; children: React.ReactNode }) {
  return (
    <span
      className={`rounded px-2 py-0.5 text-xs ${ok ? "bg-emerald-100 text-emerald-800" : "bg-slate-200 text-slate-600 dark:bg-slate-800 dark:text-slate-300"}`}
    >
      {children}
    </span>
  );
}

function Sources() {
  const me = useMe();
  const [sources, setSources] = useState<Record<SourceName, SourceStatus> | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = useCallback(() => api.sources().then((r) => setSources(r.sources)).catch(() => undefined), []);
  useEffect(() => {
    load();
    const t = setInterval(load, 10_000);
    return () => clearInterval(t);
  }, [load]);

  const act = async (key: string, fn: () => Promise<unknown>, done: string) => {
    setBusy(key);
    setMessage(null);
    try {
      await fn();
      setMessage(done);
      setTimeout(load, 2_000);
    } catch (err) {
      setMessage(err instanceof ApiError ? `Failed (${err.status})` : "Failed");
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card
      title="Data sources"
      action={
        <button
          onClick={() => {
            if (!me.microsoft_connected) {
              // Go straight to Microsoft's sign-in page. In the desktop app that opens in your
              // browser; when you finish, the mailbox is attached to this account and this page
              // refreshes by itself.
              setBusy("connect");
              api
                .microsoftLinkUrl()
                .then(({ url }) => {
                  setMessage("Finish signing in to Microsoft in your browser, then come back here.");
                  window.location.href = url;
                })
                .catch((err) => setMessage(err instanceof ApiError ? String(err.detail ?? `Failed (${err.status})`) : "Failed"))
                .finally(() => setBusy(null));
              return;
            }
            act("connect", api.connectMicrosoft, "Syncing — this runs in the background.");
          }}
          disabled={busy !== null}
          className="rounded-md bg-brand-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
        >
          {me.microsoft_connected ? "Sync Microsoft 365 now" : "Connect Microsoft 365"}
        </button>
      }
    >
      {message && <p className="mb-3 text-sm text-slate-600 dark:text-slate-300">{message}</p>}
      <ul className="divide-y divide-slate-200 dark:divide-slate-800">
        {SOURCE_ORDER.map((key) => {
          const s = sources?.[key];
          return (
            <li key={key} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <div className="font-medium">{LABELS[key]}</div>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  <Badge ok={!!s?.connected}>{s?.connected ? "Connected" : "Not connected"}</Badge>
                  {s?.connected && <Badge ok={s.backfill_complete}>{s.backfill_complete ? "Synced" : "Syncing"}</Badge>}
                  {s?.connected && <Badge ok={s.realtime}>{s.realtime ? "Real-time" : "Polling (20 min)"}</Badge>}
                </div>
                <div className="mt-1 text-xs text-slate-500">
                  {s ? `${s.items.toLocaleString()} items` : "—"}
                  {s?.last_synced_at && ` · last sync ${new Date(s.last_synced_at).toLocaleString()}`}
                </div>
                {s?.errors.map((e) => (
                  <div key={e} className="mt-1 text-xs break-all text-rose-700">
                    {e}
                  </div>
                ))}
              </div>
              {s?.connected && (
                <button
                  onClick={() => act(key, () => api.syncNow(key), "Sync queued.")}
                  disabled={busy !== null}
                  className="self-start rounded-md border border-slate-300 px-3 py-1 text-sm hover:bg-slate-100 disabled:opacity-50 sm:self-center dark:border-slate-700 dark:hover:bg-slate-900"
                >
                  Sync now
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

function TimezoneCard() {
  const zones = useMemo(() => {
    try {
      return (Intl as unknown as { supportedValuesOf: (k: string) => string[] }).supportedValuesOf("timeZone");
    } catch {
      return [api.browserTz()];
    }
  }, []);
  const [current, setCurrent] = useState<string | null>(null);
  const [value, setValue] = useState<string>(api.browserTz());
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    api.sources().then((r) => {
      setCurrent(r.timezone);
      setValue(r.timezone === "UTC" ? api.browserTz() : r.timezone);
    });
  }, []);

  return (
    <Card title="Time zone">
      <p className="mb-3 text-sm text-slate-500">
        Used for briefs and when the assistant talks about times. Currently: {current ?? "…"}
      </p>
      <div className="flex flex-col gap-2 sm:flex-row">
        <select
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
            setSaved(false);
          }}
          className="rounded-md border border-slate-300 bg-white px-2 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-950"
        >
          {zones.map((z) => (
            <option key={z}>{z}</option>
          ))}
        </select>
        <button
          onClick={async () => {
            const r = await api.setTimezone(value);
            setCurrent(r.timezone);
            setSaved(true);
          }}
          className="rounded-md border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-900"
        >
          Save
        </button>
        {saved && <span className="self-center text-xs text-emerald-700">Saved</span>}
      </div>
    </Card>
  );
}

function ConnectionChecks() {
  const [checks, setChecks] = useState<Record<"delegated" | "app", Check>>({
    delegated: { status: "idle" },
    app: { status: "idle" },
  });
  const run = async (key: "delegated" | "app") => {
    setChecks((c) => ({ ...c, [key]: { status: "running" } }));
    try {
      const res = key === "delegated" ? await api.graphDelegated() : await api.graphApp();
      const user = res.user as { displayName?: string } | undefined;
      setChecks((c) => ({ ...c, [key]: { status: "ok", detail: `Graph returned ${user?.displayName ?? "user"}` } }));
    } catch (err) {
      const detail = err instanceof ApiError ? JSON.stringify(err.detail) : String(err);
      setChecks((c) => ({ ...c, [key]: { status: "error", detail } }));
    }
  };
  const rows: { key: "delegated" | "app"; label: string; hint: string }[] = [
    { key: "delegated", label: "Delegated access (as you)", hint: "GET /me with your signed-in token." },
    { key: "app", label: "Application access (background sync)", hint: "GET /users/{id} with the app token." },
  ];
  return (
    <Card title="Microsoft Graph connection checks">
      <ul className="divide-y divide-slate-200 dark:divide-slate-800">
        {rows.map(({ key, label, hint }) => (
          <li key={key} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div className="font-medium">{label}</div>
              <div className="text-xs text-slate-500">{hint}</div>
              {checks[key].detail && <div className="mt-1 text-xs break-all text-slate-500">{checks[key].detail}</div>}
            </div>
            <div className="flex items-center gap-2">
              <Badge ok={checks[key].status === "ok"}>{checks[key].status}</Badge>
              <button
                onClick={() => run(key)}
                disabled={checks[key].status === "running"}
                className="rounded-md border border-slate-300 px-3 py-1 text-sm hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-900"
              >
                Run
              </button>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function PreferencesCard() {
  const [prefs, setPrefs] = useState<Preferences | null>(null);
  const [vips, setVips] = useState("");
  const [time, setTime] = useState("07:30");
  const [emailBrief, setEmailBrief] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .preferences()
      .then((p) => {
        setPrefs(p);
        setVips(p.vip_emails.join("\n"));
        setTime(p.brief_time ?? "07:30");
        setEmailBrief(p.brief_email);
      })
      .catch((err) => setError(errorText(err)));
  }, []);

  const save = async () => {
    setError(null);
    setStatus(null);
    try {
      const p = await api.updatePreferences({
        brief_time: time,
        brief_email: emailBrief,
        vip_emails: vips.split(/[\s,;]+/).map((v) => v.trim()).filter(Boolean),
      });
      setPrefs(p);
      setVips(p.vip_emails.join("\n"));
      setStatus("Saved");
    } catch (err) {
      setError(errorText(err));
    }
  };

  return (
    <Card title="Brief & priorities">
      {error && (
        <div className="mb-3">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}
      {!prefs && !error ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <label className="text-sm">
            <span className="font-medium">Daily brief time</span>
            <input type="time" value={time} onChange={(e) => setTime(e.target.value)} className={`${input} mt-1`} />
            <span className="mt-1 block text-xs text-slate-500">In your time zone ({prefs?.timezone}).</span>
          </label>
          <label className="flex items-start gap-2 text-sm sm:mt-6">
            <input type="checkbox" checked={emailBrief} onChange={(e) => setEmailBrief(e.target.checked)} className="mt-1" />
            <span>
              <span className="font-medium">Email me the brief</span>
              <span className="block text-xs text-slate-500">Sent to your own mailbox each morning.</span>
            </span>
          </label>
          <label className="text-sm sm:col-span-2">
            <span className="font-medium">VIPs</span>
            <textarea
              rows={4}
              value={vips}
              onChange={(e) => setVips(e.target.value)}
              placeholder="One email address per line"
              className={`${input} mt-1`}
            />
            <span className="mt-1 block text-xs text-slate-500">Messages from VIPs are ranked higher and can trigger alerts.</span>
          </label>
          <div className="flex items-center gap-2 sm:col-span-2">
            <button onClick={save} className={btn}>
              Save
            </button>
            {status && <span className="text-xs text-emerald-700">{status}</span>}
          </div>
        </div>
      )}
    </Card>
  );
}

function TeamsChannelsCard() {
  const [listing, setListing] = useState<TeamsListing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    setError(null);
    api
      .teamsChannels()
      .then(setListing)
      .catch((err) =>
        setError(
          err instanceof ApiError && err.status >= 500
            ? `Couldn't list your Teams channels from Microsoft 365 (${err.status}). Check that Teams permissions are granted and the connection checks below pass, then try again.`
            : errorText(err),
        ),
      );
  }, []);

  const toggle = async (teamId: string, teamName: string, channelId: string, channelName: string, on: boolean) => {
    const key = `${teamId}/${channelId}`;
    setBusy(key);
    setError(null);
    try {
      if (on) await api.optInChannel(teamId, channelId, teamName, channelName);
      else await api.optOutChannel(teamId, channelId);
      setListing((l) =>
        l && {
          teams: l.teams.map((t) =>
            t.id !== teamId ? t : { ...t, channels: t.channels.map((c) => (c.id === channelId ? { ...c, opted_in: on } : c)) },
          ),
        },
      );
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card
      title="Teams channels"
      action={
        <button onClick={load} className={btn}>
          {listing ? "Refresh" : "Load channels"}
        </button>
      }
    >
      <p className="mb-3 text-sm text-slate-500">
        Only channels you switch on here are read. Chats you&apos;re in are included automatically.
      </p>
      {error && <ErrorBox>{error}</ErrorBox>}
      {listing && listing.teams.length === 0 && <p className="text-sm text-slate-500">You&apos;re not a member of any teams.</p>}
      {listing && (
        <div className="space-y-4">
          {listing.teams.map((t) => (
            <div key={t.id}>
              <h3 className="mb-1 text-sm font-semibold">{t.name ?? "Team"}</h3>
              <ul className="divide-y divide-slate-200 dark:divide-slate-800">
                {t.channels.map((c) => {
                  const key = `${t.id}/${c.id}`;
                  return (
                    <li key={c.id} className="flex items-center justify-between gap-2 py-2 text-sm">
                      <span className="min-w-0 truncate">
                        {c.name ?? "Channel"}
                        {c.membership && c.membership !== "standard" && (
                          <span className="ml-1 text-xs text-slate-500">({c.membership})</span>
                        )}
                      </span>
                      <label className="flex shrink-0 items-center gap-2 text-xs">
                        <input
                          type="checkbox"
                          checked={c.opted_in}
                          disabled={busy === key}
                          onChange={(e) => toggle(t.id, t.name ?? "", c.id, c.name ?? "", e.target.checked)}
                        />
                        {c.opted_in ? "On" : "Off"}
                      </label>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

function ThisComputerCard() {
  const items: { action: "controls" | "permissions" | "activity"; title: string; detail: string; tone: string }[] = [
    { action: "controls", title: "Agent controls", detail: "Stop or resume the agent on this computer, open the workspace, unpair", tone: "text-rose-700" },
    { action: "permissions", title: "Permissions", detail: "Folders it may use, what it may do on its own, and what always needs your OK", tone: "text-brand-700" },
    { action: "activity", title: "Activity", detail: "Everything the agent did on this computer in the last 7 days", tone: "text-sky-700" },
  ];
  return (
    <Card title="This computer">
      <p className="mb-3 text-sm text-slate-500">
        These settings are kept on this computer and enforced here, even if the server asks for more.
      </p>
      <div className="grid gap-2 sm:grid-cols-3">
        {items.map((i) => (
          <button
            key={i.action}
            onClick={() => desktopAction(i.action)}
            className="rounded-xl border border-line bg-slate-50/60 p-3 text-left transition hover:border-line-strong hover:bg-white hover:shadow-[0_2px_8px_-2px_rgb(0_0_0/0.06)]"
          >
            <div className={`text-sm font-medium ${i.tone}`}>{i.title}</div>
            <div className="mt-1 text-xs text-slate-500">{i.detail}</div>
          </button>
        ))}
      </div>
    </Card>
  );
}

const RULE_TOOLS: Record<string, string> = {
  send_email: "Send email",
  draft_email: "Draft email",
  schedule_meeting: "Schedule meeting",
  respond_to_invite: "Respond to invitation",
  post_teams_message: "Teams message",
  task_plan: "Task plan",
  device_tool: "Device action",
};

/** Actions you chose to let through without asking (moved here from the old Approvals page). */
function AutoApprovalRules() {
  const [rules, setRules] = useState<{ tool: string; scope: string }[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.policy().then((r) => setRules(r.auto_allow)).catch(() => setRules([]));
  }, []);
  return (
    <Card title="Auto-approval rules">
      <p className="mb-3 text-sm text-slate-500">External recipients and flagged threads always need your approval, whatever the rules say.</p>
      {error && <ErrorBox>{error}</ErrorBox>}
      {rules === null ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : rules.length === 0 ? (
        <p className="text-sm text-slate-500">No rules. Every action waits for you.</p>
      ) : (
        <ul className="divide-y divide-line">
          {rules.map((r, i) => (
            <li key={`${r.tool}-${i}`} className="flex items-center justify-between gap-2 py-2 text-sm">
              <span>
                {RULE_TOOLS[r.tool] ?? r.tool} — {r.scope === "internal_only" ? "internal recipients only" : r.scope}
              </span>
              <button
                className={btn}
                onClick={async () => {
                  setError(null);
                  try {
                    setRules((await api.deletePolicyRule(i)).auto_allow);
                  } catch (err) {
                    setError(errorText(err, "Could not remove the rule."));
                  }
                }}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function PasswordCard() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (next !== repeat) {
      setMessage({ ok: false, text: "The new passwords don't match." });
      return;
    }
    setBusy(true);
    setMessage(null);
    try {
      await api.changePassword(current, next);
      setCurrent("");
      setNext("");
      setRepeat("");
      setMessage({ ok: true, text: "Password changed. Your other browsers and apps were signed out." });
    } catch (err) {
      setMessage({ ok: false, text: errorText(err, "Could not change the password.") });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Password">
      <form onSubmit={submit} className="grid max-w-md gap-3">
        {(
          [
            ["Current password", current, setCurrent, "current-password"],
            ["New password (at least 12 characters)", next, setNext, "new-password"],
            ["Repeat new password", repeat, setRepeat, "new-password"],
          ] as const
        ).map(([label, value, set, auto]) => (
          <label key={label} className="text-sm">
            <span className="mb-1 block text-slate-600 dark:text-slate-300">{label}</span>
            <input
              type="password"
              required
              autoComplete={auto}
              value={value}
              onChange={(e) => set(e.target.value)}
              className={input}
            />
          </label>
        ))}
        {message &&
          (message.ok ? (
            <div role="status" className="rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">
              {message.text}
            </div>
          ) : (
            <ErrorBox>{message.text}</ErrorBox>
          ))}
        <div>
          <button type="submit" disabled={busy || !current || next.length < 12} className={btn}>
            {busy ? "Changing…" : "Change password"}
          </button>
        </div>
      </form>
    </Card>
  );
}

type SecurityDialog = "setup" | "recovery" | "disable" | null;

/** Two-step verification: status, turn on/off, new recovery codes. */
function SecurityCard() {
  const me = useMe();
  const { refresh } = useSession();
  const [status, setStatus] = useState<MfaStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dialog, setDialog] = useState<SecurityDialog>(null);
  // Fresh recovery codes are shown once; the dialog can't be dismissed until they're saved.
  const [codes, setCodes] = useState<string[] | null>(null);
  const [locked, setLocked] = useState(false);

  const load = useCallback(
    () =>
      api
        .mfaStatus()
        .then((s) => {
          setStatus(s);
          setError(null);
        })
        .catch((err) => setError(errorText(err, "Couldn't load your sign-in security settings."))),
    [],
  );
  useEffect(() => {
    void load();
  }, [load]);

  const close = () => {
    setDialog(null);
    setCodes(null);
    setLocked(false);
  };

  const left = status?.recovery_codes_left ?? 0;
  return (
    <Card title="Security">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-slate-900">Two-step verification</span>
            {status && <Pill tone={status.enabled ? "good" : "neutral"}>{status.enabled ? "On" : "Off"}</Pill>}
            {status?.required && <Pill tone="info">Required</Pill>}
          </div>
          <p className="mt-1 text-sm text-slate-500">
            When you sign in with your email and password, COS AI also asks for a 6-digit code from an authenticator app
            on your phone.
          </p>
          {status?.enabled && (
            <p className="mt-1 text-xs text-slate-500">
              {status.enabled_at ? `Turned on ${new Date(status.enabled_at).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" })} · ` : ""}
              {left} recovery code{left === 1 ? "" : "s"} left
            </p>
          )}
        </div>
        {status && (
          <div className="flex shrink-0 flex-wrap gap-2">
            {!status.enabled ? (
              <button type="button" onClick={() => setDialog("setup")} className={btnPrimary}>
                Turn on
              </button>
            ) : (
              <>
                <button type="button" onClick={() => setDialog("recovery")} className={btn}>
                  New recovery codes
                </button>
                {!status.required && (
                  <button type="button" onClick={() => setDialog("disable")} className={`${btn} text-rose-700`}>
                    Turn off
                  </button>
                )}
              </>
            )}
          </div>
        )}
      </div>
      {!status && !error && <p className="mt-3 text-sm text-slate-500">Loading…</p>}
      {status?.enabled && left <= 3 && (
        <div
          role="status"
          className={`mt-3 rounded-xl border p-3 text-sm ${left === 0 ? "border-rose-200 bg-rose-50 text-rose-800" : "border-amber-200 bg-amber-50 text-amber-800"}`}
        >
          {left === 0 ? "You have no recovery codes left." : `Only ${left} recovery code${left === 1 ? "" : "s"} left.`} Make new ones so
          you can still sign in if you lose your phone.
        </div>
      )}
      {status?.enabled && status.required && (
        <p className="mt-3 text-xs text-slate-500">Your organisation requires two-step verification, so it can&apos;t be turned off.</p>
      )}
      {error && (
        <div className="mt-3">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}
      {notice && (
        <div role="status" className="mt-3 rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">
          {notice}
        </div>
      )}

      {dialog === "setup" && (
        <Dialog title="Turn on two-step verification" wide onClose={locked ? undefined : close}>
          <MfaSetupFlow
            email={me.email}
            onPhase={(p) => setLocked(p === "codes")}
            onCancel={close}
            onDone={() => {
              close();
              setNotice("Two-step verification is on. You were signed out in your other browsers.");
              void load();
              void refresh();
            }}
          />
        </Dialog>
      )}
      {dialog === "recovery" && (
        <Dialog
          title="New recovery codes"
          wide={!!codes}
          onClose={codes ? undefined : close}
          description={codes ? undefined : "Enter a code from your authenticator app. Your current recovery codes will stop working."}
        >
          {codes ? (
            <RecoveryCodes
              codes={codes}
              email={me.email}
              doneLabel="Done"
              onDone={() => {
                close();
                setNotice("New recovery codes are ready. The old ones no longer work.");
                void load();
              }}
            />
          ) : (
            <CodeConfirmForm
              id="recovery-confirm-code"
              submitLabel="Make new codes"
              onCancel={close}
              action={async (code) => {
                const r = await api.mfaRecoveryCodes(code);
                setCodes(r.recovery_codes);
              }}
            />
          )}
        </Dialog>
      )}
      {dialog === "disable" && (
        <Dialog
          title="Turn off two-step verification?"
          onClose={close}
          description="You'll sign in with just your password. Enter a code from your authenticator app to confirm."
        >
          <CodeConfirmForm
            id="disable-confirm-code"
            submitLabel="Turn off"
            busyLabel="Turning off…"
            danger
            onCancel={close}
            action={async (code) => {
              await api.mfaDisable(code);
              close();
              setNotice("Two-step verification is off.");
              void load();
              void refresh();
            }}
          />
        </Dialog>
      )}
    </Card>
  );
}

/** Auto-record and meeting analytics (work with recordings alone, so not tied to Microsoft 365). */
function MeetingsCard() {
  const [loaded, setLoaded] = useState(false);
  const [analytics, setAnalytics] = useState(false);
  const [hourlyCost, setHourlyCost] = useState("0");
  const [autoRecord, setAutoRecord] = useState<"off" | "ask" | "auto">("ask");
  const [skip, setSkip] = useState("");
  const [policy, setPolicy] = useState<Preferences["auto_record_policy"]>();
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api
      .preferences()
      .then((p) => {
        setAnalytics(Boolean(p.meeting_analytics));
        setHourlyCost(String(p.meeting_hourly_cost ?? 0));
        setAutoRecord(p.auto_record ?? "ask");
        setSkip((p.auto_record_skip ?? []).join(", "));
        setPolicy(p.auto_record_policy);
        setLoaded(true);
      })
      .catch((err) => setError(errorText(err)));
  }, []);
  const save = async () => {
    setError(null);
    setStatus(null);
    try {
      await api.updatePreferences({
        meeting_analytics: analytics,
        meeting_hourly_cost: Math.max(0, Math.round(Number(hourlyCost) || 0)),
        auto_record: autoRecord,
        auto_record_skip: skip
          .split(",")
          .map((w) => w.trim())
          .filter(Boolean)
          .slice(0, 50),
      });
      setStatus("Saved");
    } catch (err) {
      setError(errorText(err));
    }
  };
  return (
    <Card title="Meetings">
      {error && <ErrorBox>{error}</ErrorBox>}
      {!loaded && !error ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <label className="text-sm">
            <span className="font-medium">When a meeting starts (desktop app)</span>
            <select value={autoRecord} onChange={(e) => setAutoRecord(e.target.value as "off" | "ask" | "auto")} className={`${input} mt-1`}>
              <option value="off">Do nothing</option>
              <option value="ask">Ask me to record it</option>
              <option value="auto" disabled={policy?.allow_auto === false}>
                Record it automatically{policy?.allow_auto === false ? " (not allowed by your organisation)" : ""}
              </option>
            </select>
            <span className="mt-1 block text-xs text-slate-500">
              Starts when your call app (Teams, Zoom, Webex…) is using the microphone during a calendar meeting, and stops when the call ends.
              {policy?.external_ask !== false && " Meetings with people from outside your organisation are always asked about first."} Calls that aren&apos;t on your calendar are only
              ever asked about. Windows, Linux and macOS 14 or newer.
            </span>
          </label>
          <label className="text-sm">
            <span className="font-medium">Never offer to record</span>
            <input value={skip} onChange={(e) => setSkip(e.target.value)} placeholder="e.g. 1:1, interview" className={`${input} mt-1`} />
            <span className="mt-1 block text-xs text-slate-500">
              Meetings whose title contains any of these words, separated by commas.
              {policy && policy.skip_keywords.length > 0 && ` Your organisation also skips: ${policy.skip_keywords.join(", ")}.`}
            </span>
          </label>
          {autoRecord === "auto" && (
            <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800 sm:col-span-2">
              The other people on a call can&apos;t see that you&apos;re recording. Tell them each time; recording people without telling them may be against the law where
              they are.
            </p>
          )}
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" checked={analytics} onChange={(e) => setAnalytics(e.target.checked)} className="mt-1" />
            <span>
              <span className="font-medium">Meeting analytics and speaking coach</span>
              <span className="block text-xs text-slate-500">Talk time, questions and pace on your own meeting pages. Private to you; never shared.</span>
            </span>
          </label>
          <label className="text-sm">
            <span className="font-medium">Cost of an attendee-hour</span>
            <input type="number" min={0} step={100} value={hourlyCost} onChange={(e) => setHourlyCost(e.target.value)} className={`${input} mt-1`} />
            <span className="mt-1 block text-xs text-slate-500">Shows an estimated meeting cost. 0 hides it.</span>
          </label>
          <div className="flex items-center gap-2 sm:col-span-2">
            <button onClick={save} className={btn}>
              Save
            </button>
            {status && <span className="text-xs text-emerald-700">{status}</span>}
          </div>
        </div>
      )}
    </Card>
  );
}

/** Personal API tokens (external API + MCP server) and outbound webhooks. */
function IntegrationsCard() {
  const [data, setData] = useState<Integrations | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("Claude");
  const [withTranscripts, setWithTranscripts] = useState(false);
  const [shown, setShown] = useState<{ label: string; value: string } | null>(null);
  const [hook, setHook] = useState({ name: "Slack", url: "", format: "slack" as "slack" | "json" });
  const reload = useCallback(() => {
    api
      .integrations()
      .then(setData)
      .catch((e) => setError(errorText(e)));
  }, []);
  useEffect(() => {
    let live = true;
    api
      .integrations()
      .then((d) => live && setData(d))
      .catch((e) => live && setError(errorText(e)));
    return () => {
      live = false;
    };
  }, []);
  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(errorText(e));
    }
    reload();
  };
  if (!data) return error ? <ErrorBox>{error}</ErrorBox> : null;
  return (
    <Card title="Integrations">
      <div className="space-y-5 text-sm">
        {error && <ErrorBox>{error}</ErrorBox>}
        {shown && (
          <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-amber-900">
            <p className="font-medium">{shown.label}: copy it now, it won&apos;t be shown again.</p>
            <code className="mt-1 block break-all text-xs">{shown.value}</code>
          </div>
        )}
        <section>
          <h3 className="font-medium">API tokens and MCP</h3>
          <p className="text-xs text-slate-500">
            Read-only access to your meetings, notes, commitments and search for tools such as Claude. MCP server:{" "}
            <code className="break-all">{data.mcp_url}</code> (send the token as a Bearer header).
          </p>
          {data.api_tokens_enabled ? (
            <>
              <ul className="my-2 space-y-1">
                {data.tokens.map((t) => (
                  <li key={t.id} className="flex flex-wrap items-center gap-2">
                    <code>{t.prefix}…</code>
                    <span>{t.name}</span>
                    <span className="text-xs text-slate-500">
                      {t.scopes.join(", ")}
                      {t.expires_at ? ` · expires ${new Date(t.expires_at).toLocaleDateString()}` : ""}
                      {t.last_used_at ? ` · used ${new Date(t.last_used_at).toLocaleDateString()}` : " · never used"}
                    </span>
                    <button className="ml-auto text-xs text-red-700 hover:underline" onClick={() => void run(() => api.revokeToken(t.id))}>
                      Revoke
                    </button>
                  </li>
                ))}
              </ul>
              <div className="flex flex-wrap items-center gap-2">
                <input value={name} onChange={(e) => setName(e.target.value)} className={`${input} w-48`} aria-label="Token name" />
                <label className="flex items-center gap-1 text-xs">
                  <input type="checkbox" checked={withTranscripts} onChange={(e) => setWithTranscripts(e.target.checked)} />
                  include full transcripts
                </label>
                <button
                  className={btn}
                  onClick={() =>
                    void run(async () => {
                      const t = await api.createToken(name, withTranscripts ? ["read", "transcripts"] : ["read"]);
                      setShown({ label: "Your new token", value: t.token });
                    })
                  }
                >
                  Create token
                </button>
              </div>
            </>
          ) : (
            <p className="text-xs text-slate-500">Turned off on this server.</p>
          )}
        </section>
        <section>
          <h3 className="font-medium">Webhooks</h3>
          {!data.webhooks_enabled ? (
            <p className="text-xs text-slate-500">
              Turned off on this server: webhooks send meeting notes outside it. An administrator can enable them (OUTBOUND_WEBHOOKS_ENABLED).
            </p>
          ) : (
            <>
              <p className="text-xs text-slate-500">Posts meeting notes and the weekly digest to Slack or any https endpoint (signed JSON).</p>
              <ul className="my-2 space-y-1">
                {data.webhooks.map((w) => (
                  <li key={w.id} className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{w.name}</span>
                    <span className="truncate text-xs text-slate-500">
                      {w.host} · {w.format} · {w.events.join(", ")}
                      {w.last_status ? ` · last: ${w.last_status}` : ""}
                    </span>
                    <button className="ml-auto text-xs hover:underline" onClick={() => void run(() => api.testWebhook(w.id))}>
                      Send test
                    </button>
                    <button className="text-xs text-red-700 hover:underline" onClick={() => void run(() => api.deleteWebhook(w.id))}>
                      Delete
                    </button>
                  </li>
                ))}
              </ul>
              <div className="flex flex-wrap items-center gap-2">
                <input value={hook.name} onChange={(e) => setHook({ ...hook, name: e.target.value })} className={`${input} w-32`} aria-label="Webhook name" />
                <input value={hook.url} onChange={(e) => setHook({ ...hook, url: e.target.value })} placeholder="https://hooks.slack.com/services/…" className={`${input} min-w-0 flex-1`} aria-label="Webhook URL" />
                <select value={hook.format} onChange={(e) => setHook({ ...hook, format: e.target.value as "slack" | "json" })} className={`${input} w-28`} aria-label="Format">
                  <option value="slack">Slack</option>
                  <option value="json">JSON</option>
                </select>
                <button
                  className={btn}
                  onClick={() =>
                    void run(async () => {
                      const w = await api.createWebhook({ ...hook, events: data.webhook_events });
                      setShown({ label: "Signing secret", value: w.secret });
                      setHook({ ...hook, url: "" });
                    })
                  }
                >
                  Add webhook
                </button>
              </div>
            </>
          )}
        </section>
      </div>
    </Card>
  );
}

export default function SettingsPage() {
  const me = useMe();
  return (
    <>
      <h1 className="mb-6 text-2xl font-semibold tracking-tight text-slate-900">Settings</h1>
      <div className="grid grid-cols-1 gap-6">
        {me.client === "desktop" && <ThisComputerCard />}
        <SecurityCard />
        {me.has_password && <PasswordCard />}
        <AutoApprovalRules />
        <MeetingsCard />
        <IntegrationsCard />
        <Sources />
        {me.microsoft_connected && <PreferencesCard />}
        {me.microsoft_connected && <TeamsChannelsCard />}
        <TimezoneCard />
        {me.role === "admin" && <ConnectionChecks />}
      </div>
    </>
  );
}
