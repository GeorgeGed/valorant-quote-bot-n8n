import Database from "better-sqlite3";
import { drizzle } from "drizzle-orm/better-sqlite3";
import fs from "node:fs";
import path from "node:path";
import * as schema from "./schema";

/**
 * SQLite through Drizzle. The schema is D1-compatible (plain SQLite DDL), so
 * moving to Cloudflare D1 later is a driver swap, not a rewrite.
 */
const DB_PATH =
  process.env.DATABASE_PATH ?? path.join(process.cwd(), "data", "desk.db");

declare global {
  // eslint-disable-next-line no-var
  var __vqdDb: ReturnType<typeof createDb> | undefined;
}

function createDb() {
  fs.mkdirSync(path.dirname(DB_PATH), { recursive: true });
  const sqlite = new Database(DB_PATH);
  sqlite.pragma("journal_mode = WAL");
  sqlite.pragma("foreign_keys = ON");
  sqlite.pragma("busy_timeout = 5000");
  applyMigrations(sqlite);
  return drizzle(sqlite, { schema });
}

/** Apply every .sql file in drizzle/ exactly once, tracked in _migrations. */
function applyMigrations(sqlite: Database.Database) {
  const dir = path.join(process.cwd(), "drizzle");
  if (!fs.existsSync(dir)) return;
  sqlite.exec(
    `CREATE TABLE IF NOT EXISTS _migrations (
       name TEXT PRIMARY KEY,
       applied_at TEXT NOT NULL
     )`,
  );
  const applied = new Set(
    sqlite
      .prepare<[], { name: string }>("SELECT name FROM _migrations")
      .all()
      .map((r) => r.name),
  );
  const files = fs
    .readdirSync(dir)
    .filter((f) => f.endsWith(".sql"))
    .sort();
  for (const file of files) {
    if (applied.has(file)) continue;
    const sql = fs.readFileSync(path.join(dir, file), "utf8");
    sqlite.exec("BEGIN");
    try {
      sqlite.exec(sql);
      sqlite
        .prepare("INSERT INTO _migrations (name, applied_at) VALUES (?, ?)")
        .run(file, new Date().toISOString());
      sqlite.exec("COMMIT");
    } catch (err) {
      sqlite.exec("ROLLBACK");
      throw new Error(`Migration ${file} failed: ${(err as Error).message}`);
    }
  }
}

export const db = globalThis.__vqdDb ?? createDb();
if (process.env.NODE_ENV !== "production") globalThis.__vqdDb = db;

export { schema };
export const nowIso = () => new Date().toISOString();
