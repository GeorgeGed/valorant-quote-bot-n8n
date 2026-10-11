import { and, desc, eq, gt, inArray, sql } from "drizzle-orm";
import { randomUUID } from "node:crypto";
import { db, nowIso, schema } from "./index";
import type { DeskStats, QuoteWithStreamer, RunRow } from "@/lib/types";
import { nextRunAt } from "@/lib/format";

const { streamers, quotes, quoteRevisions, vods, runs, editorialSettings, transcriptSegments } =
  schema;

/* ----------------------------------------------------------------- streamers */

export function getStreamer(login: string) {
  return db
    .select()
    .from(streamers)
    .where(eq(streamers.twitchLogin, login.toLowerCase()))
    .get();
}

export function listStreamers() {
  return db
    .select()
    .from(streamers)
    .orderBy(
      sql`CASE ${streamers.priority} WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END`,
      streamers.twitchLogin,
    )
    .all();
}

export function listActiveStreamers() {
  return db
    .select()
    .from(streamers)
    .where(eq(streamers.active, true))
    .orderBy(
      sql`CASE ${streamers.priority} WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END`,
      streamers.twitchLogin,
    )
    .all();
}

/**
 * Insert or reactivate a streamer.
 * Never overwrites a known X handle with null (guide 11.1).
 */
export function upsertStreamer(input: {
  twitchLogin: string;
  xHandle?: string | null;
  priority?: string;
  reactivate?: boolean;
}) {
  const login = input.twitchLogin.toLowerCase();
  const existing = getStreamer(login);
  const ts = nowIso();

  if (!existing) {
    db.insert(streamers)
      .values({
        twitchLogin: login,
        xHandle: input.xHandle ?? null,
        priority: input.priority ?? "medium",
        active: true,
        state: "watching",
        createdAt: ts,
      })
      .run();
    return getStreamer(login)!;
  }

  const patch: Record<string, unknown> = {};
  if (input.xHandle) patch.xHandle = input.xHandle; // only when non-null
  if (input.priority) patch.priority = input.priority;
  if (input.reactivate) {
    patch.active = true;
    if (existing.state === "paused") patch.state = "watching";
  }
  if (Object.keys(patch).length) {
    db.update(streamers).set(patch).where(eq(streamers.id, existing.id)).run();
  }
  return getStreamer(login)!;
}

export function updateStreamer(
  id: number,
  patch: { active?: boolean; priority?: string; xHandle?: string | null },
) {
  const set: Record<string, unknown> = {};
  if (patch.active !== undefined) {
    set.active = patch.active;
    set.state = patch.active ? "watching" : "paused";
  }
  if (patch.priority !== undefined) set.priority = patch.priority;
  if (patch.xHandle !== undefined && patch.xHandle !== null) {
    set.xHandle = patch.xHandle;
  }
  if (!Object.keys(set).length) return db.select().from(streamers).where(eq(streamers.id, id)).get();
  db.update(streamers).set(set).where(eq(streamers.id, id)).run();
  return db.select().from(streamers).where(eq(streamers.id, id)).get();
}

export function setStreamerState(
  id: number,
  state: string,
  extra: { lastVodId?: string; lastProcessedAt?: string } = {},
) {
  db.update(streamers).set({ state, ...extra }).where(eq(streamers.id, id)).run();
}

/* -------------------------------------------------------------------- quotes */

