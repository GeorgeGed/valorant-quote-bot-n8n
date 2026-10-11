"use client";

import { useMemo, useState } from "react";
import type { DeskStats, QuoteWithStreamer, StreamerRow } from "@/lib/types";
import { buildVodDeepLink, formatClock, tweetLength, MAX_DRAFT_CHARS } from "@/lib/format";

type Tab = "pending" | "approved" | "rejected" | "all";

const TABS: { key: Tab; label: string }[] = [
  { key: "pending", label: "Review" },
  { key: "approved", label: "Approved" },
  { key: "rejected", label: "Rejected" },
  { key: "all", label: "All" },
];

export default function QuoteDesk({
  initialQuotes,
  initialStreamers,
  stats,
  workerConfigured,
}: {
  initialQuotes: QuoteWithStreamer[];
  initialStreamers: StreamerRow[];
  stats: DeskStats;
  workerConfigured: boolean;
}) {
  const [quotes, setQuotes] = useState(initialQuotes);
  const [streamers, setStreamers] = useState(initialStreamers);
  const [tab, setTab] = useState<Tab>("pending");
  const [index, setIndex] = useState(0);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  const filtered = useMemo(
    () => (tab === "all" ? quotes : quotes.filter((q) => q.status === tab)),
    [quotes, tab],
  );
  const current = filtered[Math.min(index, Math.max(0, filtered.length - 1))];

  const counts = useMemo(
    () => ({
      pending: quotes.filter((q) => q.status === "pending").length,
      approved: quotes.filter((q) => q.status === "approved").length,
      rejected: quotes.filter((q) => q.status === "rejected").length,
      all: quotes.length,
    }),
    [quotes],
  );

  function flash(message: string) {
    setToast(message);
    setTimeout(() => setToast(null), 2200);
  }

  async function setStatus(id: string, status: string) {
    setBusy(true);
    const res = await fetch(`/api/quotes/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status }),
    });
    setBusy(false);
    if (!res.ok) return flash("Update failed.");
    setQuotes((prev) => prev.map((q) => (q.id === id ? { ...q, status } : q)));
    flash(status === "approved" ? "Approved." : status === "rejected" ? "Rejected." : "Returned to review.");
  }

  async function saveDraft(id: string, tweetDraft: string) {
    setBusy(true);
    const res = await fetch(`/api/quotes/${id}/draft`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tweetDraft }),
    });
    setBusy(false);
    if (!res.ok) return flash("Draft rejected (1–280 characters).");
    setQuotes((prev) => prev.map((q) => (q.id === id ? { ...q, tweetDraft } : q)));
    flash("Draft saved.");
  }

  return (
    <main className="min-h-screen bg-zinc-950 text-zinc-100">
      <Header stats={stats} workerConfigured={workerConfigured} />

      <div className="mx-auto max-w-6xl px-4 pb-16">
        <nav className="flex flex-wrap gap-1 border-b border-zinc-800 pb-px">
          {TABS.map((t) => (
            <button
              key={t.key}
              onClick={() => {
                setTab(t.key);
                setIndex(0);
              }}
              className={`rounded-t-md px-3 py-2 text-sm transition ${
                tab === t.key
                  ? "bg-zinc-900 text-zinc-100 border border-b-transparent border-zinc-800"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              {t.label}
              <span className="ml-2 rounded bg-zinc-800 px-1.5 py-0.5 text-xs text-zinc-300">
                {counts[t.key]}
              </span>
            </button>
          ))}
        </nav>

        {filtered.length === 0 ? (
          <EmptyState tab={tab} />
        ) : (
          <>
            <div className="flex items-center justify-between py-3 text-sm text-zinc-400">
              <span>
                {Math.min(index + 1, filtered.length)} of {filtered.length}
              </span>
              <div className="flex gap-2">
                <button
                  onClick={() => setIndex((i) => Math.max(0, i - 1))}
                  disabled={index === 0}
                  className="rounded-md border border-zinc-700 px-3 py-1 hover:bg-zinc-900 disabled:opacity-30"
                >
                  ← Previous
                </button>
                <button
                  onClick={() => setIndex((i) => Math.min(filtered.length - 1, i + 1))}
                  disabled={index >= filtered.length - 1}
                  className="rounded-md border border-zinc-700 px-3 py-1 hover:bg-zinc-900 disabled:opacity-30"
                >
                  Next →
                </button>
              </div>
            </div>

            {current && (
              <QuoteCard
                key={current.id}
                quote={current}
                busy={busy}
                onStatus={setStatus}
                onSaveDraft={saveDraft}
                onCopy={() => flash("Copied to clipboard.")}
              />
            )}
          </>
        )}

        <StreamerMonitor
          streamers={streamers}
          onChange={setStreamers}
          onFlash={flash}
        />
      </div>

      {toast && (
        <div className="fixed bottom-6 left-1/2 -translate-x-1/2 rounded-lg bg-zinc-800 px-4 py-2 text-sm shadow-lg">
          {toast}
        </div>
      )}
    </main>
  );
}

