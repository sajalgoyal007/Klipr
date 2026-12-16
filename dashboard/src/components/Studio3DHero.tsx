"use client";

import { useEffect, useState } from "react";
import { Activity, ArrowUpRight, Film, Play, Radio, WandSparkles } from "lucide-react";
import type { Snapshot } from "@/lib/types";
import { AuroraStageBackground, KineticCounter, MagneticActionButton, Tilt3DCard } from "./studio-motion";

interface Heartbeat { running: boolean; busy?: boolean; job?: { stage?: string; result?: { status?: string } }; next_run_at?: number | null }
const steps = ["Scouting", "Scripting", "2.5D / 3D Render", "Auto-Publishing"];
const stageIndex: Record<string, number> = { scouting: 0, scripting: 1, rendering: 2, quality_check: 2, storing: 2, publishing: 3 };

export function Studio3DHero({ snapshot, busy, onProduce, onCycle, onAutoPublish, settingsBusy }: {
  snapshot: Snapshot; busy: boolean; settingsBusy: boolean;
  onProduce: () => void; onCycle: () => void; onAutoPublish: (value: boolean) => void;
}) {
  const [health, setHealth] = useState<Heartbeat | null>(null);
  const [checkedAt, setCheckedAt] = useState<string>("");
  useEffect(() => {
    let disposed = false;
    const controller = new AbortController();
    async function poll() {
      try {
        const response = await fetch("/api/scout", { cache: "no-store", signal: controller.signal });
        if (!response.ok) throw new Error("Heartbeat failed");
        const data = await response.json();
        if (!disposed) { setHealth(data); setCheckedAt(new Date().toLocaleTimeString()); }
      } catch { if (!disposed) setHealth({ running: false }); }
    }
    void poll();
    const timer = setInterval(() => void poll(), 15000);
    return () => { disposed = true; controller.abort(); clearInterval(timer); };
  }, []);
  const today = snapshot.drafts.filter(d => d.status !== "rejected" && d.created_at.slice(0, 10) === snapshot.serverTime.slice(0, 10)).length;
  const quota = snapshot.settings.daily_limit;
  const latest = snapshot.drafts.find(d => d.video_url && d.status !== "rejected");
  const queued = snapshot.ideas.filter(i => i.status === "queued");
  const stage = health?.job?.stage ?? "idle";
  const active = health?.busy ? stageIndex[stage] ?? -1 : -1;
  const status = health === null ? "Connecting to engine" : !health.running ? "Engine unreachable" : health.busy ? stage.replaceAll("_", " ") : stage === "timed_out" ? "Watchdog recovered stale job" : "Engine ready";
  return <section className="studio-overview" aria-label="Autonomous studio">
    <div className="studio-hero">
      <AuroraStageBackground />
      <div className="studio-copy">
        <div className="studio-edition"><span className="edition-mark" /> Your autonomous Hindi studio</div>
        <h1>Stories<br />in motion.</h1>
        <p>From a spark on the internet to a Short worth watching. Research, write, render, publish. Your studio keeps rolling.</p>
        <div className="studio-actions">
          <MagneticActionButton onClick={onProduce} disabled={busy || health?.busy}><Play size={16} /> Produce Now</MagneticActionButton>
          <MagneticActionButton className="secondary" onClick={onCycle} disabled={busy || health?.busy}>Run Autopilot Cycle <ArrowUpRight size={16} /></MagneticActionButton>
        </div>
        <div className="hero-caption"><span>Hindi voices. Dimensional stories.</span><span>9:16 / 1080p</span></div>
      </div>
      <div className="reel-stage">
        <div className="camera-orbit orbit-one" aria-hidden="true" /><div className="camera-orbit orbit-two" aria-hidden="true" />
        <Tilt3DCard className="spatial-rig">
          <div className="source-reel"><Radio size={24} /><span>Discovery</span><strong>{queued[0]?.title ?? "अगली कहानी की तलाश"}</strong><div className="reel-lines" /><small>YouTube · News · Reddit</small></div>
          <div className="script-reel"><WandSparkles size={24} /><span>The story takes shape</span><strong>हर कहानी में<br />एक नया मोड़।</strong><div className="script-wave" aria-hidden="true">▂▅▃▇▅▂▆▃▅▇▃</div><small>Hindi narration / word-timed captions</small></div>
          <div className="film-reel">
            <div className="phone-speaker" />
            {latest?.video_url ? <video src={latest.video_url} controls playsInline preload="metadata" aria-label={`Preview ${latest.title}`} /> : <div className="reel-placeholder"><Film size={38} /><strong>कहानी<br />अभी बाकी है।</strong><span>Your next Short appears here</span></div>}
            <div className="reel-footnote">{latest ? latest.title : "The screening room"}</div>
          </div>
        </Tilt3DCard>
        <div className="stage-tag"><span className="stage-dot" /> {latest ? "Latest studio render" : "Ready for your first render"}</div>
      </div>
      <ol className="pipeline-track" aria-label="Live production pipeline">{steps.map((label, index) => <li key={label} className={active === index ? "is-active" : ""} aria-current={active === index ? "step" : undefined}><span>{String(index + 1).padStart(2, "0")}</span><strong>{label}</strong><i /></li>)}</ol>
    </div>
    <div className="studio-telemetry">
      <Tilt3DCard className="telemetry-tile quota-tile"><span>Videos today <small>UTC</small></span><strong><KineticCounter value={today} /><em>/ {quota}</em></strong><div className="quota-ticks" aria-label={`${today} of ${quota} videos today`}>{Array.from({ length: quota }, (_, i) => <i key={i} className={i < today ? "filled" : ""} />)}</div><small>Daily target: 7–8 videos</small></Tilt3DCard>
      <Tilt3DCard className="telemetry-tile"><span>Stories in the queue</span><strong><KineticCounter value={queued.length} /><Radio size={24} /></strong><small>Ranked by story potential</small></Tilt3DCard>
      <Tilt3DCard className="telemetry-tile heartbeat-tile"><span><Activity size={15} /> Render heartbeat</span><strong className="health-label">{status}</strong><small>{checkedAt ? `Checked ${checkedAt}` : "Waiting for the first heartbeat"}</small></Tilt3DCard>
      <div className="telemetry-tile publish-tile"><span>Publishing control</span><label className="publish-switch"><span>Auto-Publish<br />Without Permission</span><input type="checkbox" checked={snapshot.settings.auto_publish} disabled={settingsBusy} onChange={e => onAutoPublish(e.target.checked)} /><i aria-hidden="true" /></label><small>{snapshot.settings.youtube_connected ? "YouTube connected" : "Connect YouTube in Connections to publish"}</small></div>
    </div>
  </section>;
}