export function listQuotes(status?: string): QuoteWithStreamer[] {
  const base = db
    .select({
      id: quotes.id,
      streamerId: quotes.streamerId,
      vodId: quotes.vodId,
      vodUrl: quotes.vodUrl,
      streamTitle: quotes.streamTitle,
      startSeconds: quotes.startSeconds,
      endSeconds: quotes.endSeconds,
      verbatimQuote: quotes.verbatimQuote,
      tweetDraft: quotes.tweetDraft,
      context: quotes.context,
      marketTitle: quotes.marketTitle,
      marketProbability: quotes.marketProbability,
      marketAsOf: quotes.marketAsOf,
      speakerConfidence: quotes.speakerConfidence,
      speakerBasis: quotes.speakerBasis,
      transcriptConfidence: quotes.transcriptConfidence,
      timestampMatched: quotes.timestampMatched,
      status: quotes.status,
      runId: quotes.runId,
      reviewedBy: quotes.reviewedBy,
      reviewedAt: quotes.reviewedAt,
      editedBy: quotes.editedBy,
      createdAt: quotes.createdAt,
      updatedAt: quotes.updatedAt,
      twitchLogin: streamers.twitchLogin,
      xHandle: streamers.xHandle,
      priority: streamers.priority,
    })
    .from(quotes)
    .innerJoin(streamers, eq(quotes.streamerId, streamers.id));

  const rows = status
    ? base.where(eq(quotes.status, status)).orderBy(desc(quotes.createdAt)).all()
    : base.orderBy(desc(quotes.createdAt)).all();
  return rows as QuoteWithStreamer[];
}

export function getQuote(id: string) {
  return db.select().from(quotes).where(eq(quotes.id, id)).get();
}

export function setQuoteStatus(id: string, status: string, reviewer: string) {
  const ts = nowIso();
  const result = db
    .update(quotes)
    .set({ status, reviewedBy: reviewer, reviewedAt: ts, updatedAt: ts })
    .where(eq(quotes.id, id))
    .run();
  return result.changes > 0;
}

export function updateQuoteDraft(id: string, draft: string, editor: string) {
  const existing = getQuote(id);
  if (!existing) return false;
  const ts = nowIso();
  db.transaction((tx) => {
    tx.insert(quoteRevisions)
      .values({
        quoteId: id,
        previousDraft: existing.tweetDraft,
        newDraft: draft,
        editedBy: editor,
        createdAt: ts,
      })
      .run();
    tx.update(quotes)
      .set({ tweetDraft: draft, editedBy: editor, updatedAt: ts })
      .where(eq(quotes.id, id))
      .run();
  });
  return true;
}

export function listRevisions(quoteId: string) {
  return db
    .select()
    .from(quoteRevisions)
    .where(eq(quoteRevisions.quoteId, quoteId))
    .orderBy(desc(quoteRevisions.createdAt))
    .all();
}

export interface IncomingQuote {
  vodUrl: string;
  streamTitle: string;
  startSeconds: number;
  endSeconds: number;
  verbatimQuote: string;
  tweetDraft: string;
  context: string;
  marketTitle?: string | null;
  marketProbability?: number | null;
  marketAsOf?: string | null;
  speakerConfidence: number;
  speakerBasis?: string | null;
  transcriptConfidence: number;
  timestampMatched?: boolean;
}

/**
 * Idempotent batch insert. The unique index on (vod_id, start, end) means a
 * replayed ingest is a no-op rather than a duplicate.
 * Returns how many rows were newly created.
 */
export function insertQuotes(
  streamerId: number,
  vodId: string,
  incoming: IncomingQuote[],
  runId?: string | null,
): number {
  if (!incoming.length) return 0;
  const ts = nowIso();
  let inserted = 0;
  db.transaction((tx) => {
    for (const q of incoming) {
      const res = tx
        .insert(quotes)
        .values({
          id: randomUUID(),
          streamerId,
          vodId,
          vodUrl: q.vodUrl,
          streamTitle: q.streamTitle,
          startSeconds: q.startSeconds,
          endSeconds: q.endSeconds,
          verbatimQuote: q.verbatimQuote,
          tweetDraft: q.tweetDraft,
          context: q.context,
          marketTitle: q.marketTitle ?? null,
          marketProbability: q.marketProbability ?? null,
          marketAsOf: q.marketAsOf ?? null,
          speakerConfidence: q.speakerConfidence,
          speakerBasis: q.speakerBasis ?? null,
          transcriptConfidence: q.transcriptConfidence,
          timestampMatched: q.timestampMatched ?? true,
          status: "pending",
          runId: runId ?? null,
          createdAt: ts,
          updatedAt: ts,
        })
        .onConflictDoNothing()
        .run();
      inserted += res.changes;
    }
  });
  return inserted;
}

