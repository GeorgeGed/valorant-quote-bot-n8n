import { isWorkerAuthed, unauthorized } from "@/lib/auth";
import { badRequest, ingestSchema, MAX_INGEST_BYTES } from "@/lib/validation";
import {
  bumpRunStats,
  insertQuotes,
  markVodComplete,
  setStreamerState,
  upsertStreamer,
} from "@/db/queries";
import { normalizeXHandle } from "@/lib/format";
import { nowIso } from "@/db";
import { sanitizeError } from "@/lib/format";

export const dynamic = "force-dynamic";

/**
 * POST /api/ingest — receive a finished batch from the worker.
 *
 * Contract: guide 11.1. Worker-authenticated, size-limited, fully validated,
 * idempotent. Marks the VOD complete only after the quotes are committed.
 */
export async function POST(request: Request) {
  if (!isWorkerAuthed(request)) return unauthorized();

  const declared = Number(request.headers.get("content-length") ?? 0);
  if (declared > MAX_INGEST_BYTES) {
    return Response.json({ error: "payload_too_large" }, { status: 413 });
  }

  let raw: string;
  try {
    raw = await request.text();
  } catch {
    return Response.json({ error: "unreadable_body" }, { status: 400 });
  }
  if (raw.length > MAX_INGEST_BYTES) {
    return Response.json({ error: "payload_too_large" }, { status: 413 });
  }

  let body: unknown;
  try {
    body = JSON.parse(raw);
  } catch {
    return badRequest("body must be valid JSON");
  }

  const parsed = ingestSchema.safeParse(body);
  if (!parsed.success) return badRequest(parsed.error);
  const data = parsed.data;

  // Every quote must belong to the VOD it claims to come from.
  const mismatch = data.quotes.find(
    (q) => !q.vodUrl.includes(`/videos/${data.vodId}`),
  );
  if (mismatch) {
    return badRequest("vodUrl does not match vodId");
  }

  try {
    const streamer = upsertStreamer({
      twitchLogin: data.streamer,
      xHandle: normalizeXHandle(data.xHandle ?? undefined),
    });

    const inserted = insertQuotes(
      streamer.id,
      data.vodId,
      data.quotes,
      data.runId ?? null,
    );

    // The VOD is only complete once its quotes are durably stored.
    // Creates the row when the worker never registered it (direct pipeline run).
    markVodComplete({
      id: data.vodId,
      streamerId: streamer.id,
      url: `https://www.twitch.tv/videos/${data.vodId}`,
      title: data.quotes[0]?.streamTitle ?? "Untitled stream",
      hoursProcessed: data.processedHours ?? null,
    });

    setStreamerState(streamer.id, inserted > 0 ? "ready" : "watching", {
      lastVodId: data.vodId,
      lastProcessedAt: nowIso(),
    });

    if (data.runId) {
      bumpRunStats(data.runId, {
        vodsProcessed: 1,
        hoursProcessed: data.processedHours ?? 0,
        candidatesCreated: inserted,
      });
    }

    return Response.json({ ok: true, inserted });
  } catch (error) {
    console.error("ingest failed:", sanitizeError((error as Error).message));
    return Response.json({ error: "ingest_failed" }, { status: 500 });
  }
}
