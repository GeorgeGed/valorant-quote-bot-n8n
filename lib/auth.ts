import { timingSafeEqual, createHash, randomBytes } from "node:crypto";
import { cookies } from "next/headers";

/**
 * Private authentication.
 *
 * Two distinct identities exist:
 *  - Reviewer: a human with the dashboard password. Gets a signed session cookie.
 *  - Worker:   the nightly job, authenticated by a bearer secret.
 *
 * Both comparisons are constant-time. Neither secret is ever echoed back.
 */

const SESSION_COOKIE = "vqd_session";
const SESSION_TTL_MS = 12 * 60 * 60 * 1000;

/** Constant-time string compare that does not leak length via early return. */
export function safeEqual(a: string | undefined, b: string | undefined): boolean {
  if (!a || !b) return false;
  const ha = createHash("sha256").update(a).digest();
  const hb = createHash("sha256").update(b).digest();
  return timingSafeEqual(ha, hb);
}

function requiredSecret(name: string): string | undefined {
  const value = process.env[name];
  if (!value || value.length < 16) return undefined;
  return value;
}

/** Bearer token from the Authorization header, or undefined. */
export function bearerFrom(request: Request): string | undefined {
  const header = request.headers.get("authorization");
  if (!header) return undefined;
  const [scheme, ...rest] = header.split(" ");
  if (scheme.toLowerCase() !== "bearer") return undefined;
  const token = rest.join(" ").trim();
  return token || undefined;
}

/**
 * Authenticate the worker. Returns false when the server has no secret
 * configured, so an unconfigured deployment fails closed rather than open.
 */
export function isWorkerAuthed(request: Request): boolean {
  const expected = requiredSecret("WORKER_INGEST_SECRET");
  if (!expected) return false;
  return safeEqual(bearerFrom(request), expected);
}

/** Session cookie value = sha256(password + salt); salt is stored alongside. */
function sessionToken(password: string, salt: string): string {
  return createHash("sha256").update(`${salt}:${password}`).digest("hex");
}

export function issueSession(password: string): { value: string; maxAge: number } {
  const salt = randomBytes(16).toString("hex");
  const expires = Date.now() + SESSION_TTL_MS;
  const token = sessionToken(password, `${salt}.${expires}`);
  return {
    value: `${salt}.${expires}.${token}`,
    maxAge: Math.floor(SESSION_TTL_MS / 1000),
  };
}

function verifySessionValue(value: string | undefined): boolean {
  const password = requiredSecret("DASHBOARD_PASSWORD");
  if (!password || !value) return false;
  const parts = value.split(".");
  if (parts.length !== 3) return false;
  const [salt, expiresRaw, token] = parts;
  const expires = Number(expiresRaw);
  if (!Number.isFinite(expires) || Date.now() > expires) return false;
  return safeEqual(token, sessionToken(password, `${salt}.${expires}`));
}

/** True when the caller holds a valid reviewer session cookie. */
export async function isReviewerAuthed(): Promise<boolean> {
  const store = await cookies();
  return verifySessionValue(store.get(SESSION_COOKIE)?.value);
}

/** Reviewer identity recorded on review actions. */
export async function reviewerIdentity(): Promise<string> {
  return (await isReviewerAuthed())
    ? (process.env.DASHBOARD_REVIEWER_NAME ?? "reviewer")
    : "unknown";
}

export function checkPassword(candidate: unknown): boolean {
  const password = requiredSecret("DASHBOARD_PASSWORD");
  if (!password || typeof candidate !== "string") return false;
  return safeEqual(candidate, password);
}

export const SESSION_COOKIE_NAME = SESSION_COOKIE;

/** True when the deployment has been given its secrets at all. */
export function authConfigured(): boolean {
  return Boolean(requiredSecret("DASHBOARD_PASSWORD"));
}

export function workerSecretConfigured(): boolean {
  return Boolean(requiredSecret("WORKER_INGEST_SECRET"));
}

export const unauthorized = () =>
  Response.json({ error: "unauthorized" }, { status: 401 });
