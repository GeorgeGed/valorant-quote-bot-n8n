import { isWorkerAuthed, unauthorized } from "@/lib/auth";
import { badRequest, vodClaimSchema, vodStatusSchema } from "@/lib/validation";
import { claimVod, getVod, updateVodStatus } from "@/db/queries";
import { sanitizeError } from "@/lib/format";

export const dynamic = "force-dynamic";

/**
 * POST /api/worker/vods/{id}/claim — atomically lease a VOD for processing.
 * A 409 means another worker already owns it, so overlapping runs are safe.
 */
export async function POST(
  request: Request,
  ctx: { params: Promise<{ id: string }> },
) {
  if (!isWorkerAuthed(request)) return unauthorized();
  const { id } = await ctx.params;

  let body: unknown = {};
  try {
    body = await request.json();
  } catch {
    // Body is optional; defaults apply.
  }

  const parsed = vodClaimSchema.safeParse(body ?? {});
  if (!parsed.success) return badRequest(parsed.error);

  if (!getVod(id)) return Response.json({ error: "not_found" }, { status: 404 });

  const claimed = claimVod(id, parsed.data.owner, parsed.data.leaseSeconds);
  if (!claimed) {
    const current = getVod(id);
    return Response.json(
      {
        ok: false,
        reason: "already_claimed_or_complete",
        status: current?.status,
        attemptCount: current?.attemptCount,
      },
      { status: 409 },
    );
  }
  return Response.json({ ok: true, vod: getVod(id) });
}

/** PATCH /api/worker/vods/{id}/claim — progress, lease renewal, or failure. */
export async function PATCH(
  request: Request,
  ctx: { params: Promise<{ id: string }> },
) {
  if (!isWorkerAuthed(request)) return unauthorized();
  const { id } = await ctx.params;

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest("body must be valid JSON");
  }

  const parsed = vodStatusSchema.safeParse(body);
  if (!parsed.success) return badRequest(parsed.error);

  if (!getVod(id)) return Response.json({ error: "not_found" }, { status: 404 });

  updateVodStatus(id, parsed.data.status, {
    lastError: parsed.data.lastError
      ? sanitizeError(parsed.data.lastError)
      : parsed.data.lastError,
    hoursProcessed: parsed.data.hoursProcessed ?? undefined,
    extendLeaseSeconds: parsed.data.extendLeaseSeconds,
  });

  return Response.json({ ok: true, vod: getVod(id) });
}
