import { isWorkerAuthed, unauthorized } from "@/lib/auth";
import { listActiveStreamers, getSettings } from "@/db/queries";

export const dynamic = "force-dynamic";

/**
 * GET /api/worker/streamers — the worker's source of truth.
 *
 * Fixes prototype gap #5: adding a streamer in the dashboard now changes what
 * the next run monitors, with no worker redeploy or env edit.
 * Exposes only monitoring fields — never reviewer or account data.
 */
export async function GET(request: Request) {
  if (!isWorkerAuthed(request)) return unauthorized();

  const settings = getSettings();
  const streamers = listActiveStreamers().map((s) => ({
    twitchLogin: s.twitchLogin,
    xHandle: s.xHandle,
    priority: s.priority,
    lastVodId: s.lastVodId,
  }));

  return Response.json({
    streamers,
    editorial: {
      tweetTemplate: settings.tweetTemplate,
      examples: safeJson(settings.examples, [] as string[]),
      attributionRules: settings.attributionRules,
      requiredTerms: safeJson(settings.requiredTerms, [] as string[]),
      bannedTerms: safeJson(settings.bannedTerms, [] as string[]),
      avoidTopics: safeJson(settings.avoidTopics, [] as string[]),
      priorityTopics: safeJson(settings.priorityTopics, [] as string[]),
      profanityAllowed: settings.profanityAllowed,
      shorteningAllowed: settings.shorteningAllowed,
      emojiRules: settings.emojiRules,
      hashtagRules: settings.hashtagRules,
      candidatesPerVod: settings.candidatesPerVod,
      maxDraftChars: settings.maxDraftChars,
      version: settings.version,
    },
    schedule: {
      time: settings.scheduleTime,
      timezone: settings.scheduleTimezone,
      enabled: settings.scheduleEnabled,
      destination: settings.deliveryDestination,
    },
  });
}

function safeJson<T>(raw: string, fallback: T): T {
  try {
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}
