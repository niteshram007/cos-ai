"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Card } from "@/components/Authed";
import { Badge, ErrorBox, btn, btnPrimary } from "@cos/ui";
import { api, ApiError, errorText, type MeetingDetail, type MeetingShare, type Recording } from "@cos/api-client";
import { IconChevronLeft } from "@/components/icons";
import { DigestBody, invitationText, List, People, responseLabel, Transcript, whereLabel } from "../_components/sections";
import { durationLabel, longDate, timeRange } from "../_lib/time";

// The meeting page, laid out like a Teams meeting: header with time and join, tabs for the
// agenda, prep, notes and transcript, and the people and sharing on the side. Recordings are
// shown as their transcripts only; the audio is never played or offered for download here.

type Tab = "details" | "prep" | "notes" | "transcript";

const STATUS_TEXT: Record<Recording["status"], string> = {
  recording: "Recording in progress",
  uploaded: "Waiting to be transcribed",
  transcribing: "Transcribing (takes roughly half the recording's length)",
  done: "Transcribed",
  failed: "Transcription failed",
  deleted: "Deleted",
};

function pct(x: number) {
  return `${Math.round(x * 100)}%`;
}

/** Talk time, questions and a private speaking coach. Only the owner sees this, after opting in. */
function Analytics({ m }: { m: MeetingDetail }) {
  const a = m.analytics;
  if (!a) {
    if (m.analytics_enabled === false && m.transcripts.length > 0) {
      return (
        <Card title="Meeting analytics">
          <p className="text-sm text-slate-500">
            See talk time, questions and private speaking tips for your meetings.{" "}
            <Link href="/app/settings" className="text-brand-700 hover:underline">
              Turn on in Settings
            </Link>
            .
          </p>
        </Card>
      );
    }
    return null;
  }
  const c = a.coach;
  return (
    <Card title="Meeting analytics">
      <div className="space-y-4 text-sm">
        <p className="text-xs text-slate-500">Only you see this.</p>
        <p className="text-slate-600">
          {a.meeting.duration_minutes} min · {a.meeting.speakers} speakers · {a.meeting.questions} questions
          {a.meeting.late_start_minutes ? ` · started ${a.meeting.late_start_minutes} min late` : ""}
          {a.meeting.cost !== undefined ? ` · about ${a.meeting.cost.toLocaleString()} for ${a.meeting.cost_people} people` : ""}
        </p>
        <ul className="space-y-1.5">
          {a.speakers.map((s) => (
            <li key={s.speaker}>
              <div className="flex justify-between text-xs">
                <span className="font-medium">{s.speaker}</span>
                <span className="text-slate-500">
                  {pct(s.talk_share)} · {s.questions} question{s.questions === 1 ? "" : "s"}
                </span>
              </div>
              <div className="mt-0.5 h-1.5 rounded bg-slate-100">
                <div className="h-1.5 rounded bg-brand-500" style={{ width: pct(s.talk_share) }} />
              </div>
            </li>
          ))}
        </ul>
        {c && (
          <div className="rounded-md border border-line p-3">
            <h3 className="mb-1 font-medium">Your speaking</h3>
            <p className="text-xs text-slate-500">
              {pct(c.talk_share)} of the talking
              {c.words_per_minute ? ` · ${c.words_per_minute} words a minute` : ""} · {c.fillers_per_100_words} fillers per 100 words ·{" "}
              {c.questions_asked} question{c.questions_asked === 1 ? "" : "s"} asked
            </p>
            {c.tips.length > 0 ? <List items={c.tips} /> : <p className="mt-1 text-xs text-slate-500">Nothing to flag.</p>}
          </div>
        )}
      </div>
    </Card>
  );
}

/** Share the notes (and optionally the transcript) with colleagues who attended. They see them
 * in their own Meetings calendar. */
