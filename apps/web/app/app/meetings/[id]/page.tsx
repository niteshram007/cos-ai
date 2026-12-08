"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Card, fmtTime } from "@/components/Authed";
import { Badge, ErrorBox, btn } from "@cos/ui";
import { api, ApiError, errorText, type MeetingDetail, type MeetingShare, type Recording } from "@cos/api-client";

const LINE = /^\[((?:\d+:)?\d{2}:\d{2})\] ([^:]{1,120}): (.*)$/;

function seconds(stamp: string): number {
  return stamp.split(":").reduce((total, part) => total * 60 + Number(part), 0);
}

function duration(s: number | null): string {
  if (s == null) return "";
  const m = Math.floor(s / 60);
  return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : m > 0 ? `${m} min` : `${s} s`;
}

const STATUS_TEXT: Record<Recording["status"], string> = {
  recording: "Recording…",
  uploaded: "Waiting to be transcribed",
  transcribing: "Transcribing…",
  done: "Transcribed",
  failed: "Transcription failed",
  deleted: "Deleted",
};

/** Transcript lines with clickable timestamps that seek the recording's audio player. */
function Transcript({ text, onSeek, focus }: { text: string; onSeek?: (s: number) => void; focus?: number | null }) {
  // The line a citation points at: the last one starting at or before `focus` seconds.
  const lines = text.split("\n");
  let target = -1;
  if (focus != null) {
    lines.forEach((line, i) => {
      const m = LINE.exec(line);
      if (m && seconds(m[1]) <= focus) target = i;
    });
  }
  const focused = useRef<HTMLParagraphElement | null>(null);
  useEffect(() => {
    focused.current?.scrollIntoView({ block: "center" });
  }, [target]);
  return (
    <div className="max-h-[32rem] space-y-1.5 overflow-y-auto rounded-md bg-slate-50 p-3 text-sm dark:bg-slate-950">
      {lines.map((line, i) => {
        const m = LINE.exec(line);
        if (!m) return <p key={i} className="whitespace-pre-wrap">{line}</p>;
        return (
          <p
            key={i}
            ref={i === target ? focused : undefined}
            className={i === target ? "rounded bg-amber-100 px-1 dark:bg-amber-900/40" : undefined}
          >
            {onSeek ? (
              <button type="button" onClick={() => onSeek(seconds(m[1]))} className="mr-2 font-mono text-xs text-brand-700 hover:underline dark:text-brand-100" title="Play from here">
                {m[1]}
              </button>
            ) : (
              <span className="mr-2 font-mono text-xs text-slate-500">{m[1]}</span>
            )}
            <span className="font-medium">{m[2]}:</span> {m[3]}
          </p>
        );
      })}
    </div>
  );
}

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
            <Link href="/app/settings" className="text-brand-700 hover:underline dark:text-brand-100">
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
    <Card title="Meeting analytics · only you see this">
      <div className="space-y-4 text-sm">
        <p className="text-slate-600 dark:text-slate-300">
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
              <div className="mt-0.5 h-1.5 rounded bg-slate-100 dark:bg-slate-800">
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
            {c.tips.length > 0 ? <List items={c.tips} /> : <p className="mt-1 text-xs text-slate-500">Nothing to flag. Nicely done.</p>}
          </div>
        )}
      </div>
    </Card>
  );
}

