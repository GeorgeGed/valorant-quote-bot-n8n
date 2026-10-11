import { isReviewerAuthed, isWorkerAuthed, unauthorized } from "@/lib/auth";
import { badRequest, settingsSchema } from "@/lib/validation";
import { getSettings, updateSettings } from "@/db/queries";

export const dynamic = "force-dynamic";

/** GET /api/settings — versioned house style + schedule configuration. */
export async function GET(request: Request) {
  if (!isWorkerAuthed(request) && !(await isReviewerAuthed())) {
    return unauthorized();
  }
  return Response.json({ settings: getSettings() });
}

/** PATCH /api/settings — reviewer-only edits to house style / schedule. */
export async function PATCH(request: Request) {
  if (!(await isReviewerAuthed())) return unauthorized();

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest("body must be valid JSON");
  }

  const parsed = settingsSchema.safeParse(body);
  if (!parsed.success) return badRequest(parsed.error);

  // Reject a timezone the runtime cannot resolve before it reaches the DB.
  if (parsed.data.scheduleTimezone) {
    try {
      new Intl.DateTimeFormat("en-US", { timeZone: parsed.data.scheduleTimezone });
    } catch {
      return badRequest("scheduleTimezone is not a valid IANA timezone");
    }
  }

  return Response.json({ ok: true, settings: updateSettings(parsed.data) });
}
