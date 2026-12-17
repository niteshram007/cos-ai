import Link from "next/link";
import { DownloadButton, PublicFooter, PublicHeader } from "@/components/marketing";

const POINTS = [
  ["Meetings", "Your calendar with agendas, transcripts, summaries and decisions in one place."],
  ["Commitments", "What you owe and what you are owed, taken from your mail and meetings."],
  ["Assistant", "Ask about people, projects and documents; it works from your Microsoft 365 data."],
];

export default function LandingPage() {
  return (
    <div className="flex min-h-screen flex-col">
      <PublicHeader />
      <main className="flex-1">
        <section className="mx-auto max-w-4xl px-4 pt-14 pb-12 md:px-8 md:pt-24">
          <h1 className="text-3xl font-semibold tracking-tight text-slate-900 sm:text-4xl">Chief of Staff</h1>
          <p className="mt-3 max-w-2xl text-base text-slate-600 sm:text-lg">
            Mindteck&rsquo;s workplace assistant for meetings, commitments and everyday questions. Use it in the desktop
            app and sign in with your Microsoft work account.
          </p>
          <div className="mt-8 flex flex-col gap-3 sm:flex-row">
            <DownloadButton />
            <Link
              href="/login"
              className="inline-flex items-center justify-center rounded-md border border-line-strong bg-white px-4 py-2 text-sm font-medium text-slate-800 hover:bg-slate-50"
            >
              Administrator sign-in
            </Link>
          </div>
        </section>
        <section className="mx-auto max-w-4xl px-4 pb-20 md:px-8">
          <dl className="grid gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-3">
            {POINTS.map(([title, body]) => (
              <div key={title} className="bg-white p-5">
                <dt className="text-sm font-semibold text-slate-900">{title}</dt>
                <dd className="mt-1.5 text-sm text-slate-600">{body}</dd>
              </div>
            ))}
          </dl>
        </section>
      </main>
      <PublicFooter />
    </div>
  );
}
