import {
  index,
  integer,
  real,
  sqliteTable,
  text,
  uniqueIndex,
} from "drizzle-orm/sqlite-core";

/**
 * Streamers monitored by the nightly worker.
 * `twitch_login` is always stored lowercased so lookups are case-insensitive.
 */
export const streamers = sqliteTable(
  "streamers",
  {
    id: integer("id").primaryKey({ autoIncrement: true }),
    twitchLogin: text("twitch_login").notNull(),
    xHandle: text("x_handle"),
    /** high | medium | low */
    priority: text("priority").notNull().default("medium"),
    active: integer("active", { mode: "boolean" }).notNull().default(true),
    /** watching | queued | processing | ready | failed | paused */
    state: text("state").notNull().default("watching"),
    lastVodId: text("last_vod_id"),
    lastProcessedAt: text("last_processed_at"),
    createdAt: text("created_at").notNull(),
  },
  (t) => [
    uniqueIndex("streamers_twitch_login_unique").on(t.twitchLogin),
    index("streamers_active_priority_idx").on(t.active, t.priority),
  ],
);

/**
 * Candidate quotes awaiting human review.
 * A row only exists when the deterministic matcher located the quote in the
 * transcript word tokens, so start/end seconds are always evidence-derived.
 */
export const quotes = sqliteTable(
  "quotes",
  {
    id: text("id").primaryKey(),
    streamerId: integer("streamer_id")
      .notNull()
      .references(() => streamers.id),
    vodId: text("vod_id").notNull(),
    vodUrl: text("vod_url").notNull(),
    streamTitle: text("stream_title").notNull(),
    startSeconds: real("start_seconds").notNull(),
    endSeconds: real("end_seconds").notNull(),
    /** Reconstructed from matched transcript words, never the model's copy. */
    verbatimQuote: text("verbatim_quote").notNull(),
    tweetDraft: text("tweet_draft").notNull(),
    context: text("context").notNull(),
    marketTitle: text("market_title"),
    marketProbability: real("market_probability"),
    /** When the market probability was observed. */
    marketAsOf: text("market_as_of"),
    speakerConfidence: real("speaker_confidence").notNull(),
    /** How the speaker confidence was derived, e.g. "heuristic:no-diarization". */
    speakerBasis: text("speaker_basis"),
    transcriptConfidence: real("transcript_confidence").notNull(),
    /** 1 only when deterministic matching passed. */
    timestampMatched: integer("timestamp_matched", { mode: "boolean" })
      .notNull()
      .default(true),
    /** pending | approved | rejected */
    status: text("status").notNull().default("pending"),
    runId: text("run_id"),
    reviewedBy: text("reviewed_by"),
    reviewedAt: text("reviewed_at"),
    editedBy: text("edited_by"),
    createdAt: text("created_at").notNull(),
    updatedAt: text("updated_at").notNull(),
  },
  (t) => [
    index("quotes_status_created_idx").on(t.status, t.createdAt),
    // Idempotency: the same moment of the same VOD can only land once.
    uniqueIndex("quotes_vod_span_unique").on(
      t.vodId,
      t.startSeconds,
      t.endSeconds,
    ),
  ],
);

/** Audit trail for editor changes to the suggested post. */
export const quoteRevisions = sqliteTable(
  "quote_revisions",
  {
    id: integer("id").primaryKey({ autoIncrement: true }),
    quoteId: text("quote_id")
      .notNull()
      .references(() => quotes.id),
    previousDraft: text("previous_draft").notNull(),
    newDraft: text("new_draft").notNull(),
    editedBy: text("edited_by").notNull(),
    createdAt: text("created_at").notNull(),
  },
  (t) => [index("quote_revisions_quote_idx").on(t.quoteId)],
);

/**
 * Durable per-VOD processing state. Replaces the prototype's ephemeral
 * state.json so a restarted container never reprocesses or double-processes.
 */