/* ---------------------------------------------------------------------- vods */

export function upsertVod(input: {
  id: string;
  streamerId: number;
  url: string;
  title: string;
  createdAt: string;
  durationSeconds?: number | null;
}) {
  const ts = nowIso();
  db.insert(vods)
    .values({
      id: input.id,
      streamerId: input.streamerId,
      url: input.url,
      title: input.title,
      createdAt: input.createdAt,
      durationSeconds: input.durationSeconds ?? null,
      status: "discovered",
      discoveredAt: ts,
    })
    .onConflictDoUpdate({
      target: vods.id,
      // Keep processing state; only refresh Twitch metadata.
      set: {
        title: input.title,
        durationSeconds: input.durationSeconds ?? null,
        url: input.url,
      },
    })
    .run();
  return db.select().from(vods).where(eq(vods.id, input.id)).get();
}

export function getVod(id: string) {
  return db.select().from(vods).where(eq(vods.id, id)).get();
}

export function listVods(statuses?: string[]) {
  const q = db.select().from(vods);
  const rows = statuses?.length
    ? q.where(inArray(vods.status, statuses)).orderBy(desc(vods.discoveredAt)).all()
    : q.orderBy(desc(vods.discoveredAt)).all();
  return rows;
}

/**
 * Atomically claim a VOD for processing.
 * Succeeds only if the row is not complete and not under a live lease, so two
 * schedulers can never process the same VOD. Returns false when already owned.
 */
export function claimVod(id: string, owner: string, leaseSeconds: number): boolean {
  const ts = nowIso();
  const leaseExpires = new Date(Date.now() + leaseSeconds * 1000).toISOString();
  const result = db
    .update(vods)
    .set({
      status: "downloading",
      leaseOwner: owner,
      leaseExpiresAt: leaseExpires,
      processingStartedAt: ts,
      attemptCount: sql`${vods.attemptCount} + 1`,
    })
    .where(
      and(
        eq(vods.id, id),
        sql`${vods.status} NOT IN ('complete','skipped')`,
        sql`(${vods.leaseExpiresAt} IS NULL OR ${vods.leaseExpiresAt} < ${ts})`,
        // Give up on a VOD that has failed repeatedly rather than retrying forever.
        sql`${vods.attemptCount} < 5`,
      ),
    )
    .run();
  return result.changes > 0;
}

export function updateVodStatus(
  id: string,
  status: string,
  extra: {
    lastError?: string | null;
    hoursProcessed?: number | null;
    extendLeaseSeconds?: number;
  } = {},
) {
  const set: Record<string, unknown> = { status };
  if (extra.lastError !== undefined) set.lastError = extra.lastError;
  if (extra.hoursProcessed !== undefined && extra.hoursProcessed !== null) {
    set.hoursProcessed = extra.hoursProcessed;
  }
  if (status === "complete") {
    set.processedAt = nowIso();
    set.leaseExpiresAt = null;
    set.leaseOwner = null;
    set.lastError = null;
  }
  if (status === "failed" || status === "skipped") {
    set.leaseExpiresAt = null;
    set.leaseOwner = null;
  }
  if (extra.extendLeaseSeconds) {
    set.leaseExpiresAt = new Date(
      Date.now() + extra.extendLeaseSeconds * 1000,
    ).toISOString();
  }
  const res = db.update(vods).set(set).where(eq(vods.id, id)).run();
  return res.changes > 0;
}

/**
 * Mark a VOD complete, creating the row when the worker never registered it
 * (the direct `pipeline.py` path does exactly that). Without this, completion
 * state would silently vanish and the VOD could be reprocessed forever.
 */