function Share({ m }: { m: MeetingDetail }) {
  const [state, setState] = useState<{ shares: MeetingShare[]; can: string[] } | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [withTranscript, setWithTranscript] = useState(false);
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
      <p className="mb-2 text-xs text-slate-500">
        Colleagues who attended can read the notes under “Shared with me”. They never see the audio or your prep.
      </p>
      <ul className="mb-3 space-y-1 text-sm">
        {state.can.map((email) => {
          const s = state.shares.find((x) => x.email === email);
          return (
            <li key={email} className="flex items-center gap-2">
              {s ? (
                <>
                  <Badge tone="good">Shared</Badge>
                  <span className="min-w-0 flex-1 truncate">{email}</span>
                  {s.include_transcript && <span className="text-xs text-slate-500">with transcript</span>}
                  <button
                    type="button"
                    className="text-xs text-red-700 hover:underline dark:text-red-300"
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
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={withTranscript} onChange={(e) => setWithTranscript(e.target.checked)} />
            Include the transcript
          </label>
          <button type="button" className={btn} disabled={busy} onClick={() => void share()}>
            {busy ? "Sharing…" : chosen.length ? `Share with ${chosen.length}` : "Share with everyone not yet shared"}
          </button>
        </div>
      )}
      {error && <p className="mt-2 text-xs text-red-700">{error}</p>}
    </Card>
  );
}

function Recordings({ m, onDeleted }: { m: MeetingDetail; onDeleted: () => void }) {
  const players = useRef<Record<string, HTMLAudioElement | null>>({});
  const [error, setError] = useState<string | null>(null);
  // A citation can link to a moment: /app/meetings/<id>#t=<seconds>.
  const [focus, setFocus] = useState<number | null>(null);
  useEffect(() => {
    const read = () => {
      const hit = /^#t=(\d+)$/.exec(window.location.hash);
      setFocus(hit ? Number(hit[1]) : null);
    };
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);
  useEffect(() => {
    if (focus == null) return;
    for (const el of Object.values(players.current)) {
      if (el) el.currentTime = focus; // cue the player there; playing stays the user's choice
    }
  }, [focus]);
  const recordings = m.recordings ?? [];
  const byRecording = new Map(m.transcripts.filter((t) => t.recording_id).map((t) => [t.recording_id as string, t]));
  const others = m.transcripts.filter((t) => !t.recording_id);

  const remove = async (r: Recording) => {
    if (!window.confirm("Delete this recording? Its audio, transcript and the notes made from it are deleted. This can't be undone.")) return;
    setError(null);
    try {
      await api.deleteRecording(r.id);
      onDeleted();
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <>
      {recordings.map((r) => {
        const t = byRecording.get(r.id);
        const seek = (s: number) => {
          const el = players.current[r.id];
          if (!el) return;
          el.currentTime = s;
          void el.play();
        };
        return (
          <Card key={r.id} title={r.origin === "upload" ? "Uploaded recording" : "Recording"}>
            <div className="mb-3 flex flex-wrap items-center gap-2 text-sm text-slate-600 dark:text-slate-300">
              <Badge tone={r.status === "failed" ? "bad" : r.status === "done" ? "good" : "neutral"}>{STATUS_TEXT[r.status]}</Badge>
              <span>{duration(r.duration_seconds)}</span>
              {r.error && <span className="text-xs text-slate-500">· {r.error}</span>}
              <button type="button" className="ml-auto text-xs text-red-700 hover:underline dark:text-red-300" onClick={() => void remove(r)}>
                Delete recording
              </button>
            </div>
            {r.has_audio ? (
              <audio
                ref={(el) => {
                  players.current[r.id] = el;
                }}
                controls
                preload="none"
                src={api.recordingAudioUrl(r.id)}
                className="mb-3 w-full"
              />
            ) : (
              <p className="mb-3 text-xs text-slate-500">The audio is no longer kept; the transcript stays.</p>
            )}
            {t?.text ? <Transcript text={t.text} onSeek={r.has_audio ? seek : undefined} focus={focus} /> : null}
          </Card>
        );
      })}
      {others.length > 0 && (
        <Card title="Transcript">
          {others.map((t) => (
            <Transcript key={t.id} text={t.text ?? t.excerpt} focus={focus} />
          ))}
        </Card>
      )}
      {error && <ErrorBox>{error}</ErrorBox>}
    </>
  );
}

function List({ items }: { items: string[] }) {
  return (
    <ul className="list-disc space-y-1 pl-5 text-sm">
      {items.map((x, i) => (
        <li key={i}>{x}</li>
      ))}
    </ul>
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
              <h3 className="mb-1 font-medium">Who&apos;s there</h3>
              <ul className="space-y-1">
                {p.attendees.map((a, i) => (
                  <li key={i}>
                    <span className="font-medium">{a.name}</span> — <span className="text-slate-600 dark:text-slate-300">{a.context}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {p.open_items.length > 0 && (
            <div>
              <h3 className="mb-1 font-medium">Open items</h3>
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
            <div className="rounded-md border border-brand-200 bg-brand-50/50 p-3 dark:border-slate-700 dark:bg-slate-950">
              <h3 className="mb-1 font-medium">Last time</h3>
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
              <h3 className="mb-1 font-medium">Talking points</h3>
              <List items={p.talking_points} />
            </div>
          )}
          {p.risks.length > 0 && (
            <div>
              <h3 className="mb-1 font-medium text-rose-700">Risks</h3>
              <List items={p.risks} />
            </div>
          )}
          {m.prep_generated_at && (
            <p className="text-xs text-slate-400">Generated {new Date(m.prep_generated_at).toLocaleString()}</p>
          )}
        </div>
      )}
    </Card>
  );
}

function Digest({ m }: { m: MeetingDetail }) {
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
      <Card title="Digest">
        <p className="text-sm text-slate-500">
          {m.transcript_status === "available"
            ? "The digest is being prepared from the transcript."
            : "A digest is written automatically once the meeting transcript is available."}
        </p>
      </Card>
    );
  }
  const email = `Subject: ${d.follow_up_email.subject}\n\n${d.follow_up_email.body}`;
  return (
    <Card title="Digest">
      <div className="space-y-4 text-sm">
        <p>{d.summary}</p>
        {d.decisions.length > 0 && (
          <div>
            <h3 className="mb-1 font-medium">Decisions</h3>
            <ul className="list-disc space-y-1 pl-5">
              {d.decisions.map((x, i) => (
                <li key={i}>
                  {x.description}
                  {x.decided_by && <span className="text-slate-500"> — {x.decided_by}</span>}
                </li>
              ))}
            </ul>
          </div>
        )}
        {d.action_items.length > 0 && (
          <div>
            <h3 className="mb-1 font-medium">Action items</h3>
            <ul className="space-y-1">
              {d.action_items.map((a, i) => (
                <li key={i} className="flex flex-wrap items-center gap-2">
                  <Badge tone={a.owner_is_ceo ? "warn" : "neutral"}>{a.owner_is_ceo ? "You" : a.owner_name ?? "Someone"}</Badge>
                  <span>{a.description}</span>
                  {a.due_date && <span className="text-xs text-slate-500">due {a.due_date}</span>}
                </li>
              ))}
            </ul>
          </div>
        )}
        {d.open_questions.length > 0 && (
          <div>
            <h3 className="mb-1 font-medium">Open questions</h3>
            <List items={d.open_questions} />
          </div>
        )}
        {(d.chapters?.length ?? 0) > 0 && (
          <div>
            <h3 className="mb-1 font-medium">Chapters</h3>
            <ol className="space-y-0.5">
              {d.chapters?.map((c, i) => (
                <li key={i} className="flex gap-2">
                  <span className="w-12 shrink-0 font-mono text-xs leading-5 text-slate-500">{c.start}</span>
                  <span>{c.title}</span>
                </li>
              ))}
            </ol>
          </div>
        )}
        {(d.key_questions?.length ?? 0) > 0 && (
          <div>
            <h3 className="mb-1 font-medium">Key questions</h3>
            <ul className="space-y-1.5">
              {d.key_questions?.map((q, i) => (
                <li key={i}>
                  <span className="font-medium">{q.question}</span>{" "}
                  {q.answered ? (
                    <span className="text-slate-600 dark:text-slate-300">— {q.answer ?? "answered"}</span>
                  ) : (
                    <Badge tone="warn">Unanswered</Badge>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
        <div>
          <div className="mb-1 flex items-center justify-between">
            <h3 className="font-medium">Follow-up email draft</h3>
            <span className="flex gap-2">
            <button className={btn} disabled={recap.busy} onClick={() => void followThrough()} title="Queue the recap email and next week's session together; nothing is sent until you approve">
              Follow through…
            </button>
            <button className={btn} disabled={recap.busy} onClick={() => void sendRecap()} title="Queue it to the internal attendees; nothing is sent until you approve it">
              {recap.busy ? "Queuing…" : "Send recap…"}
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
          </div>
          {recap.note && (
            <p className="mb-2 text-xs text-slate-600 dark:text-slate-300" role="status">
              {recap.note}{" "}
              {recap.note.startsWith("Queued") && (
                <Link href="/app/approvals" className="text-brand-700 hover:underline dark:text-brand-100">
                  Review in Approvals
                </Link>
              )}
            </p>
          )}
          <pre className="rounded-md bg-slate-50 p-3 text-xs whitespace-pre-wrap dark:bg-slate-950">{email}</pre>
        </div>
      </div>
    </Card>
  );
}

function Meeting() {
  const { id } = useParams<{ id: string }>();
  const [m, setM] = useState<MeetingDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [now] = useState(() => Date.now());

  useEffect(() => {
    api
      .meeting(id)
      .then(setM)
      .catch((err) => setError(err instanceof ApiError && err.status === 404 ? "Meeting not found." : errorText(err)));
  }, [id]);

  if (error) return <ErrorBox>{error}</ErrorBox>;
  if (!m) return <p className="text-sm text-slate-500">Loading…</p>;

  const day = new Date(m.start).toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
  return (
    <>
      <Link href="/app/meetings" className="text-xs text-brand-700 hover:underline dark:text-brand-100">
        ← Meetings
      </Link>
      <div className="mt-2 mb-6">
        <h1 className={`text-2xl font-semibold break-words ${m.is_cancelled ? "line-through" : ""}`}>{m.subject ?? "(no title)"}</h1>
        <p className="mt-1 text-sm text-slate-500">
          {day} · {fmtTime(m.start)}
          {m.end ? `–${fmtTime(m.end)}` : ""}
          {m.location ? ` · ${m.location}` : ""}
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          {m.is_cancelled && <Badge tone="bad">Cancelled</Badge>}
          {m.join_url && !m.is_cancelled && Date.parse(m.end ?? m.start) > now && (
            <a href={m.join_url} target="_blank" rel="noreferrer" className={btn}>
              Join Teams meeting
            </a>
          )}
          {m.web_link && (
            <a href={m.web_link} target="_blank" rel="noreferrer" className={btn}>
              Open in Outlook
            </a>
          )}
        </div>
      </div>
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <Prep m={m} onGenerated={setM} />
          <Digest m={m} />
          <Recordings m={m} onDeleted={() => void api.meeting(m.id).then(setM).catch(() => undefined)} />
        </div>
        <div className="space-y-6">
          <Share m={m} />
          <Analytics m={m} />
          <Card title={`Attendees (${m.attendees.length})`}>
            <ul className="space-y-1 text-sm">
              {m.attendees.map((a, i) => (
                <li key={i} className="truncate">
                  {a.name ?? a.email}
                  {a.name && a.email && <span className="text-xs text-slate-500"> · {a.email}</span>}
                </li>
              ))}
            </ul>
          </Card>
          {m.body && (
            <Card title="Invitation">
              <p className="max-h-64 overflow-y-auto text-sm whitespace-pre-wrap text-slate-600 dark:text-slate-300">{m.body}</p>
            </Card>
          )}
          {m.related.length > 0 && (
            <Card title="Related messages">
              <ul className="space-y-3 text-sm">
                {m.related.map((r) => (
                  <li key={r.id}>
                    <a href={r.web_link ?? undefined} target="_blank" rel="noreferrer" className="block truncate font-medium hover:underline">
                      {r.subject ?? "(no subject)"}
                    </a>
                    <div className="text-xs text-slate-500">
                      {r.author ?? "unknown"} · {new Date(r.occurred_at).toLocaleDateString()}
                    </div>
                  </li>
                ))}
              </ul>
            </Card>
          )}
        </div>
      </div>
    </>
  );
}

export default function MeetingPage() {
  return (
    <>
      <Meeting />
    </>
  );
}