function Share({ m }: { m: MeetingDetail }) {
  const [state, setState] = useState<{ shares: MeetingShare[]; can: string[] } | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [withTranscript, setWithTranscript] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const load = () =>
    api
      .meetingShares(m.id)
      .then((r) => setState({ shares: r.shares, can: r.can_share_with }))
      .catch((e) => setError(errorText(e)));
  useEffect(() => {
    let live = true;
    api
      .meetingShares(m.id)
      .then((r) => live && setState({ shares: r.shares, can: r.can_share_with }))
      .catch((e) => live && setError(errorText(e)));
    return () => {
      live = false;
    };
  }, [m.id]);
  if (!state || state.can.length === 0) return null;
  const shared = new Set(state.shares.map((x) => x.email));
  const share = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await api.shareMeeting(m.id, { emails: chosen.length ? chosen : undefined, include_transcript: withTranscript });
      setState({ shares: r.shares, can: state.can });
      setChosen([]);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card title="Share with attendees">
      <p className="mb-3 text-xs text-slate-500">
        Colleagues who attended see the notes in their Meetings calendar. They never see your prep or the follow-up draft.
      </p>
      <ul className="mb-3 space-y-1.5 text-sm">
        {state.can.map((email) => {
          const s = state.shares.find((x) => x.email === email);
          return (
            <li key={email} className="flex items-center gap-2">
              {s ? (
                <>
                  <span className="min-w-0 flex-1 truncate">{email}</span>
                  <span className="text-xs text-slate-500">{s.include_transcript ? "Notes and transcript" : "Notes"}</span>
                  <button
                    type="button"
                    className="text-xs text-rose-700 hover:underline"
                    onClick={async () => {
                      await api.revokeShare(m.id, s.id).catch((e) => setError(errorText(e)));
                      await load();
                    }}
                  >
                    Stop sharing
                  </button>
                </>
              ) : (
                <label className="flex min-w-0 flex-1 items-center gap-2">
                  <input
                    type="checkbox"
                    checked={chosen.includes(email)}
                    onChange={(e) => setChosen((c) => (e.target.checked ? [...c, email] : c.filter((x) => x !== email)))}
                  />
                  <span className="truncate">{email}</span>
                </label>
              )}
            </li>
          );
        })}
      </ul>
      {state.can.some((e) => !shared.has(e)) && (
        <div className="space-y-2 text-sm">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={withTranscript} onChange={(e) => setWithTranscript(e.target.checked)} />
            Include the transcript
          </label>
          <button type="button" className={btn} disabled={busy} onClick={() => void share()}>
            {busy ? "Sharing…" : chosen.length ? `Share with ${chosen.length}` : "Share with everyone not yet shared"}
          </button>
        </div>
      )}
      {error && <p className="mt-2 text-xs text-rose-700">{error}</p>}
    </Card>
  );
}

