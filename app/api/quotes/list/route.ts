import { isReviewerAuthed, unauthorized } from "@/lib/auth";
import { listQuotes } from "@/db/queries";

export const dynamic = "force-dynamic";

/** GET /api/quotes/list?status=pending — the review queue as JSON. */
export async function GET(request: Request) {
  if (!(await isReviewerAuthed())) return unauthorized();

  const status = new URL(request.url).searchParams.get("status") ?? undefined;
  if (status && !["pending", "approved", "rejected"].includes(status)) {
    return Response.json({ error: "invalid_status" }, { status: 400 });
  }

  return Response.json({ quotes: listQuotes(status) });
}
