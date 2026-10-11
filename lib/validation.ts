import { z } from "zod";
import { TWITCH_VOD_URL_RE, MAX_DRAFT_CHARS } from "./format";

/**
 * Runtime validation for every request body. TypeScript types are not
 * runtime validation; nothing reaches the database without passing through here.
 */

/** Hard cap on an ingest body, checked before JSON parsing. */
export const MAX_INGEST_BYTES = 2 * 1024 * 1024;

const probability = z.number().min(0).max(1);

export const ingestQuoteSchema = z.object({
  vodUrl: z.string().regex(TWITCH_VOD_URL_RE, "must be a public Twitch VOD URL"),
  streamTitle: z.string().min(1).max(300),
  startSeconds: z.number().min(0).finite(),
  endSeconds: z.number().min(0).finite(),
  verbatimQuote: z.string().trim().min(1).max(2000),
  tweetDraft: z.string().trim().min(1).max(MAX_DRAFT_CHARS),
  context: z.string().trim().min(1).max(1000),
  marketTitle: z.string().max(300).nullable().optional(),
  marketProbability: probability.nullable().optional(),
  marketAsOf: z.string().max(40).nullable().optional(),
  speakerConfidence: probability,
  speakerBasis: z.string().max(200).nullable().optional(),
  transcriptConfidence: probability,
  timestampMatched: z.boolean().optional().default(true),
}).refine((q) => q.endSeconds > q.startSeconds, {
  message: "endSeconds must be greater than startSeconds",
  path: ["endSeconds"],
});

export const ingestSchema = z.object({
  streamer: z.string().trim().min(3).max(25),
  xHandle: z.string().max(20).nullable().optional(),
  vodId: z.string().regex(/^\d+$/, "vodId must be numeric"),
  processedHours: z.number().min(0).max(48).optional(),
  runId: z.string().max(64).nullable().optional(),
  quotes: z.array(ingestQuoteSchema).max(100),
});

export const statusSchema = z.object({
  status: z.enum(["pending", "approved", "rejected"]),
});

export const draftSchema = z.object({
  tweetDraft: z.string().trim().min(1).max(MAX_DRAFT_CHARS),
});

export const addStreamerSchema = z.object({
  streamer: z.string().trim().min(1).max(120),
  xHandle: z.string().max(20).nullable().optional(),
  priority: z.enum(["high", "medium", "low"]).optional(),
});

export const updateStreamerSchema = z.object({
  active: z.boolean().optional(),
  priority: z.enum(["high", "medium", "low"]).optional(),
  xHandle: z.string().max(20).nullable().optional(),
});

export const runStartSchema = z.object({
  trigger: z.enum(["scheduled", "manual"]).default("manual"),
  leaseSeconds: z.number().int().min(60).max(86400).default(21600),
  owner: z.string().max(80).default("worker"),
});

export const runFinishSchema = z.object({
  status: z.enum(["running", "complete", "partial", "failed"]),
  vodsDiscovered: z.number().int().min(0).optional(),
  vodsProcessed: z.number().int().min(0).optional(),
  vodsFailed: z.number().int().min(0).optional(),
  hoursProcessed: z.number().min(0).optional(),
  candidatesCreated: z.number().int().min(0).optional(),
  failureSummary: z.string().max(4000).nullable().optional(),
  deliveryStatus: z.enum(["pending", "sent", "failed", "none"]).optional(),
  deliveryError: z.string().max(1000).nullable().optional(),
});

export const vodUpsertSchema = z.object({
  vods: z
    .array(
      z.object({
        id: z.string().regex(/^\d+$/),
        streamer: z.string().trim().min(3).max(25),
        url: z.string().regex(TWITCH_VOD_URL_RE),
        title: z.string().min(1).max(300),
        createdAt: z.string().min(1).max(40),
        durationSeconds: z.number().min(0).nullable().optional(),
      }),
    )
    .max(200),
});

export const vodClaimSchema = z.object({
  owner: z.string().max(80).default("worker"),
  leaseSeconds: z.number().int().min(60).max(86400).default(10800),
});

export const vodStatusSchema = z.object({
  status: z.enum([
    "discovered",
    "downloading",
    "transcribing",
    "extracting",
    "complete",
    "failed",
    "skipped",
  ]),
  lastError: z.string().max(2000).nullable().optional(),
  hoursProcessed: z.number().min(0).nullable().optional(),
  extendLeaseSeconds: z.number().int().min(0).max(86400).optional(),
});

export const transcriptSchema = z.object({
  vodId: z.string().regex(/^\d+$/),
  segments: z
    .array(
      z.object({
        segmentIndex: z.number().int().min(0),
        startSeconds: z.number().min(0),
        endSeconds: z.number().min(0),
        text: z.string(),
        words: z.array(
          z.object({
            text: z.string(),
            start: z.number().min(0),
            end: z.number().min(0),
          }),
        ),
      }),
    )
    .max(500),
});

export const settingsSchema = z.object({
  tweetTemplate: z.string().max(4000).optional(),
  examples: z.array(z.string().max(1000)).max(20).optional(),
  attributionRules: z.string().max(2000).optional(),
  requiredTerms: z.array(z.string().max(80)).max(50).optional(),
  bannedTerms: z.array(z.string().max(80)).max(200).optional(),
  avoidTopics: z.array(z.string().max(120)).max(50).optional(),
  priorityTopics: z.array(z.string().max(120)).max(50).optional(),
  profanityAllowed: z.boolean().optional(),
  shorteningAllowed: z.boolean().optional(),
  emojiRules: z.string().max(1000).optional(),
  hashtagRules: z.string().max(1000).optional(),
  candidatesPerVod: z.number().int().min(1).max(50).optional(),
  scheduleTime: z.string().regex(/^\d{1,2}:\d{2}$/).optional(),
  scheduleTimezone: z.string().max(60).optional(),
  deliveryDestination: z.enum(["dashboard", "email", "slack", "discord"]).optional(),
  scheduleEnabled: z.boolean().optional(),
});

export function badRequest(error: unknown) {
  const issues =
    error instanceof z.ZodError
      ? error.issues.map((i) => `${i.path.join(".") || "body"}: ${i.message}`)
      : [String(error)];
  return Response.json({ error: "invalid_request", issues }, { status: 400 });
}