function Header({
  stats,
  workerConfigured,
}: {
  stats: DeskStats;
  workerConfigured: boolean;
}) {
  const next = stats.nextRunIso ? new Date(stats.nextRunIso) : null;
  const lastRun = stats.lastRun;

  return (
    <header className="border-b border-zinc-800 bg-zinc-900/40">
      <div className="mx-auto max-w-6xl px-4 py-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h1 className="text-xl font-semibold tracking-tight">
              Valorant Quote Desk
            </h1>
            <p className="text-sm text-zinc-400">
              Private editorial review · nothing posts to X without approval
            </p>
          </div>
          <div className="text-right text-sm">
            {/* Real state only — never hard-coded "nightly run active". */}
            <div className={stats.scheduleEnabled ? "text-emerald-400" : "text-amber-400"}>
              {stats.scheduleEnabled
                ? `Schedule on · ${stats.scheduleTime} ${stats.scheduleTimezone}`
                : "Schedule not enabled"}
            </div>
            <div className="text-zinc-500">
              {stats.scheduleEnabled && next
                ? `Next run ${next.toLocaleString("en-GB", {
                    timeZone: stats.scheduleTimezone,
                    dateStyle: "medium",
                    timeStyle: "short",
                  })}`
                : "No scheduled run configured"}
            </div>
            {!workerConfigured && (
              <div className="text-amber-400">Worker secret not configured</div>
            )}
          </div>
        </div>

        <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <Stat label="Awaiting review" value={stats.pending} />
          <Stat label="VODs processed" value={stats.vodsScanned} />
          <Stat label="Hours processed" value={stats.hoursProcessed.toFixed(1)} />
          <Stat label="Candidates" value={stats.candidates} />
          <Stat
            label="Both conf. ≥ 0.90"
            value={stats.highConfidencePct === null ? "—" : `${stats.highConfidencePct}%`}
          />
          <Stat
            label="Last run"
            value={lastRun ? lastRun.status : "none"}
            tone={
              lastRun?.status === "failed"
                ? "bad"
                : lastRun?.status === "partial"
                  ? "warn"
                  : undefined
            }
          />
        </dl>

        {lastRun?.failureSummary && (
          <p className="mt-3 rounded-md border border-amber-800/50 bg-amber-950/20 px-3 py-2 text-xs text-amber-300">
            Last run issues: {lastRun.failureSummary}
          </p>
        )}
      </div>
    </header>
  );
}

function Stat({
  label,
  value,
  tone,
}: {
  label: string;
  value: string | number;
  tone?: "bad" | "warn";
}) {
  return (
    <div className="rounded-lg border border-zinc-800 bg-zinc-900/40 px-3 py-2">
      <dt className="text-[11px] uppercase tracking-wide text-zinc-500">{label}</dt>
      <dd
        className={`text-lg font-semibold ${
          tone === "bad" ? "text-red-400" : tone === "warn" ? "text-amber-400" : "text-zinc-100"
        }`}
      >
        {value}
      </dd>
    </div>
  );
}

