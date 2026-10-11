import { isWorkerAuthed, unauthorized } from "@/lib/auth";
import { badRequest, vodUpsertSchema } from "@/lib/validation";
import {
  completedVodIds,
  getStreamer,
  listVods,
  upsertStreamer,
  upsertVod,
} from "@/db/queries";

export const dynamic = "force-dynamic";

/**
 * GET /api/worker/vods — durable processed-VOD state.
 * Replaces the prototype's ephemeral state.json (gap #6): a fresh container
 * still knows exactly which VODs are already done.
 */
export async function GET(request: Request) {
  if (!isWorkerAuthed(request)) return unauthorized();
  const url = new URL(request.url);
  const status = url.searchParams.get("status");

  if (status === "completed") {
    return Response.json({ vodIds: completedVodIds() });
  }
  return Response.json({
    vods: listVods(status ? status.split(",") : undefined),
    completedIds: completedVodIds(),
  });
}

/** POST /api/worker/vods — record discovered VODs before any processing. */
export async function POST(request: Request) {
  if (!isWorkerAuthed(request)) return unauthorized();

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest("body must be valid JSON");
  }

  const parsed = vodUpsertSchema.safeParse(body);
  if (!parsed.success) return badRequest(parsed.error);

  const saved: string[] = [];
  for (const v of parsed.data.vods) {
    const login = v.streamer.toLowerCase();
    const streamer = getStreamer(login) ?? upsertStreamer({ twitchLogin: login });
    upsertVod({
      id: v.id,
      streamerId: streamer.id,
      url: v.url,
      title: v.title,
      createdAt: v.createdAt,
      durationSeconds: v.durationSeconds ?? null,
    });
    saved.push(v.id);
  }

  return Response.json({ ok: true, saved });
}
