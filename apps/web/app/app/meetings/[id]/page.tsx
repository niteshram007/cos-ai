"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Card, fmtTime } from "@/components/Authed";
import { Badge, ErrorBox, btn } from "@cos/ui";
import { api, ApiError, errorText, type MeetingDetail, type Recording } from "@cos/api-client";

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
function Transcript({ text, onSeek }: { text: string; onSeek?: (s: number) => void }) {
  return (
    <div className="max-h-[32rem] space-y-1.5 overflow-y-auto rounded-md bg-slate-50 p-3 text-sm dark:bg-slate-950">
      {text.split("\n").map((line, i) => {
        const m = LINE.exec(line);
        if (!m) return <p key={i} className="whitespace-pre-wrap">{line}</p>;
        return (
          <p key={i}>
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

function Recordings({ m, onDeleted }: { m: MeetingDetail; onDeleted: () => void }) {
  const players = useRef<Record<string, HTMLAudioElement | null>>({});
  const [error, setError] = useState<string | null>(null);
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
            {t?.text ? <Transcript text={t.text} onSeek={r.has_audio ? seek : undefined} /> : null}
          </Card>
        );
      })}
      {others.length > 0 && (
        <Card title="Transcript">
          {others.map((t) => (
            <Transcript key={t.id} text={t.text ?? t.excerpt} />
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
        <div>
          <div className="mb-1 flex items-center justify-between">
            <h3 className="font-medium">Follow-up email draft</h3>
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
          </div>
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
