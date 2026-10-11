import { isReviewerAuthed, reviewerIdentity, unauthorized } from "@/lib/auth";
import { badRequest, statusSchema } from "@/lib/validation";
import { getQuote, setQuoteStatus } from "@/db/queries";

export const dynamic = "force-dynamic";

/** PATCH /api/quotes/{id} — approve, reject, or return a candidate to review. */
export async function PATCH(
  request: Request,
  ctx: { params: Promise<{ id: string }> },
) {
  if (!(await isReviewerAuthed())) return unauthorized();
  const { id } = await ctx.params;

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest("body must be valid JSON");
  }

  const parsed = statusSchema.safeParse(body);
  if (!parsed.success) return badRequest(parsed.error);

  if (!getQuote(id)) {
    return Response.json({ error: "not_found" }, { status: 404 });
  }

  const reviewer = await reviewerIdentity();
  const ok = setQuoteStatus(id, parsed.data.status, reviewer);
  if (!ok) return Response.json({ error: "not_found" }, { status: 404 });

  return Response.json({ ok: true, id, status: parsed.data.status });
}

export async function GET(
  _request: Request,
  ctx: { params: Promise<{ id: string }> },
) {
  if (!(await isReviewerAuthed())) return unauthorized();
  const { id } = await ctx.params;
  const quote = getQuote(id);
  if (!quote) return Response.json({ error: "not_found" }, { status: 404 });
  return Response.json({ quote });
}
