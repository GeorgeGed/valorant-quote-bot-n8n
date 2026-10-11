import { cookies } from "next/headers";
import { checkPassword, issueSession, SESSION_COOKIE_NAME, authConfigured } from "@/lib/auth";
import { badRequest } from "@/lib/validation";

export const dynamic = "force-dynamic";

/** POST /api/auth/login — exchange the dashboard password for a session cookie. */
export async function POST(request: Request) {
  if (!authConfigured()) {
    return Response.json(
      { error: "auth_not_configured", detail: "DASHBOARD_PASSWORD is not set" },
      { status: 503 },
    );
  }

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest("body must be valid JSON");
  }

  const password = (body as { password?: unknown })?.password;
  if (!checkPassword(password)) {
    // Uniform delay-free failure; no hint about which part was wrong.
    return Response.json({ error: "invalid_credentials" }, { status: 401 });
  }

  const session = issueSession(password as string);
  const store = await cookies();
  store.set(SESSION_COOKIE_NAME, session.value, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: session.maxAge,
  });

  return Response.json({ ok: true });
}

/** DELETE /api/auth/login — sign out. */
export async function DELETE() {
  const store = await cookies();
  store.delete(SESSION_COOKIE_NAME);
  return Response.json({ ok: true });
}