export function markVodComplete(input: {
  id: string;
  streamerId: number;
  url: string;
  title: string;
  hoursProcessed?: number | null;
}) {
  const ts = nowIso();
  const existing = getVod(input.id);
  if (!existing) {
    db.insert(vods)
      .values({
        id: input.id,
        streamerId: input.streamerId,
        url: input.url,
        title: input.title,
        createdAt: ts,
        durationSeconds: input.hoursProcessed
          ? input.hoursProcessed * 3600
          : null,
        status: "complete",
        processedAt: ts,
        hoursProcessed: input.hoursProcessed ?? null,
        discoveredAt: ts,
      })
      .onConflictDoNothing()
      .run();
    return;
  }
  updateVodStatus(input.id, "complete", {
    hoursProcessed: input.hoursProcessed ?? null,
  });
}

/** VOD ids already finished — the worker skips these during discovery. */
export function completedVodIds(): string[] {
  return db
    .select({ id: vods.id })
    .from(vods)
    .where(inArray(vods.status, ["complete", "skipped"]))
    .all()
    .map((r) => r.id);
}

/* ---------------------------------------------------------------------- runs */

export function startRun(trigger: string, owner: string, leaseSeconds: number) {
  const ts = nowIso();
  // Refuse to start when another run holds a live lease (guide 14.2).
  const live = db
    .select()
    .from(runs)
    .where(and(eq(runs.status, "running"), gt(runs.leaseExpiresAt, ts)))
    .get();
  if (live) return { ok: false as const, run: live };

  const id = randomUUID();
  db.insert(runs)
    .values({
      id,
      trigger,
      startedAt: ts,
      status: "running",
      leaseOwner: owner,
      leaseExpiresAt: new Date(Date.now() + leaseSeconds * 1000).toISOString(),
      deliveryStatus: "none",
    })
    .run();
  return { ok: true as const, run: db.select().from(runs).where(eq(runs.id, id)).get()! };
}

export function finishRun(id: string, patch: Record<string, unknown>) {
  const set: Record<string, unknown> = { ...patch };
  if (patch.status && patch.status !== "running") {
    set.finishedAt = nowIso();
    set.leaseExpiresAt = null;
    set.leaseOwner = null;
  }
  const res = db.update(runs).set(set).where(eq(runs.id, id)).run();
  return res.changes > 0;
}

export function bumpRunStats(
  id: string,
  delta: { vodsProcessed?: number; hoursProcessed?: number; candidatesCreated?: number },
) {
  const set: Record<string, unknown> = {};
  if (delta.vodsProcessed) set.vodsProcessed = sql`${runs.vodsProcessed} + ${delta.vodsProcessed}`;
  if (delta.hoursProcessed) set.hoursProcessed = sql`${runs.hoursProcessed} + ${delta.hoursProcessed}`;
  if (delta.candidatesCreated)
    set.candidatesCreated = sql`${runs.candidatesCreated} + ${delta.candidatesCreated}`;
  if (!Object.keys(set).length) return;
  db.update(runs).set(set).where(eq(runs.id, id)).run();
}

export function listRuns(limit = 20): RunRow[] {
  return db.select().from(runs).orderBy(desc(runs.startedAt)).limit(limit).all() as RunRow[];
}

export function latestRun(): RunRow | null {
  return (db.select().from(runs).orderBy(desc(runs.startedAt)).limit(1).get() ?? null) as RunRow | null;
}

/* ----------------------------------------------------------------- transcripts */

export function saveTranscriptSegments(
  vodId: string,
  segments: {
    segmentIndex: number;
    startSeconds: number;
    endSeconds: number;
    text: string;
    words: { text: string; start: number; end: number }[];
  }[],
) {
  if (!segments.length) return 0;
  const ts = nowIso();
  let saved = 0;
  db.transaction((tx) => {
    for (const seg of segments) {
      const res = tx
        .insert(transcriptSegments)
        .values({
          vodId,
          segmentIndex: seg.segmentIndex,
          startSeconds: seg.startSeconds,
          endSeconds: seg.endSeconds,
          text: seg.text,
          wordsJson: JSON.stringify(seg.words),
          createdAt: ts,
        })
        .onConflictDoNothing()
        .run();
      saved += res.changes;
    }
  });
  return saved;
}

