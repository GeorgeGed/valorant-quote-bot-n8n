import { isReviewerAuthed, authConfigured, workerSecretConfigured } from "@/lib/auth";
import { getStats, listQuotes, listStreamers } from "@/db/queries";
import QuoteDesk from "./quote-desk";
import LoginForm from "./login-form";

export const dynamic = "force-dynamic";

export default async function Page() {
  if (!authConfigured()) {
    return (
      <main className="min-h-screen bg-zinc-950 text-zinc-100 flex items-center justify-center p-6">
        <div className="max-w-lg space-y-3 rounded-lg border border-amber-700/50 bg-amber-950/20 p-6">
          <h1 className="text-lg font-semibold text-amber-300">
            Dashboard not configured
          </h1>
          <p className="text-sm text-zinc-300">
            Set <code className="text-amber-300">DASHBOARD_PASSWORD</code> (32+
            chars) and{" "}
            <code className="text-amber-300">WORKER_INGEST_SECRET</code> in the
            deployment environment, then reload. The dashboard refuses to serve
            data until it can authenticate a reviewer.
          </p>
        </div>
      </main>
    );
  }

  if (!(await isReviewerAuthed())) return <LoginForm />;

  const [quotes, streamers, stats] = [listQuotes(), listStreamers(), getStats()];

  return (
    <QuoteDesk
      initialQuotes={quotes}
      initialStreamers={streamers}
      stats={stats}
      workerConfigured={workerSecretConfigured()}
    />
  );
}