export const vods = sqliteTable(
  "vods",
  {
    /** Twitch VOD id. */
    id: text("id").primaryKey(),
    streamerId: integer("streamer_id")
      .notNull()
      .references(() => streamers.id),
    url: text("url").notNull(),
    title: text("title").notNull(),
    /** Twitch creation time. */
    createdAt: text("created_at").notNull(),
    durationSeconds: real("duration_seconds"),
    /** discovered | downloading | transcribing | extracting | complete | failed | skipped */
    status: text("status").notNull().default("discovered"),
    attemptCount: integer("attempt_count").notNull().default(0),
    lastError: text("last_error"),
    processingStartedAt: text("processing_started_at"),
    /** Lease expiry; a stale lock can be reclaimed after this time. */
    leaseExpiresAt: text("lease_expires_at"),
    leaseOwner: text("lease_owner"),
    processedAt: text("processed_at"),
    /** Measured audio hours actually processed. */
    hoursProcessed: real("hours_processed"),
    transcriptUri: text("transcript_uri"),
    discoveredAt: text("discovered_at").notNull(),
  },
  (t) => [
    index("vods_status_idx").on(t.status),
    index("vods_streamer_idx").on(t.streamerId),
  ],
);

/** One row per nightly (or manual) worker run. All stats are measured. */
export const runs = sqliteTable(
  "runs",
  {
    id: text("id").primaryKey(),
    /** scheduled | manual */
    trigger: text("trigger").notNull().default("scheduled"),
    startedAt: text("started_at").notNull(),
    finishedAt: text("finished_at"),
    /** running | complete | partial | failed */
    status: text("status").notNull().default("running"),
    vodsDiscovered: integer("vods_discovered").notNull().default(0),
    vodsProcessed: integer("vods_processed").notNull().default(0),
    vodsFailed: integer("vods_failed").notNull().default(0),
    hoursProcessed: real("hours_processed").notNull().default(0),
    candidatesCreated: integer("candidates_created").notNull().default(0),
    failureSummary: text("failure_summary"),
    /** Run-level lease preventing two schedulers from overlapping. */
    leaseExpiresAt: text("lease_expires_at"),
    leaseOwner: text("lease_owner"),
    /** pending | sent | failed | none */
    deliveryStatus: text("delivery_status").notNull().default("none"),
    deliveryError: text("delivery_error"),
  },
  (t) => [index("runs_started_idx").on(t.startedAt)],
);

/** Versioned house style + schedule configuration. Singleton = id 1. */
export const editorialSettings = sqliteTable("editorial_settings", {
  id: integer("id").primaryKey({ autoIncrement: true }),
  tweetTemplate: text("tweet_template").notNull(),
  /** JSON array of approved example posts. */
  examples: text("examples").notNull().default("[]"),
  attributionRules: text("attribution_rules").notNull().default(""),
  /** JSON arrays. */
  requiredTerms: text("required_terms").notNull().default("[]"),
  bannedTerms: text("banned_terms").notNull().default("[]"),
  avoidTopics: text("avoid_topics").notNull().default("[]"),
  priorityTopics: text("priority_topics").notNull().default("[]"),
  profanityAllowed: integer("profanity_allowed", { mode: "boolean" })
    .notNull()
    .default(false),
  shorteningAllowed: integer("shortening_allowed", { mode: "boolean" })
    .notNull()
    .default(false),
  emojiRules: text("emoji_rules").notNull().default(""),
  hashtagRules: text("hashtag_rules").notNull().default(""),
  candidatesPerVod: integer("candidates_per_vod").notNull().default(12),
  maxDraftChars: integer("max_draft_chars").notNull().default(280),
  scheduleTime: text("schedule_time").notNull().default("23:00"),
  scheduleTimezone: text("schedule_timezone").notNull().default("Europe/London"),
  /** dashboard | email | slack | discord */
  deliveryDestination: text("delivery_destination").notNull().default("dashboard"),
  /** Whether the operator has enabled the nightly schedule. */
  scheduleEnabled: integer("schedule_enabled", { mode: "boolean" })
    .notNull()
    .default(false),
  version: integer("version").notNull().default(1),
  updatedAt: text("updated_at").notNull(),
});

/** Persisted transcript for post-hoc auditing of every accepted quote. */
export const transcriptSegments = sqliteTable(
  "transcript_segments",
  {
    id: integer("id").primaryKey({ autoIncrement: true }),
    vodId: text("vod_id").notNull(),
    segmentIndex: integer("segment_index").notNull(),
    startSeconds: real("start_seconds").notNull(),
    endSeconds: real("end_seconds").notNull(),
    text: text("text").notNull(),
    /** JSON array of {text,start,end} word tokens in absolute VOD time. */
    wordsJson: text("words_json").notNull(),
    createdAt: text("created_at").notNull(),
  },
  (t) => [
    uniqueIndex("transcript_segment_unique").on(t.vodId, t.segmentIndex),
    index("transcript_vod_idx").on(t.vodId),
  ],
);
