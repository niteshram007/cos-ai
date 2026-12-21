import Link from "next/link";
import { PublicFooter, PublicHeader } from "@/components/marketing";

/** The public landing page (2026-12-21): what Chief of Staff is, what it does and how it keeps
 *  data safe, with one way in: sign in. Downloads are hidden for now (the app is web based). */

const CAPABILITIES: { title: string; body: string }[] = [
  {
    title: "A brief every morning",
    body: "Before your first meeting: what needs you today, who is waiting on a reply, which meetings clash and what is overdue. Updated through the day as things change.",
  },
  {
    title: "Meetings, prepared and recorded",
    body: "An agenda and background before each meeting. Afterwards, a transcript, a summary, the decisions taken and the actions agreed, by whom and by when.",
  },
  {
    title: "Commitments that don't slip",
    body: "Promises made in email and meetings are picked up automatically: what you owe others and what they owe you, with due dates and gentle reminders.",
  },
  {
    title: "An inbox sorted by what matters",
    body: "Emails that need your reply come first. Risky requests, such as a supplier changing bank details, are flagged before you act on them.",
  },
  {
    title: "Answers from your own work",
    body: "Ask about a person, a project, a document or a past decision. Answers come from your mail, meetings and files, with links to the source.",
  },
  {
    title: "Action, with your approval",
    body: "Draft and send replies in the same email thread, message colleagues on Teams and schedule meetings. Nothing is sent until you approve it.",
  },
];

const OUTCOMES: { title: string; body: string }[] = [
  { title: "Start the day focused", body: "Know the three things that matter most before you open your inbox." },
  { title: "Walk in prepared", body: "Every meeting comes with context: the last discussion, open actions and who is attending." },
  { title: "Keep every promise", body: "Follow-ups are tracked for you, so nothing agreed in a meeting is forgotten." },
  { title: "Spend less time on email", body: "Replies drafted for you, addressed to the right people, in the right thread." },
];

const STEPS: { title: string; body: string }[] = [
  {
    title: "Sign in with your Mindteck account",
    body: "Use your Microsoft work account. There is nothing to install; it runs in your browser.",
  },
  {
    title: "It learns your working day",
    body: "Chief of Staff reads your Outlook mail and calendar and your Teams chats, and builds a picture of your people, projects and commitments.",
  },
  {
    title: "You stay in control",
    body: "Ask it anything, review its suggestions and approve what it sends. It works for you, and only for you.",
  },
];

const TRUST: { title: string; body: string }[] = [
  { title: "Microsoft sign-in", body: "Your Mindteck work account, with the company's sign-in policies and two-step verification." },
  { title: "Private to you", body: "Each person's data is theirs alone. Administrators manage access and usage, not your content." },
  { title: "Hosted by Mindteck", body: "Data is stored on Mindteck's own server, and Microsoft sign-in tokens are encrypted. The AI model receives only what each request needs." },
  { title: "You approve every send", body: "Emails, messages and meeting changes go out only after you say yes." },
  { title: "Everything is recorded", body: "Each action is written to a tamper-evident activity log that administrators can review." },
  { title: "Permissions set by IT", body: "Access to Microsoft 365 is granted by Mindteck IT in Microsoft Entra, and can be withdrawn at any time." },
];

const FAQ: { q: string; a: string }[] = [
  {
    q: "Who can use Chief of Staff?",
    a: "Mindteck employees who have been given access by an administrator. If you can't sign in, ask your administrator to invite you.",
  },
  {
    q: "What do I need?",
    a: "A Mindteck Microsoft 365 account and a web browser. Open the address your administrator gave you and sign in.",
  },
  {
    q: "Will it send emails on my behalf without asking?",
    a: "No. It can prepare drafts, but anything that leaves the company, such as an email, a Teams message or a meeting invitation, waits for your approval.",
  },
  {
    q: "Can my manager or the administrators read my email through it?",
    a: "No. Administrators can see who has access and how much AI each person uses. They can't see your mail, chats or conversations.",
  },
  {
    q: "How does it know what is important?",
    a: "It looks at who is writing, what they are asking, deadlines, and how a message relates to your meetings and commitments. You can correct it at any time, and tell it what matters to you.",
  },
  {
    q: "Where do the answers come from?",
    a: "From your own Microsoft 365 data. Answers link back to the email, meeting or document they are based on, so you can check them.",
  },
];