function Prep({ m, onGenerated }: { m: MeetingDetail; onGenerated: (m: MeetingDetail) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const generate = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await api.generatePrep(m.id);
      onGenerated({ ...m, prep: r.prep, has_prep: true, prep_generated_at: new Date().toISOString() });
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 503
          ? "The AI service isn't configured on the server."
          : errorText(err, "Couldn't generate the prep pack."),
      );
    } finally {
      setBusy(false);
    }
  };
  const p = m.prep;
  const sources = p?.sources ?? {};
  return (
    <Card
      title="Prep pack"
      action={
        <button onClick={generate} disabled={busy} className={btn}>
          {busy ? "Generating…" : p ? "Regenerate" : "Generate prep"}
        </button>
      }
    >
      {error && <ErrorBox>{error}</ErrorBox>}
      {!p ? (
        !error && <p className="text-sm text-slate-500">No prep yet. It is generated about 30 minutes before the meeting.</p>
      ) : (
        <div className="space-y-4 text-sm">
          <p>{p.summary}</p>
          <p>
            <span className="font-medium">Objective: </span>
            {p.suggested_objective}
          </p>
          {p.attendees.length > 0 && (
            <div>
              <h3 className="mb-1 font-semibold text-slate-900">Who&apos;s there</h3>
              <ul className="space-y-1">
                {p.attendees.map((a, i) => (
                  <li key={i}>
                    <span className="font-medium">{a.name}</span>: <span className="text-slate-600">{a.context}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {p.open_items.length > 0 && (
            <div>
              <h3 className="mb-1 font-semibold text-slate-900">Open items</h3>
              <ul className="list-disc space-y-1 pl-5">
                {p.open_items.map((o, i) => {
                  const src = o.source_id ? sources[o.source_id] : undefined;
                  return (
                    <li key={i}>
                      {o.description}
                      {src?.web_link && (
                        <a href={src.web_link} target="_blank" rel="noreferrer" className="ml-1 text-xs text-brand-700 hover:underline">
                          source
                        </a>
                      )}
                    </li>
                  );
                })}
              </ul>
            </div>
          )}
          {(p.last_time || (p.carried_over?.length ?? 0) > 0) && (
            <div className="rounded-md border border-line bg-slate-50 p-3">
              <h3 className="mb-1 font-semibold text-slate-900">Last time</h3>
              {p.last_time && <p className="mb-1">{p.last_time}</p>}
              {(p.carried_over?.length ?? 0) > 0 && (
                <>
                  <p className="text-xs font-medium text-slate-500">Still open</p>
                  <List items={p.carried_over ?? []} />
                </>
              )}
            </div>
          )}
          {p.talking_points.length > 0 && (
            <div>
              <h3 className="mb-1 font-semibold text-slate-900">Talking points</h3>
              <List items={p.talking_points} />
            </div>
          )}
          {p.risks.length > 0 && (
            <div>
              <h3 className="mb-1 font-semibold text-rose-700">Risks</h3>
              <List items={p.risks} />
            </div>
          )}
          {m.prep_generated_at && <p className="text-xs text-slate-400">Generated {new Date(m.prep_generated_at).toLocaleString()}</p>}
        </div>
      )}
    </Card>
  );
}

function Notes({ m }: { m: MeetingDetail }) {
  const [copied, setCopied] = useState(false);
  const [recap, setRecap] = useState<{ busy: boolean; note: string | null }>({ busy: false, note: null });
  const followThrough = async () => {
    setRecap({ busy: true, note: null });
    try {
      const r = await api.followThrough(m.id);
      const parts = r.queued.map((q) =>
        q.kind === "recap" ? `recap to ${q.to.join(", ")}` : `next meeting ${q.start?.replace("T", " ")} with ${q.to.length} people`,
      );
      const skipped = r.skipped.map((x) => `${x.kind.replace("_", " ")}: ${x.reason}`);
      setRecap({ busy: false, note: `Queued for your approval: ${parts.join("; ")}.${skipped.length ? ` Skipped ${skipped.join("; ")}.` : ""}` });
    } catch (e) {
      setRecap({ busy: false, note: errorText(e) });
    }
  };
  const sendRecap = async () => {
    setRecap({ busy: true, note: null });
    try {
      const r = await api.proposeRecap(m.id);
      setRecap({ busy: false, note: `Queued for your approval: to ${r.to.join(", ")}.` });
    } catch (e) {
      setRecap({ busy: false, note: errorText(e) });
    }
  };
  const d = m.digest;
  if (!d) {
    return (
      <Card title="Meeting notes">
        <p className="text-sm text-slate-500">
          {m.transcript_status === "available"
            ? "The notes are being prepared from the transcript."
            : "Notes (summary, decisions and action items) are written once the meeting's transcript is available."}
        </p>
      </Card>
    );
  }
  const email = `Subject: ${d.follow_up_email.subject}\n\n${d.follow_up_email.body}`;
  return (
    <>
      <Card title="Meeting notes">
        <DigestBody d={d} mine />
        {m.digest_generated_at && <p className="mt-4 text-xs text-slate-400">Written {new Date(m.digest_generated_at).toLocaleString()}</p>}
      </Card>
      <Card
        title="Follow-up"
        action={
          <span className="flex flex-wrap gap-2">
            <button className={btn} disabled={recap.busy} onClick={() => void followThrough()} title="Queue the recap email and next week's session together; nothing is sent until you approve">
              Follow through
            </button>
            <button className={btn} disabled={recap.busy} onClick={() => void sendRecap()} title="Queue it to the internal attendees; nothing is sent until you approve it">
              {recap.busy ? "Queuing…" : "Send recap"}
            </button>
            <button
              className={btn}
              onClick={async () => {
                try {
                  await navigator.clipboard.writeText(email);
                  setCopied(true);
                  setTimeout(() => setCopied(false), 2000);
                } catch {
                  setCopied(false);
                }
              }}
            >
              {copied ? "Copied" : "Copy"}
            </button>
          </span>
        }
      >
        {recap.note && (
          <p className="mb-2 text-xs text-slate-600" role="status">
            {recap.note}{" "}
            {recap.note.startsWith("Queued") && (
              <Link href="/app/approvals" className="text-brand-700 hover:underline">
                Review in Approvals
              </Link>
            )}
          </p>
        )}
        <pre className="rounded-md border border-line bg-slate-50 p-3 font-sans text-sm whitespace-pre-wrap text-slate-700">{email}</pre>
      </Card>
    </>
  );
}

/** Transcripts (from Teams or from a recording). The recording itself is not played here. */
function Transcripts({ m, focus, onDeleted }: { m: MeetingDetail; focus: number | null; onDeleted: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const recordings = m.recordings ?? [];
  const byRecording = new Map(m.transcripts.filter((t) => t.recording_id).map((t) => [t.recording_id as string, t]));
  const others = m.transcripts.filter((t) => !t.recording_id);

  const remove = async (r: Recording) => {
    if (!window.confirm("Delete this recording? Its transcript and the notes made from it are deleted. This can't be undone.")) return;
    setError(null);
    try {
      await api.deleteRecording(r.id);
      onDeleted();
    } catch (e) {
      setError(errorText(e));
    }
  };
  const copy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(id);
      setTimeout(() => setCopied(null), 2000);
    } catch {
      setCopied(null);
    }
  };
  const copyButton = (id: string, text: string) => (
    <button type="button" className={btn} onClick={() => void copy(id, text)}>
      {copied === id ? "Copied" : "Copy transcript"}
    </button>
  );

  if (recordings.length === 0 && others.length === 0) {
    return (
      <Card title="Transcript">
        <p className="text-sm text-slate-500">
          {m.transcript_status === "pending"
            ? "The Teams transcript isn't available yet."
            : "No transcript for this meeting. Record it from the Meetings page (in the desktop app or this browser), or upload a recording there."}
        </p>
      </Card>
    );
  }
  return (
    <>
      {recordings.map((r) => {
        const t = byRecording.get(r.id);
        const text = t?.text ?? t?.excerpt ?? "";
        return (
          <Card key={r.id} title={r.origin === "upload" ? "Transcript of uploaded recording" : "Transcript"} action={text ? copyButton(r.id, text) : undefined}>
            <div className="mb-3 flex flex-wrap items-center gap-2 text-sm text-slate-600">
              <Badge tone={r.status === "failed" ? "bad" : r.status === "done" ? "good" : "neutral"}>{STATUS_TEXT[r.status]}</Badge>
              {r.error && <span className="text-xs text-slate-500">{r.error}</span>}
              {t?.accuracy === "pending" && (
                <span className="text-xs text-slate-500">
                  Quick transcript. A more accurate one is being made; it replaces this, and the notes are rewritten from it.
                </span>
              )}
              {t?.accuracy === "done" && <span className="text-xs text-slate-500">Accurate transcript</span>}
              <button type="button" className="ml-auto text-xs text-rose-700 hover:underline" onClick={() => void remove(r)}>
                Delete recording and transcript
              </button>
            </div>
            {text ? <Transcript text={text} focus={focus} /> : null}
          </Card>
        );
      })}
      {others.map((t) => (
        <Card key={t.id} title="Teams transcript" action={copyButton(t.id, t.text ?? t.excerpt)}>
          <Transcript text={t.text ?? t.excerpt} focus={focus} />
        </Card>
      ))}
      {error && <ErrorBox>{error}</ErrorBox>}
    </>
  );
}

function Details({ m }: { m: MeetingDetail }) {
  const agenda = invitationText(m.body);
  return (
    <>
      <Card title="Agenda">
        {agenda ? (
          <p className="max-h-[28rem] overflow-y-auto text-sm leading-relaxed whitespace-pre-wrap text-slate-700">{agenda}</p>
        ) : (
          <p className="text-sm text-slate-500">The invitation has no agenda.</p>
        )}
      </Card>
      {m.related.length > 0 && (
        <Card title="Related messages">
          <ul className="divide-y divide-line text-sm">
            {m.related.map((r) => (
              <li key={r.id} className="py-2 first:pt-0 last:pb-0">
                <a href={r.web_link ?? undefined} target="_blank" rel="noreferrer" className="block truncate font-medium text-slate-800 hover:underline">
                  {r.subject ?? "(no subject)"}
                </a>
                <div className="text-xs text-slate-500">
                  {r.author ?? "Unknown"} · {new Date(r.occurred_at).toLocaleDateString()}
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </>
  );
}

export default function MeetingPage() {
  const { id } = useParams<{ id: string }>();
  const [m, setM] = useState<MeetingDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [now] = useState(() => Date.now());
  const [tab, setTab] = useState<Tab | null>(null);
  // A citation can link to a moment: /app/meetings/<id>#t=<seconds>.
  const [focus, setFocus] = useState<number | null>(null);

  useEffect(() => {
    api
      .meeting(id)
      .then(setM)
      .catch((err) => setError(err instanceof ApiError && err.status === 404 ? "Meeting not found." : errorText(err)));
  }, [id]);

  useEffect(() => {
    const read = () => {
      const hit = /^#t=(\d+)$/.exec(window.location.hash);
      setFocus(hit ? Number(hit[1]) : null);
      if (hit) setTab("transcript");
    };
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);

  if (error) return <ErrorBox>{error}</ErrorBox>;
  if (!m) return <p className="text-sm text-slate-500">Loading…</p>;

  const start = new Date(m.start);
  const end = m.end ? new Date(m.end) : start;
  const upcoming = end.getTime() > now;
  const where = whereLabel(m);
  const reply = m.response && m.response !== "organizer" ? responseLabel(m.response) : null;
  const tabs: { id: Tab; label: string }[] = [
    { id: "details", label: "Details" },
    { id: "prep", label: "Prep" },
    { id: "notes", label: "Notes" },
    { id: "transcript", label: "Transcript" },
  ];
  const current: Tab = tab ?? (upcoming ? (m.has_prep ? "prep" : "details") : m.has_digest ? "notes" : m.transcripts.length ? "transcript" : "details");
  const reload = () => void api.meeting(m.id).then(setM).catch(() => undefined);

  return (
    <>
      <Link href="/app/meetings" className="inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800">
        <IconChevronLeft className="h-4 w-4" />
        Meetings
      </Link>

      <header className="mt-3 mb-5 border-b border-line pb-5">
        <div className="flex flex-wrap items-start gap-3">
          <div className="min-w-0 flex-1">
            <h1 className={`text-2xl font-semibold tracking-tight break-words text-slate-900 ${m.is_cancelled ? "line-through" : ""}`}>
              {m.subject ?? "(no title)"}
            </h1>
            <p className="mt-1 text-sm text-slate-600">
              {longDate(start)} · {m.is_all_day ? "All day" : `${timeRange(start, end)} (${durationLabel(start, end)})`}
            </p>
            {where && <p className="mt-0.5 text-sm text-slate-600">{where}</p>}
            <div className="mt-2 flex flex-wrap gap-1.5">
              {m.is_cancelled && <Badge tone="bad">Cancelled</Badge>}
              {m.source === "adhoc_meeting" && <Badge tone="neutral">Recorded conversation</Badge>}
              {reply && <Badge tone="neutral">{reply.label}</Badge>}
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            {m.join_url && !m.is_cancelled && upcoming && (
              <a href={m.join_url} target="_blank" rel="noreferrer" className={btnPrimary}>
                Join
              </a>
            )}
            {m.web_link && (
              <a href={m.web_link} target="_blank" rel="noreferrer" className={btn}>
                Open in Outlook
              </a>
            )}
          </div>
        </div>
      </header>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="min-w-0 lg:col-span-2">
          <div role="tablist" aria-label="Meeting" className="mb-4 flex gap-1 border-b border-line">
            {tabs.map((t) => (
              <button
                key={t.id}
                role="tab"
                type="button"
                aria-selected={current === t.id}
                onClick={() => setTab(t.id)}
                className={`-mb-px border-b-2 px-3 py-2 text-sm transition ${
                  current === t.id ? "border-brand-600 font-medium text-slate-900" : "border-transparent text-slate-500 hover:text-slate-800"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
          <div role="tabpanel" className="space-y-6">
            {current === "details" && <Details m={m} />}
            {current === "prep" && <Prep m={m} onGenerated={setM} />}
            {current === "notes" && <Notes m={m} />}
            {current === "transcript" && <Transcripts m={m} focus={focus} onDeleted={reload} />}
          </div>
        </div>
        <aside className="space-y-6">
          <Card title={`People (${m.attendees.length})`}>
            {m.attendees.length ? <People attendees={m.attendees} /> : <p className="text-sm text-slate-500">No attendees listed.</p>}
          </Card>
          <Share m={m} />
          <Analytics m={m} />
        </aside>
      </div>
    </>
  );
}
