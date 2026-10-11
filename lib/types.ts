export type Priority = "high" | "medium" | "low";
export type StreamerState =
  | "watching"
  | "queued"
  | "processing"
  | "ready"
  | "failed"
  | "paused";
export type QuoteStatus = "pending" | "approved" | "rejected";
export type VodStatus =
  | "discovered"
  | "downloading"
  | "transcribing"
  | "extracting"
  | "complete"
  | "failed"
  | "skipped";
export type RunStatus = "running" | "complete" | "partial" | "failed";

export const PRIORITIES: Priority[] = ["high", "medium", "low"];
export const QUOTE_STATUSES: QuoteStatus[] = ["pending", "approved", "rejected"];

export interface QuoteRow {
  id: string;
  streamerId: number;
  vodId: string;
  vodUrl: string;
  streamTitle: string;
  startSeconds: number;
  endSeconds: number;
  verbatimQuote: string;
  tweetDraft: string;
  context: string;
  marketTitle: string | null;
  marketProbability: number | null;
  marketAsOf: string | null;
  speakerConfidence: number;
  speakerBasis: string | null;
  transcriptConfidence: number;
  timestampMatched: boolean;
  status: string;
  runId: string | null;
  reviewedBy: string | null;
  reviewedAt: string | null;
  editedBy: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface QuoteWithStreamer extends QuoteRow {
  twitchLogin: string;
  xHandle: string | null;
  priority: string;
}

export interface StreamerRow {
  id: number;
  twitchLogin: string;
  xHandle: string | null;
  priority: string;
  active: boolean;
  state: string;
  lastVodId: string | null;
  lastProcessedAt: string | null;
  createdAt: string;
}

export interface RunRow {
  id: string;
  trigger: string;
  startedAt: string;
  finishedAt: string | null;
  status: string;
  vodsDiscovered: number;
  vodsProcessed: number;
  vodsFailed: number;
  hoursProcessed: number;
  candidatesCreated: number;
  failureSummary: string | null;
  deliveryStatus: string;
  deliveryError: string | null;
}

/** Measured queue/run statistics rendered in the dashboard header. */
export interface DeskStats {
  pending: number;
  approved: number;
  rejected: number;
  total: number;
  vodsScanned: number;
  hoursProcessed: number;
  candidates: number;
  highConfidencePct: number | null;
  lastRun: RunRow | null;
  scheduleEnabled: boolean;
  scheduleTime: string;
  scheduleTimezone: string;
  nextRunIso: string | null;
  deliveryDestination: string;
}
