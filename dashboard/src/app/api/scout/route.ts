import { spawn } from "node:child_process";
import { closeSync, openSync } from "node:fs";
import { mkdir, readFile, rm, stat, writeFile } from "node:fs/promises";
import path from "node:path";
import { NextResponse } from "next/server";
import { engineApiUrl, engineBaseUrl, hasRemoteEngine } from "@/lib/engine";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 60;

const LOCK_STALE_MS = Number(process.env.SCOUT_LOCK_STALE_MS || 12 * 60_000);

interface ScoutLock {
  startedAt: string;
  niche: string | null;
  pid: number;
}

async function resolveEngineDir(): Promise<string | null> {
  const candidates = [
    process.env.KLIPR_ENGINE_DIR,
    path.resolve(process.cwd(), "..", "engine"),
    path.resolve(process.cwd(), "engine"),
  ].filter((value): value is string => Boolean(value));

  for (const candidate of candidates) {
    try {
      const info = await stat(path.join(candidate, "scout.py"));
      if (info.isFile()) return candidate;
    } catch {
      // try the next candidate
    }
  }
  return null;
}

function resolvePython(engineDir: string): string {
  if (process.env.KLIPR_PYTHON) return process.env.KLIPR_PYTHON;
  if (process.platform === "win32") {
    return path.join(engineDir, ".venv", "Scripts", "python.exe");
  }
  return path.join(engineDir, ".venv", "bin", "python");
}

function cleanNiche(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const niche = value.replace(/[<>]/g, "").replace(/\s+/g, " ").trim().slice(0, 60);
  return niche || null;
}

async function readLock(engineDir: string): Promise<ScoutLock | null> {
  try {
    const raw = await readFile(path.join(engineDir, ".work", "scout.lock"), "utf8");
    const parsed = JSON.parse(raw) as ScoutLock;
    return parsed && parsed.startedAt ? parsed : null;
  } catch {
    return null;
  }
}

export async function GET() {
  if (hasRemoteEngine()) {
    try {
      const response = await fetch(engineApiUrl("/health"), { cache: "no-store", signal: AbortSignal.timeout(10000) });
      const payload = (await response.json().catch(() => ({}))) as Record<string, unknown>;
      if (!response.ok) {
        return NextResponse.json({
          running: false,
          engine: engineBaseUrl(),
          error: String(payload.error ?? `Engine returned ${response.status}`),
        });
      }
      return NextResponse.json({
        running: payload.status === "ok",
        engine: engineBaseUrl(),
        busy: payload.busy ?? false,
        autopilot: payload.autopilot ?? false,
        job: payload.job ?? null,
        next_run_at: payload.next_run_at ?? null,
      });
    } catch (error) {
      return NextResponse.json({
        running: false,
        engine: engineBaseUrl(),
        error: error instanceof Error ? error.message : "Remote engine unreachable",
      });
    }
  }

  const engineDir = await resolveEngineDir();
  if (!engineDir) {
    return NextResponse.json({ running: false, engine: null });
  }
  const lock = await readLock(engineDir);
  if (!lock) {
    return NextResponse.json({ running: false, engine: engineDir });
  }
  const age = Date.now() - new Date(lock.startedAt).getTime();
  return NextResponse.json({
    running: age < LOCK_STALE_MS,
    startedAt: lock.startedAt,
    niche: lock.niche,
    engine: engineDir,
  });
}

export async function POST(request: Request) {
  if (hasRemoteEngine()) {
    let niche: string | null = null;
    try {
      const body = (await request.json()) as { niche?: unknown };
      niche = cleanNiche(body?.niche);
    } catch {
      niche = null;
    }
    try {
      const response = await fetch(engineApiUrl("/scout"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ background: true }),
        cache: "no-store",
        signal: AbortSignal.timeout(15000),
      });
      const payload = (await response.json().catch(() => ({}))) as Record<string, unknown>;
      if (!response.ok) {
        return NextResponse.json(
          { error: String(payload.error ?? `Engine returned ${response.status}`) },
          { status: response.status },
        );
      }
      return NextResponse.json({
        started: true,
        remote: true,
        engine: engineBaseUrl(),
        niche,
        status: payload.status ?? "ok",
        count: Number(payload.count ?? 0),
      });
    } catch (error) {
      return NextResponse.json(
        {
          error: `Remote engine unreachable: ${error instanceof Error ? error.message : "unknown error"}`,
        },
        { status: 503 },
      );
    }
  }

  const engineDir = await resolveEngineDir();
  if (!engineDir) {
    return NextResponse.json(
      { error: "Could not locate engine/scout.py. Set KLIPR_ENGINE_DIR." },
      { status: 503 },
    );
  }

  let niche: string | null = null;
  try {
    const body = (await request.json()) as { niche?: unknown };
    niche = cleanNiche(body?.niche);
  } catch {
    niche = null;
  }

  const existing = await readLock(engineDir);
  if (existing) {
    const age = Date.now() - new Date(existing.startedAt).getTime();
    if (age < LOCK_STALE_MS) {
      return NextResponse.json(
        {
          error: `Scout is already running${existing.niche ? ` for “${existing.niche}”` : ""}. Give it a minute.`,
          running: true,
          startedAt: existing.startedAt,
        },
        { status: 409 },
      );
    }
  }

  const python = resolvePython(engineDir);
  const workDir = path.join(engineDir, ".work");
  const lockPath = path.join(workDir, "scout.lock");
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const logPath = path.join(workDir, `scout-${stamp}.log`);

  try {
    await mkdir(workDir, { recursive: true });
    const args = [path.join(engineDir, "scout.py"), "--once"];
    if (niche) args.push("--niche", niche);

    // Claim the lock before spawning so a very fast Python exit cannot race
    // ahead of the parent write and leave a stale lock behind for 12 minutes.
    const startedAt = new Date().toISOString();
    await writeFile(
      lockPath,
      JSON.stringify({ startedAt, niche, pid: 0 } satisfies ScoutLock, null, 2),
      "utf8",
    );

    const logHandle = openSync(logPath, "a");
    let child;
    try {
      child = spawn(python, args, {
        cwd: engineDir,
        detached: true,
        windowsHide: true,
        stdio: ["ignore", logHandle, logHandle],
        env: {
          ...process.env,
          PYTHONIOENCODING: "utf-8",
          KLIPR_SCOUT_LOCK: lockPath,
        },
      });
    } finally {
      closeSync(logHandle);
    }
    child.unref();

    await writeFile(
      lockPath,
      JSON.stringify(
        { startedAt, niche, pid: child.pid ?? 0 } satisfies ScoutLock,
        null,
        2,
      ),
      "utf8",
    );

    return NextResponse.json({
      started: true,
      niche,
      pid: child.pid ?? null,
      log: path.relative(engineDir, logPath),
    });
  } catch (error) {
    await rm(lockPath, { force: true }).catch(() => undefined);
    console.error("[klipr:scout] failed to start", error);
    return NextResponse.json(
      {
        error:
          error instanceof Error
            ? `Could not start the scout: ${error.message}`
            : "Could not start the scout.",
      },
      { status: 500 },
    );
  }
}
