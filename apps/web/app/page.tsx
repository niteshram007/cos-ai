import Link from "next/link";
import { DownloadButton, PublicFooter, PublicHeader } from "@/components/marketing";

const SURFACES = [
  {
    name: "Web",
    status: "Available",
    body: "Daily brief, meetings, commitments, approvals and chat across your Microsoft 365 — from any browser.",
  },
  {
    name: "Desktop",
    status: "macOS · Windows · Linux",
    body: "A native app with a local agent that works with your files, browser, documents and applications — under permissions you control.",
  },
  {
    name: "Mobile",
    status: "Coming soon",
    body: "Talk to your Chief of Staff, get alerts, and approve or stop work from your phone with biometrics.",
  },
  {
    name: "Wear OS",
    status: "Coming soon",
    body: "Voice commands, alerts and one-tap approvals on your wrist — and a Stop button for everything.",
  },
];

const CAPABILITIES = [
  ["Persistent context", "Email, calendar, Teams, meetings and transcripts in one memory that every device shares."],
  ["Acts, not just answers", "Drafts, schedules, follows up, and runs multi-step tasks on your desktop."],
  ["Proactive", "A morning brief, meeting prep 30 minutes before, digests and commitments that track themselves."],
  ["Live everywhere", "Start a task from your watch, watch it run on your laptop, approve it from your phone."],
];

const FLOOR = [
  "Sending or posting anything outside your organisation",
  "Payments, purchases, transfers or trades",
  "Typing passwords or codes, installing software, admin access",
  "Deleting outside the agent's workspace, or many files at once",
  "Uploading your local files to any site or service",
];

export default function LandingPage() {
  return (
    <div className="flex min-h-screen flex-col">
      <PublicHeader />
      <main className="flex-1">
        <section className="mx-auto max-w-6xl px-4 pt-10 pb-16 md:px-8 md:pt-20">
          <p className="text-xs font-semibold tracking-widest text-brand-700 uppercase dark:text-brand-100">
            Your AI Chief of Staff
          </p>
          <h1 className="mt-3 max-w-3xl text-3xl leading-tight font-semibold tracking-tight sm:text-5xl">
            One autonomous intelligence. Multiple interfaces.
          </h1>
          <p className="mt-4 max-w-2xl text-base text-slate-600 sm:text-lg dark:text-slate-300">
            Persistent context, and the ability to act across your digital environment — your inbox, your
            calendar, your meetings, and your desktop.
          </p>
          <div className="mt-8 flex flex-col gap-3 sm:flex-row">
            <DownloadButton />
            <Link
              href="/app"
              className="inline-flex items-center justify-center rounded-lg border border-slate-300 px-5 py-3 text-sm font-medium hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-900"
            >
              Open the web app
            </Link>
          </div>
        </section>

        <section className="border-y border-slate-200 bg-white py-14 dark:border-slate-800 dark:bg-slate-900">
          <div className="mx-auto max-w-6xl px-4 md:px-8">
            <h2 className="text-xl font-semibold">One brain, every surface</h2>
            <p className="mt-1 max-w-2xl text-sm text-slate-500">
              The same agent and the same memory behind every interface. Devices pair securely and can be revoked
              instantly.
            </p>
            <div className="mt-8 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {SURFACES.map((s) => (
                <div key={s.name} className="rounded-xl border border-slate-200 p-5 dark:border-slate-800">
                  <div className="flex items-baseline justify-between gap-2">
                    <h3 className="font-semibold">{s.name}</h3>
                    <span
                      className={`text-[11px] whitespace-nowrap ${s.status === "Coming soon" ? "text-slate-400" : "text-emerald-700 dark:text-emerald-400"}`}
                    >
                      {s.status}
                    </span>
                  </div>
                  <p className="mt-2 text-sm text-slate-600 dark:text-slate-300">{s.body}</p>
                </div>
              ))}
            </div>
          </div>
        </section>

        <section className="mx-auto max-w-6xl px-4 py-14 md:px-8">
          <h2 className="text-xl font-semibold">What it does</h2>
          <div className="mt-6 grid grid-cols-1 gap-6 sm:grid-cols-2">
            {CAPABILITIES.map(([title, body]) => (
              <div key={title}>
                <h3 className="font-medium">{title}</h3>
                <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">{body}</p>
              </div>
            ))}
          </div>
        </section>

        <section className="bg-slate-900 py-14 text-slate-100 dark:bg-black">
          <div className="mx-auto grid max-w-6xl grid-cols-1 gap-8 px-4 md:grid-cols-2 md:px-8">
            <div>
              <h2 className="text-xl font-semibold">Powerful, with a floor you can trust</h2>
              <p className="mt-3 text-sm text-slate-300">
                You choose how autonomous each tool is — from &ldquo;ask every time&rdquo; to fully automatic. A short
                list of irreversible actions always waits for you, on any device, at every level. A kill switch on
                your desktop, phone and watch stops the agent within a second.
              </p>
              <p className="mt-3 text-sm text-slate-300">
                Web pages, documents and emails are treated as data, never as instructions, so a malicious page
                can&apos;t point the agent at your files.
              </p>
            </div>
            <div className="rounded-xl border border-slate-700 p-5">
              <h3 className="text-sm font-semibold tracking-wide text-slate-300 uppercase">Always asks first</h3>
              <ul className="mt-3 space-y-2 text-sm">
                {FLOOR.map((f) => (
                  <li key={f} className="flex gap-2">
                    <span aria-hidden="true" className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400" />
                    {f}
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </section>

        <section className="mx-auto max-w-6xl px-4 py-16 text-center md:px-8">
          <h2 className="text-2xl font-semibold">Get the desktop app</h2>
          <p className="mt-2 text-sm text-slate-500">Sign in with your work account after installing. Access is by invitation.</p>
          <div className="mt-6 flex justify-center">
            <DownloadButton />
          </div>
        </section>
      </main>
      <PublicFooter />
    </div>
  );
}
