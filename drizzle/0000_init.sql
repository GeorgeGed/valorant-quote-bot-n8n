CREATE TABLE `editorial_settings` (
	`id` integer PRIMARY KEY AUTOINCREMENT NOT NULL,
	`tweet_template` text NOT NULL,
	`examples` text DEFAULT '[]' NOT NULL,
	`attribution_rules` text DEFAULT '' NOT NULL,
	`required_terms` text DEFAULT '[]' NOT NULL,
	`banned_terms` text DEFAULT '[]' NOT NULL,
	`avoid_topics` text DEFAULT '[]' NOT NULL,
	`priority_topics` text DEFAULT '[]' NOT NULL,
	`profanity_allowed` integer DEFAULT false NOT NULL,
	`shortening_allowed` integer DEFAULT false NOT NULL,
	`emoji_rules` text DEFAULT '' NOT NULL,
	`hashtag_rules` text DEFAULT '' NOT NULL,
	`candidates_per_vod` integer DEFAULT 12 NOT NULL,
	`max_draft_chars` integer DEFAULT 280 NOT NULL,
	`schedule_time` text DEFAULT '23:00' NOT NULL,
	`schedule_timezone` text DEFAULT 'Europe/London' NOT NULL,
	`delivery_destination` text DEFAULT 'dashboard' NOT NULL,
	`schedule_enabled` integer DEFAULT false NOT NULL,
	`version` integer DEFAULT 1 NOT NULL,
	`updated_at` text NOT NULL
);
--> statement-breakpoint
CREATE TABLE `quote_revisions` (
	`id` integer PRIMARY KEY AUTOINCREMENT NOT NULL,
	`quote_id` text NOT NULL,
	`previous_draft` text NOT NULL,
	`new_draft` text NOT NULL,
	`edited_by` text NOT NULL,
	`created_at` text NOT NULL,
	FOREIGN KEY (`quote_id`) REFERENCES `quotes`(`id`) ON UPDATE no action ON DELETE no action
);
--> statement-breakpoint
CREATE INDEX `quote_revisions_quote_idx` ON `quote_revisions` (`quote_id`);--> statement-breakpoint
CREATE TABLE `quotes` (
	`id` text PRIMARY KEY NOT NULL,
	`streamer_id` integer NOT NULL,
	`vod_id` text NOT NULL,
	`vod_url` text NOT NULL,
	`stream_title` text NOT NULL,
	`start_seconds` real NOT NULL,
	`end_seconds` real NOT NULL,
	`verbatim_quote` text NOT NULL,
	`tweet_draft` text NOT NULL,
	`context` text NOT NULL,
	`market_title` text,
	`market_probability` real,
	`market_as_of` text,
	`speaker_confidence` real NOT NULL,
	`speaker_basis` text,
	`transcript_confidence` real NOT NULL,
	`timestamp_matched` integer DEFAULT true NOT NULL,
	`status` text DEFAULT 'pending' NOT NULL,
	`run_id` text,
	`reviewed_by` text,
	`reviewed_at` text,
	`edited_by` text,
	`created_at` text NOT NULL,
	`updated_at` text NOT NULL,
	FOREIGN KEY (`streamer_id`) REFERENCES `streamers`(`id`) ON UPDATE no action ON DELETE no action
);
--> statement-breakpoint
CREATE INDEX `quotes_status_created_idx` ON `quotes` (`status`,`created_at`);--> statement-breakpoint
CREATE UNIQUE INDEX `quotes_vod_span_unique` ON `quotes` (`vod_id`,`start_seconds`,`end_seconds`);--> statement-breakpoint
CREATE TABLE `runs` (
	`id` text PRIMARY KEY NOT NULL,
	`trigger` text DEFAULT 'scheduled' NOT NULL,
	`started_at` text NOT NULL,
	`finished_at` text,
	`status` text DEFAULT 'running' NOT NULL,
	`vods_discovered` integer DEFAULT 0 NOT NULL,
	`vods_processed` integer DEFAULT 0 NOT NULL,
	`vods_failed` integer DEFAULT 0 NOT NULL,
	`hours_processed` real DEFAULT 0 NOT NULL,
	`candidates_created` integer DEFAULT 0 NOT NULL,
	`failure_summary` text,
	`lease_expires_at` text,
	`lease_owner` text,
	`delivery_status` text DEFAULT 'none' NOT NULL,
	`delivery_error` text
);
--> statement-breakpoint
CREATE INDEX `runs_started_idx` ON `runs` (`started_at`);--> statement-breakpoint
CREATE TABLE `streamers` (
	`id` integer PRIMARY KEY AUTOINCREMENT NOT NULL,
	`twitch_login` text NOT NULL,
	`x_handle` text,
	`priority` text DEFAULT 'medium' NOT NULL,
	`active` integer DEFAULT true NOT NULL,
	`state` text DEFAULT 'watching' NOT NULL,
	`last_vod_id` text,
	`last_processed_at` text,
	`created_at` text NOT NULL
);
--> statement-breakpoint
CREATE UNIQUE INDEX `streamers_twitch_login_unique` ON `streamers` (`twitch_login`);--> statement-breakpoint
CREATE INDEX `streamers_active_priority_idx` ON `streamers` (`active`,`priority`);--> statement-breakpoint
CREATE TABLE `transcript_segments` (
	`id` integer PRIMARY KEY AUTOINCREMENT NOT NULL,
	`vod_id` text NOT NULL,
	`segment_index` integer NOT NULL,
	`start_seconds` real NOT NULL,
	`end_seconds` real NOT NULL,
	`text` text NOT NULL,
	`words_json` text NOT NULL,
	`created_at` text NOT NULL
);
--> statement-breakpoint
CREATE UNIQUE INDEX `transcript_segment_unique` ON `transcript_segments` (`vod_id`,`segment_index`);--> statement-breakpoint
CREATE INDEX `transcript_vod_idx` ON `transcript_segments` (`vod_id`);--> statement-breakpoint
CREATE TABLE `vods` (
	`id` text PRIMARY KEY NOT NULL,
	`streamer_id` integer NOT NULL,
	`url` text NOT NULL,
	`title` text NOT NULL,
	`created_at` text NOT NULL,
	`duration_seconds` real,
	`status` text DEFAULT 'discovered' NOT NULL,
	`attempt_count` integer DEFAULT 0 NOT NULL,
	`last_error` text,
	`processing_started_at` text,
	`lease_expires_at` text,
	`lease_owner` text,
	`processed_at` text,
	`hours_processed` real,
	`transcript_uri` text,
	`discovered_at` text NOT NULL,
	FOREIGN KEY (`streamer_id`) REFERENCES `streamers`(`id`) ON UPDATE no action ON DELETE no action
);
--> statement-breakpoint
CREATE INDEX `vods_status_idx` ON `vods` (`status`);--> statement-breakpoint
CREATE INDEX `vods_streamer_idx` ON `vods` (`streamer_id`);