export function getTranscript(vodId: string) {
  return db
    .select()
    .from(transcriptSegments)
    .where(eq(transcriptSegments.vodId, vodId))
    .orderBy(transcriptSegments.segmentIndex)
    .all();
}

/** Delete transcripts older than the retention window. */
export function pruneTranscripts(retentionDays: number): number {
  const cutoff = new Date(Date.now() - retentionDays * 86400000).toISOString();
  const res = db
    .delete(transcriptSegments)
    .where(sql`${transcriptSegments.createdAt} < ${cutoff}`)
    .run();
  return res.changes;
}

/* ------------------------------------------------------------------ settings */

export function getSettings() {
  const existing = db.select().from(editorialSettings).where(eq(editorialSettings.id, 1)).get();
  if (existing) return existing;
  const ts = nowIso();
  db.insert(editorialSettings)
    .values({
      id: 1,
      tweetTemplate: "",
      examples: "[]",
      candidatesPerVod: 12,
      scheduleTime: "23:00",
      scheduleTimezone: "Europe/London",
      deliveryDestination: "dashboard",
      scheduleEnabled: false,
      version: 1,
      updatedAt: ts,
    })
    .run();
  return db.select().from(editorialSettings).where(eq(editorialSettings.id, 1)).get()!;
}

export function updateSettings(patch: Record<string, unknown>) {
  const current = getSettings();
  const set: Record<string, unknown> = { updatedAt: nowIso(), version: current.version + 1 };
  const jsonFields = new Set([
    "examples",
    "requiredTerms",
    "bannedTerms",
    "avoidTopics",
    "priorityTopics",
  ]);
  for (const [key, value] of Object.entries(patch)) {
    if (value === undefined) continue;
    set[key] = jsonFields.has(key) ? JSON.stringify(value) : value;
  }
  db.update(editorialSettings).set(set).where(eq(editorialSettings.id, 1)).run();
  return getSettings();
}

/* --------------------------------------------------------------------- stats */

/** Every number here is measured from the database. Nothing is hard-coded. */
export function getStats(): DeskStats {
  const counts = db
    .select({ status: quotes.status, n: sql<number>`count(*)` })
    .from(quotes)
    .groupBy(quotes.status)
    .all();
  const byStatus = Object.fromEntries(counts.map((c) => [c.status, Number(c.n)]));

  const vodAgg = db
    .select({
      scanned: sql<number>`count(*)`,
      hours: sql<number>`coalesce(sum(${vods.hoursProcessed}), 0)`,
    })
    .from(vods)
    .where(eq(vods.status, "complete"))
    .get();

  const conf = db
    .select({
      total: sql<number>`count(*)`,
      high: sql<number>`sum(case when ${quotes.speakerConfidence} >= 0.9 and ${quotes.transcriptConfidence} >= 0.9 then 1 else 0 end)`,
    })
    .from(quotes)
    .get();

  const settings = getSettings();
  const last = latestRun();
  const next =
    settings.scheduleEnabled
      ? nextRunAt(settings.scheduleTime, settings.scheduleTimezone)
      : null;

  const total = Number(conf?.total ?? 0);
  return {
    pending: byStatus.pending ?? 0,
    approved: byStatus.approved ?? 0,
    rejected: byStatus.rejected ?? 0,
    total: (byStatus.pending ?? 0) + (byStatus.approved ?? 0) + (byStatus.rejected ?? 0),
    vodsScanned: Number(vodAgg?.scanned ?? 0),
    hoursProcessed: Math.round(Number(vodAgg?.hours ?? 0) * 10) / 10,
    candidates: total,
    highConfidencePct: total > 0 ? Math.round((Number(conf?.high ?? 0) / total) * 100) : null,
    lastRun: last,
    scheduleEnabled: settings.scheduleEnabled,
    scheduleTime: settings.scheduleTime,
    scheduleTimezone: settings.scheduleTimezone,
    nextRunIso: next ? next.toISOString() : null,
    deliveryDestination: settings.deliveryDestination,
  };
}
