import { isReviewerAuthed, reviewerIdentity, unauthorized } from "@/lib/auth";
import { badRequest, draftSchema } from "@/lib/validation";
import { getQuote, listRevisions, updateQuoteDraft } from "@/db/queries";

export const dynamic = "force-dynamic";

/**
 * PATCH /api/quotes/{id}/draft — edit the suggested post.
 * The verbatim quote is immutable here by design: editors may rewrite the
 * copy around a quote, never the quote itself.
 */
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

  const parsed = draftSchema.safeParse(body);
  if (!parsed.success) return badRequest(parsed.error);

  if (!getQuote(id)) {
    return Response.json({ error: "not_found" }, { status: 404 });
  }

  const editor = await reviewerIdentity();
  const ok = updateQuoteDraft(id, parsed.data.tweetDraft, editor);
  if (!ok) return Response.json({ error: "not_found" }, { status: 404 });

  return Response.json({ ok: true, id, tweetDraft: parsed.data.tweetDraft });
}

/** GET /api/quotes/{id}/draft — revision history for the audit trail. */
export async function GET(
  _request: Request,
  ctx: { params: Promise<{ id: string }> },
) {
  if (!(await isReviewerAuthed())) return unauthorized();
  const { id } = await ctx.params;
  if (!getQuote(id)) return Response.json({ error: "not_found" }, { status: 404 });
  return Response.json({ revisions: listRevisions(id) });
}