function QuoteCard({
  quote,
  busy,
  onStatus,
  onSaveDraft,
  onCopy,
}: {
  quote: QuoteWithStreamer;
  busy: boolean;
  onStatus: (id: string, status: string) => void;
  onSaveDraft: (id: string, draft: string) => void;
  onCopy: () => void;
}) {
  const [draft, setDraft] = useState(quote.tweetDraft);
  const length = tweetLength(draft);
  const overLimit = length > MAX_DRAFT_CHARS;
  const dirty = draft.trim() !== quote.tweetDraft.trim();
  const deepLink = buildVodDeepLink(quote.vodUrl, quote.startSeconds);

  return (
    <article className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-800 pb-3">
        <div className="flex items-center gap-2">
          <span className="font-medium">{quote.twitchLogin}</span>
          {quote.xHandle && <span className="text-sm text-zinc-500">{quote.xHandle}</span>}
          <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[11px] uppercase text-zinc-400">
            {quote.priority}
          </span>
          <StatusPill status={quote.status} />
        </div>
        <div className="text-sm text-zinc-500">
          {formatClock(quote.startSeconds)} – {formatClock(quote.endSeconds)}
        </div>
      </div>

      <p className="mt-2 text-sm text-zinc-400">{quote.streamTitle}</p>

      <section className="mt-4">
        <h3 className="text-[11px] uppercase tracking-wide text-zinc-500">
          Verbatim quote (from matched transcript words)
        </h3>
        <blockquote className="mt-1 border-l-2 border-red-600/70 pl-3 text-lg leading-relaxed">
          “{quote.verbatimQuote}”
        </blockquote>
      </section>

      <section className="mt-4">
        <div className="flex items-center justify-between">
          <h3 className="text-[11px] uppercase tracking-wide text-zinc-500">
            Suggested post
          </h3>
          <span className={`text-xs ${overLimit ? "text-red-400" : "text-zinc-500"}`}>
            {length}/{MAX_DRAFT_CHARS}
          </span>
        </div>
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          rows={4}
          className={`mt-1 w-full resize-y rounded-md border bg-zinc-950 px-3 py-2 text-sm outline-none ${
            overLimit ? "border-red-600" : "border-zinc-700 focus:border-zinc-500"
          }`}
        />
        <div className="mt-2 flex flex-wrap gap-2">
          <button
            onClick={() => onSaveDraft(quote.id, draft.trim())}
            disabled={busy || !dirty || overLimit || !draft.trim()}
            className="rounded-md bg-zinc-100 px-3 py-1.5 text-sm font-medium text-zinc-900 hover:bg-white disabled:opacity-30"
          >
            Save draft
          </button>
          <button
            onClick={() => setDraft(quote.tweetDraft)}
            disabled={!dirty}
            className="rounded-md border border-zinc-700 px-3 py-1.5 text-sm hover:bg-zinc-900 disabled:opacity-30"
          >
            Revert
          </button>
          <button
            onClick={async () => {
              await navigator.clipboard.writeText(draft);
              onCopy();
            }}
            className="rounded-md border border-zinc-700 px-3 py-1.5 text-sm hover:bg-zinc-900"
          >
            Copy
          </button>
        </div>
      </section>

      <section className="mt-4 text-sm text-zinc-400">
        <h3 className="text-[11px] uppercase tracking-wide text-zinc-500">Context</h3>
        <p className="mt-1">{quote.context}</p>
      </section>

      {quote.marketTitle && (
        <section className="mt-4 rounded-md border border-zinc-800 bg-zinc-950/60 px-3 py-2 text-sm">
          <span className="text-zinc-300">{quote.marketTitle}</span>
          {quote.marketProbability !== null && (
            <span className="ml-2 text-emerald-400">
              {Math.round(quote.marketProbability * 100)}%
            </span>
          )}
          {quote.marketAsOf && (
            <span className="ml-2 text-xs text-zinc-500">
              observed {new Date(quote.marketAsOf).toLocaleString("en-GB")}
            </span>
          )}
        </section>
      )}

      <section className="mt-4 flex flex-wrap items-center gap-2 text-xs">
        <Confidence
          label="Transcript match"
          value={quote.transcriptConfidence}
          good={quote.transcriptConfidence >= 0.9}
        />
        <Confidence
          label="Speaker"
          value={quote.speakerConfidence}
          good={quote.speakerConfidence >= 0.9}
        />
        {quote.timestampMatched ? (
          <span className="rounded bg-emerald-950/60 px-2 py-1 text-emerald-400">
            ✓ Timestamp matched to transcript
          </span>
        ) : (
          <span className="rounded bg-red-950/60 px-2 py-1 text-red-400">
            Timestamp unverified
          </span>
        )}
        {quote.speakerBasis && (
          <span className="text-zinc-500">Speaker basis: {quote.speakerBasis}</span>
        )}
      </section>

      <footer className="mt-5 flex flex-wrap gap-2 border-t border-zinc-800 pt-4">
        <a
          href={deepLink}
          target="_blank"
          rel="noreferrer noopener"
          className="rounded-md border border-zinc-700 px-3 py-1.5 text-sm hover:bg-zinc-900"
        >
          Open VOD at quote ↗
        </a>
        <div className="flex-1" />
        {quote.status !== "approved" && (
          <button
            onClick={() => onStatus(quote.id, "approved")}
            disabled={busy}
            className="rounded-md bg-emerald-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-emerald-500 disabled:opacity-40"
          >
            Approve
          </button>
        )}
        {quote.status !== "rejected" && (
          <button
            onClick={() => onStatus(quote.id, "rejected")}
            disabled={busy}
            className="rounded-md bg-red-700 px-3 py-1.5 text-sm font-medium text-white hover:bg-red-600 disabled:opacity-40"
          >
            Reject
          </button>
        )}
        {quote.status !== "pending" && (
          <button
            onClick={() => onStatus(quote.id, "pending")}
            disabled={busy}
            className="rounded-md border border-zinc-700 px-3 py-1.5 text-sm hover:bg-zinc-900 disabled:opacity-40"
          >
            Return to review
          </button>
        )}
      </footer>
    </article>
  );
}