function Check() {
  return (
    <svg viewBox="0 0 20 20" className="mt-0.5 h-4 w-4 shrink-0 text-brand-600" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
      <path d="m4.5 10.5 3.5 3.5 7.5-8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/** A static picture of the Today page (illustrative data, no real names). */
function ProductPreview() {
  const rows = [
    ["09:30", "Leadership sync", "Board room · 6 people"],
    ["11:00", "Client review: Q1 delivery", "Teams · You haven't replied"],
    ["15:00", "1:1 with your team lead", "Teams"],
  ];
  return (
    <div className="overflow-hidden rounded-xl border border-line bg-white shadow-[0_20px_50px_-20px_rgba(18,40,75,0.25)]" aria-hidden="true">
      <div className="flex items-center gap-1.5 border-b border-line bg-slate-50 px-4 py-2.5">
        <span className="h-2.5 w-2.5 rounded-full bg-slate-200" />
        <span className="h-2.5 w-2.5 rounded-full bg-slate-200" />
        <span className="h-2.5 w-2.5 rounded-full bg-slate-200" />
        <span className="ml-3 text-[11.5px] text-slate-400">Today</span>
      </div>
      <div className="space-y-3 p-4 sm:p-5">
        <div>
          <p className="text-[15px] font-semibold text-slate-900">Good morning</p>
          <p className="mt-0.5 flex items-center gap-1.5 text-[11.5px] text-slate-500">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" /> Live · updated just now
          </p>
        </div>
        <p className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-[12px] text-amber-900">
          Needs you first: 1 overdue commitment, 1 meeting clash, 2 emails waiting for your reply.
        </p>
        <div className="rounded-lg border border-line">
          <p className="border-b border-line px-3 py-2 text-[12px] font-semibold text-slate-800">Brief</p>
          <ul className="space-y-1.5 px-3 py-2.5 text-[12px] text-slate-700">
            <li className="flex gap-2"><span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-slate-400" />Finance needs the budget confirmed before Friday.</li>
            <li className="flex gap-2"><span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-slate-400" />The proposal is a day overdue; two hours this afternoon would close it.</li>
          </ul>
        </div>
        <div className="rounded-lg border border-line">
          <p className="border-b border-line px-3 py-2 text-[12px] font-semibold text-slate-800">Schedule</p>
          <ul className="divide-y divide-line">
            {rows.map(([t, s, d]) => (
              <li key={t} className="flex items-center gap-3 px-3 py-2">
                <span className="w-10 text-[11.5px] tabular-nums text-slate-500">{t}</span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[12px] text-slate-800">{s}</span>
                  <span className="block truncate text-[11px] text-slate-500">{d}</span>
                </span>
                <span className="rounded border border-line-strong px-2 py-0.5 text-[11px] text-slate-600">Join</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}

function SectionHeading({ id, eyebrow, title, intro }: { id?: string; eyebrow: string; title: string; intro?: string }) {
  return (
    <div className="max-w-2xl">
      <p id={id} className="scroll-mt-24 text-[12.5px] font-semibold tracking-wide text-brand-700 uppercase">
        {eyebrow}
      </p>
      <h2 className="mt-2 text-2xl font-semibold tracking-tight text-slate-900 sm:text-[28px]">{title}</h2>
      {intro && <p className="mt-3 text-[15px] leading-relaxed text-slate-600">{intro}</p>}
    </div>
  );
}

export default function LandingPage() {
  return (
    <div className="flex min-h-screen flex-col bg-white">
      <PublicHeader />
      <main className="flex-1">
        {/* Hero */}
        <section className="border-b border-line bg-gradient-to-b from-brand-50/60 to-white">
          <div className="mx-auto grid max-w-6xl items-center gap-12 px-4 pt-14 pb-16 md:px-8 md:pt-20 md:pb-24 lg:grid-cols-[1.05fr_1fr]">
            <div>
              <p className="text-[13px] font-semibold tracking-wide text-brand-700 uppercase">Mindteck · Chief of Staff</p>
              <h1 className="mt-3 text-[34px] leading-[1.15] font-semibold tracking-tight text-slate-900 sm:text-[44px]">
                Your working day, organised before it begins.
              </h1>
              <p className="mt-5 max-w-xl text-[16px] leading-relaxed text-slate-600 sm:text-[17px]">
                Chief of Staff is Mindteck&rsquo;s AI assistant for leaders and their teams. It works across your Outlook mail, calendar
                and Microsoft Teams to brief you each morning, prepare your meetings, keep track of every commitment and act on your
                behalf, with your approval.
              </p>
              <div className="mt-8 flex flex-col gap-3 sm:flex-row">
                <Link
                  href="/login"
                  className="inline-flex items-center justify-center rounded-md bg-brand-700 px-6 py-3 text-[15px] font-medium text-white transition hover:bg-brand-800"
                >
                  Sign in
                </Link>
                <a
                  href="#capabilities"
                  className="inline-flex items-center justify-center rounded-md border border-line-strong bg-white px-6 py-3 text-[15px] font-medium text-slate-800 transition hover:bg-slate-50"
                >
                  See what it does
                </a>
              </div>
              <p className="mt-4 text-[13px] text-slate-500">For Mindteck employees. Sign in with your Microsoft work account.</p>
            </div>
            <ProductPreview />
          </div>
        </section>

        {/* Works with */}
        <section className="border-b border-line">
          <div className="mx-auto flex max-w-6xl flex-col items-center justify-between gap-4 px-4 py-6 text-[13.5px] text-slate-500 sm:flex-row md:px-8">
            <span>Works with the tools you already use</span>
            <span className="flex flex-wrap justify-center gap-x-6 gap-y-1 font-medium text-slate-700">
              <span>Outlook mail</span>
              <span>Outlook calendar</span>
              <span>Microsoft Teams</span>
              <span>Teams meetings</span>
            </span>
          </div>
        </section>

        {/* Capabilities */}
        <section className="mx-auto max-w-6xl px-4 py-20 md:px-8">
          <SectionHeading
            id="capabilities"
            eyebrow="What it does"
            title="One assistant for your mail, meetings and commitments"
            intro="Chief of Staff connects the pieces of your day that usually live in different places, so you can see what matters and act on it quickly."
          />
          <div className="mt-10 grid gap-px overflow-hidden rounded-xl border border-line bg-line sm:grid-cols-2 lg:grid-cols-3">
            {CAPABILITIES.map((c) => (
              <div key={c.title} className="bg-white p-6">
                <h3 className="text-[15.5px] font-semibold text-slate-900">{c.title}</h3>
                <p className="mt-2 text-[14px] leading-relaxed text-slate-600">{c.body}</p>
              </div>
            ))}
          </div>
        </section>

        {/* Outcomes */}
        <section className="border-y border-line bg-slate-50">
          <div className="mx-auto grid max-w-6xl gap-12 px-4 py-20 md:px-8 lg:grid-cols-[1fr_1.2fr]">
            <SectionHeading
              id="benefits"
              eyebrow="How it helps"
              title="Less time managing work, more time doing it"
              intro="Leaders spend hours each week reading email, preparing for meetings and chasing follow-ups. Chief of Staff takes on that groundwork."
            />
            <ul className="grid gap-5 sm:grid-cols-2">
              {OUTCOMES.map((o) => (
                <li key={o.title} className="rounded-lg border border-line bg-white p-5">
                  <div className="flex gap-2.5">
                    <Check />
                    <div>
                      <h3 className="text-[15px] font-semibold text-slate-900">{o.title}</h3>
                      <p className="mt-1.5 text-[14px] leading-relaxed text-slate-600">{o.body}</p>
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </section>

        {/* How it works */}
        <section className="mx-auto max-w-6xl px-4 py-20 md:px-8">
          <SectionHeading id="how-it-works" eyebrow="How it works" title="Up and running in minutes" />
          <ol className="mt-10 grid gap-6 md:grid-cols-3">
            {STEPS.map((s, i) => (
              <li key={s.title} className="relative rounded-lg border border-line p-6">
                <span className="flex h-8 w-8 items-center justify-center rounded-full bg-brand-50 text-[14px] font-semibold text-brand-700">{i + 1}</span>
                <h3 className="mt-4 text-[15.5px] font-semibold text-slate-900">{s.title}</h3>
                <p className="mt-2 text-[14px] leading-relaxed text-slate-600">{s.body}</p>
              </li>
            ))}
          </ol>
        </section>

        {/* Security */}
        <section className="bg-brand-900 text-white">
          <div className="mx-auto max-w-6xl px-4 py-20 md:px-8">
            <div className="max-w-2xl">
              <p id="security" className="scroll-mt-24 text-[12.5px] font-semibold tracking-wide text-brand-200 uppercase">
                Security and privacy
              </p>
              <h2 className="mt-2 text-2xl font-semibold tracking-tight sm:text-[28px]">Built for company data from the start</h2>
              <p className="mt-3 text-[15px] leading-relaxed text-brand-100">
                Chief of Staff handles some of the most sensitive information in the company. It is designed so that you stay in control of it.
              </p>
            </div>
            <dl className="mt-10 grid gap-x-10 gap-y-8 sm:grid-cols-2 lg:grid-cols-3">
              {TRUST.map((t) => (
                <div key={t.title} className="border-t border-white/15 pt-4">
                  <dt className="text-[15px] font-semibold">{t.title}</dt>
                  <dd className="mt-1.5 text-[14px] leading-relaxed text-brand-100">{t.body}</dd>
                </div>
              ))}
            </dl>
          </div>
        </section>

        {/* FAQ */}
        <section className="mx-auto max-w-6xl px-4 py-20 md:px-8">
          <SectionHeading id="faq" eyebrow="Questions" title="Frequently asked questions" />
          <div className="mt-10 grid gap-x-12 gap-y-8 md:grid-cols-2">
            {FAQ.map((f) => (
              <div key={f.q}>
                <h3 className="text-[15px] font-semibold text-slate-900">{f.q}</h3>
                <p className="mt-2 text-[14px] leading-relaxed text-slate-600">{f.a}</p>
              </div>
            ))}
          </div>
        </section>

        {/* Closing call to action */}
        <section className="border-t border-line bg-slate-50">
          <div className="mx-auto flex max-w-6xl flex-col items-start justify-between gap-6 px-4 py-14 md:flex-row md:items-center md:px-8">
            <div>
              <h2 className="text-xl font-semibold tracking-tight text-slate-900 sm:text-2xl">Ready to see your day?</h2>
              <p className="mt-1.5 text-[15px] text-slate-600">Sign in with your Mindteck Microsoft account to get started.</p>
            </div>
            <Link
              href="/login"
              className="inline-flex items-center justify-center rounded-md bg-brand-700 px-6 py-3 text-[15px] font-medium text-white transition hover:bg-brand-800"
            >
              Sign in
            </Link>
          </div>
        </section>
      </main>
      <PublicFooter />
    </div>
  );
}
