import { isReviewerAuthed, unauthorized } from "@/lib/auth";
import { addStreamerSchema, badRequest, updateStreamerSchema } from "@/lib/validation";
import { listStreamers, updateStreamer, upsertStreamer } from "@/db/queries";
import { normalizeStreamerInput, normalizeXHandle } from "@/lib/format";

export const dynamic = "force-dynamic";

/** GET /api/streamers — the monitor list for the dashboard. */
export async function GET() {
  if (!(await isReviewerAuthed())) return unauthorized();
  return Response.json({ streamers: listStreamers() });
}

/** POST /api/streamers — add or reactivate a monitored channel. */
export async function POST(request: Request) {
  if (!(await isReviewerAuthed())) return unauthorized();

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest("body must be valid JSON");
  }

  const parsed = addStreamerSchema.safeParse(body);
  if (!parsed.success) return badRequest(parsed.error);

  const login = normalizeStreamerInput(parsed.data.streamer);
  if (!login) {
    return badRequest("streamer must be a Twitch login or twitch.tv channel URL");
  }

  const streamer = upsertStreamer({
    twitchLogin: login,
    xHandle: normalizeXHandle(parsed.data.xHandle ?? undefined),
    priority: parsed.data.priority,
    reactivate: true,
  });

  return Response.json({ ok: true, streamer }, { status: 201 });
}

/** PATCH /api/streamers?id=N — pause, resume, reprioritize. */
export async function PATCH(request: Request) {
  if (!(await isReviewerAuthed())) return unauthorized();

  const id = Number(new URL(request.url).searchParams.get("id"));
  if (!Number.isInteger(id) || id <= 0) return badRequest("id query param required");

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest("body must be valid JSON");
  }

  const parsed = updateStreamerSchema.safeParse(body);
  if (!parsed.success) return badRequest(parsed.error);

  const patch = { ...parsed.data } as {
    active?: boolean;
    priority?: "high" | "medium" | "low";
    xHandle?: string | null;
  };
  if (patch.xHandle !== undefined && patch.xHandle !== null) {
    patch.xHandle = normalizeXHandle(patch.xHandle);
  }

  const streamer = updateStreamer(id, patch);
  if (!streamer) return Response.json({ error: "not_found" }, { status: 404 });
  return Response.json({ ok: true, streamer });
}
