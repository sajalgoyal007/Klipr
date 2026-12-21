"use client";

import { useEffect, useState } from "react";
import { Activity, ArrowUpRight, Film, Play, Radio, ShieldCheck, Sparkles, Youtube } from "lucide-react";
import type { Snapshot } from "@/lib/types";
import { AuroraStageBackground, KineticCounter, MagneticActionButton, Tilt3DCard } from "./studio-motion";

interface Heartbeat {
  running?: boolean;
  busy?: boolean;
  stage?: string;
  job?: { stage?: string };
  pipeline?: string;
  v2_auto_publish?: boolean;
  next_run_at?: number | null;
}

/** Compact, studio-first control deck. No billboard hero, no duplicate publish controls. */
export function StudioControlDeck({ snapshot, busy, settingsBusy, onProduce, onCycle, onAutoPublish, onSyncViews }: {
  snapshot: Snapshot; busy: boolean; settingsBusy: boolean;
  onProduce: () => void; onCycle: () => void; onAutoPublish: (value: boolean) => void;
  onSyncViews: () => void;
}) {
  const [health, setHealth] = useState<Heartbeat | null>(null);
  const [checkedAt, setCheckedAt] = useState<string>("");
  useEffect(() => {
    let disposed = false;
    const controller = new AbortController();
    async function poll() {
      try {
        const response = await fetch("https://klipr-engine.onrender.com/health", { cache: "no-store", signal: controller.signal });
        if (!response.ok) throw new Error("Heartbeat failed");
        const data = await response.json() as Heartbeat;
        if (!disposed) { setHealth(data); setCheckedAt(new Date().toLocaleTimeString()); }
      } catch { if (!disposed) setHealth({ running: false }); }
    }
    void poll();
    const timer = setInterval(() => void poll(), 15000);
    return () => { disposed = true; controller.abort(); clearInterval(timer); };
  }, []);
  const queued = snapshot.ideas.filter(i => i.status === "queued").length;
  const latest = snapshot.drafts.find(d => d.video_url && d.status !== "rejected");
  const logs = snapshot.controllerLogs ?? [];
  const rssLog = logs.find(log => {
    const checks = log.checks as Record<string, unknown> | null;
    return Boolean(checks && typeof checks === "object" && "v2_rss_checkpoint" in checks);
  });
  const checkpoint = (rssLog?.checks as Record<string, { stage?: string; rss_mb?: number }> | undefined)?.v2_rss_checkpoint;
  const stage = health?.job?.stage ?? health?.stage ?? "idle";
  const ready = health?.running !== false && !health?.busy;
  const heartbeatLabel = health === null ? "Connecting" : !ready ? stage.replaceAll("_", " ") : "Render Ready";
  const syncedAt = snapshot.drafts.find(d => d.stats_synced_at)?.stats_synced_at;
  return (
    <section className="studio-overview" aria-label="Autonomous Shorts Studio control deck">
      <div className="control-deck">
        <AuroraStageBackground />
        <div className="deck-topbar">
          <div className="deck-brand"><span className="deck-mark"><Play size={13} fill="currentColor" /></span><strong>klipr.</strong><small>Studio</small></div>
          <div className="deck-pills">
            <span className={ready ? "deck-pill ok" : "deck-pill warn"}><Activity size={12} /> {heartbeatLabel}{checkpoint?.rss_mb ? <em>{checkpoint.rss_mb} MB</em> : null}</span>
            <span className={snapshot.settings.youtube_connected ? "deck-pill ok" : "deck-pill warn"}><Youtube size={12} /> {snapshot.settings.youtube_connected ? "YouTube connected" : "YouTube offline"}</span>
            <button type="button" className="deck-pill action" onClick={onSyncViews}><Radio size={12} /> Sync Views{syncedAt ? <em>{new Date(syncedAt).toLocaleTimeString()}</em> : null}</button>
          </div>
          <MagneticActionButton onClick={onProduce} disabled={busy || Boolean(health?.busy)}><Play size={14} /> Produce Now</MagneticActionButton>
        </div>
        <div className="deck-grid">
          <Tilt3DCard className="deck-card deck-primary">
            <span className="deck-eyebrow"><Sparkles size={13} /> Cinematic Story V2</span>
            <h1>Autonomous Shorts Studio</h1>
            <p>Queued stories become grounded 720p · 24fps Shorts with FLUX.2 Klein plates, Gemini 3.8 Hindi TTS and FFmpeg captions.</p>
            <div className="deck-badges"><span>720p · 24fps</span><span>cinematic_story_v2</span><span>FLUX.2 Klein 4B · Gemini 3.8 TTS · FFmpeg</span><span>{queued} sources queued</span></div>
            <div className="deck-actions"><MagneticActionButton onClick={onProduce} disabled={busy || Boolean(health?.busy)}><Play size={14} /> Produce Now</MagneticActionButton><button type="button" className="deck-secondary" onClick={onCycle} disabled={busy || Boolean(health?.busy)}>Run Cycle <ArrowUpRight size={13} /></button></div>
          </Tilt3DCard>
          <Tilt3DCard className="deck-card deck-stats">
            <span className="deck-eyebrow"><Film size={13} /> Screening Room</span>
            <strong><KineticCounter value={snapshot.drafts.filter(d => d.status !== "rejected").length} /><em>drafts</em></strong>
            {latest?.video_url ? <video src={latest.video_url} controls playsInline preload="metadata" className="h-full w-full object-cover" aria-label={`Preview ${latest.title}`} /> : <div className="deck-empty"><Film size={26} /><span>First render pending</span></div>}
            <small>{latest?.title ?? "No review draft yet"}</small>
          </Tilt3DCard>
          <Tilt3DCard className="deck-card deck-publish">
            <span className="deck-eyebrow"><ShieldCheck size={13} /> Single publishing control</span>
            <strong>{snapshot.settings.v2_auto_publish ? "Live Auto-Publish ON" : "Review Mode — Auto-Publish OFF"}</strong>
            <label className="deck-switch"><input type="checkbox" checked={snapshot.settings.v2_auto_publish === true} disabled={settingsBusy} onChange={e => onAutoPublish(e.target.checked)} /><i aria-hidden="true" /><span>{snapshot.settings.v2_auto_publish ? "V2 drafts publish automatically" : "V2 drafts stay in review until you approve"}</span></label>
            <small>{checkedAt ? `Heartbeat ${checkedAt}` : "Connecting to engine"}{checkpoint ? ` · ${checkpoint.stage} ${checkpoint.rss_mb ?? "?"} MB` : ""}</small>
          </Tilt3DCard>
        </div>
      </div>
    </section>
  );
}