function Confidence({
  label,
  value,
  good,
}: {
  label: string;
  value: number;
  good: boolean;
}) {
  return (
    <span
      className={`rounded px-2 py-1 ${
        good ? "bg-emerald-950/60 text-emerald-400" : "bg-amber-950/50 text-amber-300"
      }`}
    >
      {label} {value.toFixed(2)}
    </span>
  );
}

function StatusPill({ status }: { status: string }) {
  const tone =
    status === "approved"
      ? "bg-emerald-950/60 text-emerald-400"
      : status === "rejected"
        ? "bg-red-950/60 text-red-400"
        : "bg-zinc-800 text-zinc-300";
  return <span className={`rounded px-1.5 py-0.5 text-[11px] ${tone}`}>{status}</span>;
}

function EmptyState({ tab }: { tab: Tab }) {
  const message =
    tab === "pending"
      ? "No candidates awaiting review. The queue is clear."
      : tab === "approved"
        ? "Nothing approved yet."
        : tab === "rejected"
          ? "Nothing rejected yet."
          : "No candidates yet. Run the worker to populate the queue.";
  return (
    <div className="my-10 rounded-xl border border-dashed border-zinc-800 py-14 text-center text-sm text-zinc-500">
      {message}
    </div>
  );
}

function StreamerMonitor({
  streamers,
  onChange,
  onFlash,
}: {
  streamers: StreamerRow[];
  onChange: (s: StreamerRow[]) => void;
  onFlash: (m: string) => void;
}) {
  const [login, setLogin] = useState("");
  const [handle, setHandle] = useState("");
  const [priority, setPriority] = useState("medium");
  const [busy, setBusy] = useState(false);

  async function refresh() {
    const res = await fetch("/api/streamers");
    if (res.ok) onChange((await res.json()).streamers);
  }

  async function add(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    const res = await fetch("/api/streamers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ streamer: login, xHandle: handle || null, priority }),
    });
    setBusy(false);
    if (!res.ok) return onFlash("Invalid Twitch login.");
    setLogin("");
    setHandle("");
    await refresh();
    onFlash("Streamer added — the next run will see it.");
  }

  async function toggle(s: StreamerRow) {
    await fetch(`/api/streamers?id=${s.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active: !s.active }),
    });
    await refresh();
  }

  return (
    <section className="mt-10">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-zinc-400">
        Streamer monitor
      </h2>

      <form onSubmit={add} className="mt-3 flex flex-wrap gap-2">
        <input
          value={login}
          onChange={(e) => setLogin(e.target.value)}
          placeholder="twitch login or channel URL"
          className="flex-1 min-w-[200px] rounded-md border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm outline-none focus:border-zinc-500"
        />
        <input
          value={handle}
          onChange={(e) => setHandle(e.target.value)}
          placeholder="@xhandle (optional)"
          className="w-40 rounded-md border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm outline-none focus:border-zinc-500"
        />
        <select
          value={priority}
          onChange={(e) => setPriority(e.target.value)}
          className="rounded-md border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm"
        >
          <option value="high">high</option>
          <option value="medium">medium</option>
          <option value="low">low</option>
        </select>
        <button
          type="submit"
          disabled={busy || !login.trim()}
          className="rounded-md bg-zinc-100 px-4 py-2 text-sm font-medium text-zinc-900 hover:bg-white disabled:opacity-30"
        >
          Add
        </button>
      </form>

      <div className="mt-4 overflow-x-auto rounded-lg border border-zinc-800">
        <table className="w-full text-sm">
          <thead className="bg-zinc-900/60 text-left text-xs uppercase text-zinc-500">
            <tr>
              <th className="px-3 py-2">Login</th>
              <th className="px-3 py-2">X</th>
              <th className="px-3 py-2">Priority</th>
              <th className="px-3 py-2">State</th>
              <th className="px-3 py-2">Last VOD</th>
              <th className="px-3 py-2">Last processed</th>
              <th className="px-3 py-2"></th>
            </tr>
          </thead>
          <tbody>
            {streamers.length === 0 && (
              <tr>
                <td colSpan={7} className="px-3 py-6 text-center text-zinc-500">
                  No streamers monitored yet.
                </td>
              </tr>
            )}
            {streamers.map((s) => (
              <tr key={s.id} className="border-t border-zinc-800">
                <td className="px-3 py-2 font-medium">{s.twitchLogin}</td>
                <td className="px-3 py-2 text-zinc-400">{s.xHandle ?? "—"}</td>
                <td className="px-3 py-2 text-zinc-400">{s.priority}</td>
                <td className="px-3 py-2">
                  <span
                    className={
                      s.state === "failed"
                        ? "text-red-400"
                        : s.state === "ready"
                          ? "text-emerald-400"
                          : s.active
                            ? "text-zinc-300"
                            : "text-zinc-500"
                    }
                  >
                    {s.active ? s.state : "paused"}
                  </span>
                </td>
                <td className="px-3 py-2 text-zinc-500">{s.lastVodId ?? "—"}</td>
                <td className="px-3 py-2 text-zinc-500">
                  {s.lastProcessedAt
                    ? new Date(s.lastProcessedAt).toLocaleString("en-GB")
                    : "—"}
                </td>
                <td className="px-3 py-2 text-right">
                  <button
                    onClick={() => toggle(s)}
                    className="rounded border border-zinc-700 px-2 py-1 text-xs hover:bg-zinc-900"
                  >
                    {s.active ? "Pause" : "Resume"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
