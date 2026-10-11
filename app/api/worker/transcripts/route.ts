import { isWorkerAuthed, unauthorized } from "@/lib/auth";
import { badRequest, transcriptSchema } from "@/lib/validation";
import { getTranscript, saveTranscriptSegments } from "@/db/queries";
import { isReviewerAuthed } from "@/lib/auth";

export const dynamic = "force-dynamic";

/**
 * POST /api/worker/transcripts — persist transcript words for audit.
 * Fixes gap #11: every accepted quote can be re-verified against the exact
 * word tokens that produced its timestamps.
 */
export async function POST(request: Request) {
  if (!isWorkerAuthed(request)) return unauthorized();

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest("body must be valid JSON");
  }

  const parsed = transcriptSchema.safeParse(body);
  if (!parsed.success) return badRequest(parsed.error);

  const saved = saveTranscriptSegments(parsed.data.vodId, parsed.data.segments);
  return Response.json({ ok: true, saved });
}

/** GET /api/worker/transcripts?vodId=… — audit read for worker or reviewer. */
export async function GET(request: Request) {
  const vodId = new URL(request.url).searchParams.get("vodId");
  if (!vodId) return badRequest("vodId query param required");
  if (!isWorkerAuthed(request) && !(await isReviewerAuthed())) {
    return unauthorized();
  }
  return Response.json({ segments: getTranscript(vodId) });
}
