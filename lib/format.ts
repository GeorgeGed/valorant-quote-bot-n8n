/** Pure formatting/parsing helpers shared by the UI and the API layer. */

/** Canonical public Twitch VOD URL. Nothing else is accepted at any boundary. */
export const TWITCH_VOD_URL_RE =
  /^https:\/\/(?:www\.)?twitch\.tv\/videos\/\d+(?:\?.*)?$/;

/** Twitch login, or a twitch.tv channel URL. */
export const TWITCH_LOGIN_RE =
  /^(?:https?:\/\/(?:www\.)?twitch\.tv\/)?([a-zA-Z0-9_]{3,25})\/?$/;

export const MAX_DRAFT_CHARS = 280;

export function isValidVodUrl(url: unknown): url is string {
  return typeof url === "string" && TWITCH_VOD_URL_RE.test(url);
}

/**
 * Normalize a streamer input to a bare lowercase Twitch login.
 * Returns null when the input is not a valid login or channel URL.
 */
export function normalizeStreamerInput(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const match = TWITCH_LOGIN_RE.exec(trimmed);
  if (!match) return null;
  return match[1].toLowerCase();
}

/** Normalize an X handle to a leading-@ form, or null. */
export function normalizeXHandle(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim().replace(/^@+/, "");
  if (!trimmed) return null;
  if (!/^[A-Za-z0-9_]{1,15}$/.test(trimmed)) return null;
  return `@${trimmed}`;
}

/**
 * Twitch deep-link fragment: 8073 seconds -> "2h14m33s".
 * Seconds are floored so the link never lands after the quote starts.
 */
export function toTwitchTimeParam(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  const seconds = safe % 60;
  return `${hours}h${minutes}m${seconds}s`;
}

/** Build the "open the VOD at the quote" link, backing off a couple of seconds. */
export function buildVodDeepLink(vodUrl: string, startSeconds: number): string {
  const base = vodUrl.split("?")[0];
  const lead = Math.max(0, startSeconds - 2);
  return `${base}?t=${toTwitchTimeParam(lead)}`;
}

/** Parse a Twitch duration string ("1h2m3s", "45m", "2h") into seconds. */
export function parseTwitchDuration(duration: unknown): number | null {
  if (typeof duration !== "string") return null;
  const match = /^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$/.exec(duration.trim());
  if (!match || (!match[1] && !match[2] && !match[3])) return null;
  const h = Number(match[1] ?? 0);
  const m = Number(match[2] ?? 0);
  const s = Number(match[3] ?? 0);
  return h * 3600 + m * 60 + s;
}

/** mm:ss / h:mm:ss clock label for the review UI. */
export function formatClock(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  const seconds = safe % 60;
  const mm = String(minutes).padStart(hours > 0 ? 2 : 1, "0");
  const ss = String(seconds).padStart(2, "0");
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** X counts most characters as 1; this is a close, honest approximation. */
export function tweetLength(text: string): number {
  return Array.from(text.trim()).length;
}

/**
 * Compute the next occurrence of a HH:MM local time in a named timezone,
 * correctly handling GMT/BST style transitions by probing the real offset.
 */
export function nextRunAt(
  scheduleTime: string,
  timeZone: string,
  from: Date = new Date(),
): Date | null {
  const m = /^(\d{1,2}):(\d{2})$/.exec(scheduleTime.trim());
  if (!m) return null;
  const targetH = Number(m[1]);
  const targetMin = Number(m[2]);
  if (targetH > 23 || targetMin > 59) return null;

  for (let dayOffset = 0; dayOffset <= 2; dayOffset++) {
    const probe = new Date(from.getTime() + dayOffset * 86400000);
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(probe);
    const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
    const y = Number(get("year"));
    const mo = Number(get("month"));
    const d = Number(get("day"));

    // Resolve the UTC instant whose local wall clock is y-mo-d targetH:targetMin.
    let utcGuess = Date.UTC(y, mo - 1, d, targetH, targetMin, 0);
    for (let i = 0; i < 3; i++) {
      const offset = timeZoneOffsetMs(new Date(utcGuess), timeZone);
      const corrected = Date.UTC(y, mo - 1, d, targetH, targetMin, 0) - offset;
      if (corrected === utcGuess) break;
      utcGuess = corrected;
    }
    if (utcGuess > from.getTime()) return new Date(utcGuess);
  }
  return null;
}

/** Offset (ms) of a timezone at a given instant: local wall clock minus UTC. */
export function timeZoneOffsetMs(at: Date, timeZone: string): number {
  const dtf = new Intl.DateTimeFormat("en-US", {
    timeZone,
    hour12: false,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  const parts = dtf.formatToParts(at);
  const get = (t: string) => Number(parts.find((p) => p.type === t)?.value);
  const asUtc = Date.UTC(
    get("year"),
    get("month") - 1,
    get("day"),
    get("hour") % 24,
    get("minute"),
    get("second"),
  );
  return asUtc - at.getTime();
}

/** Strip anything secret-looking before an error reaches a user or a log. */
export function sanitizeError(message: unknown): string {
  const raw = typeof message === "string" ? message : String(message ?? "");
  return raw
    .replace(/(?:sk|rt|pk)-[A-Za-z0-9_-]{8,}/g, "[redacted]")
    .replace(/Bearer\s+[A-Za-z0-9._-]+/gi, "Bearer [redacted]")
    .replace(/client_secret=[^&\s]+/gi, "client_secret=[redacted]")
    .replace(/([?&](?:access_token|token|key|secret)=)[^&\s]+/gi, "$1[redacted]")
    .slice(0, 500);
}
