import { isReviewerAuthed, isWorkerAuthed, unauthorized } from "@/lib/auth";
import { badRequest, runFinishSchema, runStartSchema } from "@/lib/validation";
import { finishRun, listRuns, startRun } from "@/db/queries";
import { sanitizeError } from "@/lib/format";

export const dynamic = "force-dynamic";

/** GET /api/runs — measured run history for the dashboard (gaps #7, #8, #16). */
export async function GET(request: Request) {
  if (!isWorkerAuthed(request) && !(await isReviewerAuthed())) {
    return unauthorized();
  }
  const runs = listRuns().map((r) => ({
    ...r,
    failureSummary: r.failureSummary ? sanitizeError(r.failureSummary) : null,
    deliveryError: r.deliveryError ? sanitizeError(r.deliveryError) : null,
  }));
  return Response.json({ runs });
}

/**
 * POST /api/runs — start a run and take the global lease.
 * Returns 409 when another run is live, which is how overlapping schedulers
 * exit cleanly instead of double-processing.
 */
export async function POST(request: Request) {
  if (!isWorkerAuthed(request)) return unauthorized();

  let body: unknown = {};
  try {
    body = await request.json();
  } catch {
    // optional body
  }

  const parsed = runStartSchema.safeParse(body ?? {});
  if (!parsed.success) return badRequest(parsed.error);

  const result = startRun(
    parsed.data.trigger,
    parsed.data.owner,
    parsed.data.leaseSeconds,
  );
  if (!result.ok) {
    return Response.json(
      { ok: false, reason: "run_already_active", runId: result.run.id },
      { status: 409 },
    );
  }
  return Response.json({ ok: true, run: result.run }, { status: 201 });
}

/** PATCH /api/runs?id=… — final measured statistics for a run. */
export async function PATCH(request: Request) {
  if (!isWorkerAuthed(request)) return unauthorized();

  const id = new URL(request.url).searchParams.get("id");
  if (!id) return badRequest("id query param required");

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest("body must be valid JSON");
  }

  const parsed = runFinishSchema.safeParse(body);
  if (!parsed.success) return badRequest(parsed.error);

  const patch: Record<string, unknown> = { ...parsed.data };
  if (typeof patch.failureSummary === "string") {
    patch.failureSummary = sanitizeError(patch.failureSummary);
  }
  if (typeof patch.deliveryError === "string") {
    patch.deliveryError = sanitizeError(patch.deliveryError);
  }

  const ok = finishRun(id, patch);
  if (!ok) return Response.json({ error: "not_found" }, { status: 404 });
  return Response.json({ ok: true });
}
