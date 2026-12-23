"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { motion, useMotionValue, useSpring, animate } from "framer-motion";

type Mode = "drop" | "roam";

interface Props {
  enabled: boolean;
}

const BODY_W = 48;
const BODY_H = 44;

function usePrefersReducedMotion() {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const onChange = () => setReduced(mq.matches);
    onChange();
    mq.addEventListener?.("change", onChange);
    return () => mq.removeEventListener?.("change", onChange);
  }, []);
  return reduced;
}

export function StudioSpider({ enabled }: Props) {
  const reduced = usePrefersReducedMotion();
  const [mounted, setMounted] = useState(false);
  const [mode, setMode] = useState<Mode>("drop");
  const [blink, setBlink] = useState(false);
  const [anchorX, setAnchorX] = useState(120);
  const [threadLen, setThreadLen] = useState(0);
  const [scared, setScared] = useState(false);
  const [vw, setVw] = useState(1200);

  const x = useMotionValue(120);
  const y = useMotionValue(-90);
  const rot = useMotionValue(0);
  const scale = useMotionValue(1);
  const xs = useSpring(x, { stiffness: 55, damping: 18, mass: 0.9 });
  const ys = useSpring(y, { stiffness: 55, damping: 18, mass: 0.9 });
  const rs = useSpring(rot, { stiffness: 80, damping: 16 });

  // Eye tracking
  const pupilX = useMotionValue(0);
  const pupilY = useMotionValue(0);
  const pupilXS = useSpring(pupilX, { stiffness: 120, damping: 14 });
  const pupilYS = useSpring(pupilY, { stiffness: 120, damping: 14 });

  const timers = useRef<number[]>([]);
  const clearTimers = () => {
    timers.current.forEach((t) => window.clearTimeout(t));
    timers.current = [];
  };
  const later = (fn: () => void, ms: number) => {
    const t = window.setTimeout(fn, ms);
    timers.current.push(t);
    return t;
  };

  useEffect(() => {
    setMounted(true);
  }, []);

  useEffect(() => {
    if (!mounted) return;
    const onResize = () => {
      setVw(window.innerWidth);
    };
    onResize();
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [mounted]);

  // Mouse tracking for eyes / proximity
  useEffect(() => {
    if (!mounted) return;
    const onMove = (e: PointerEvent) => {
      const cx = x.get() + BODY_W / 2;
      const cy = y.get() + BODY_H / 2;
      const dx = e.clientX - cx;
      const dy = e.clientY - cy;
      const dist = Math.hypot(dx, dy) || 1;
      const max = 3.2;
      pupilX.set((dx / dist) * Math.min(max, dist / 60));
      pupilY.set((dy / dist) * Math.min(max, dist / 60));

      // proximity reaction
      if (dist < 90 && enabled && !reduced) {
        setScared(true);
        setBlink(true);
        window.setTimeout(() => setBlink(false), 120);
        window.setTimeout(() => setScared(false), 500);
      }
    };
    window.addEventListener("pointermove", onMove);
    return () => window.removeEventListener("pointermove", onMove);
  }, [mounted, enabled, reduced, x, y, pupilX, pupilY]);

  // Blink loop
  useEffect(() => {
    if (!mounted || !enabled) return;
    let alive = true;
    const loop = () => {
      if (!alive) return;
      const delay = 4000 + Math.random() * 3000;
      later(() => {
        if (!alive) return;
        setBlink(true);
        later(() => setBlink(false), 140);
        loop();
      }, delay);
    };
    loop();
    return () => {
      alive = false;
      clearTimers();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mounted, enabled]);

  const pickEdgeTarget = useCallback(() => {
    const margin = 24;
    const w = window.innerWidth;
    const h = window.innerHeight;
    const edges = ["top", "bottom", "left", "right"] as const;
    const edge = edges[Math.floor(Math.random() * edges.length)];
    let nx = margin;
    let ny = margin;
    let nr = 0;
    if (edge === "top") {
      nx = margin + Math.random() * (w - margin * 2 - BODY_W);
      ny = 10 + Math.random() * 24;
      nr = 180;
    }
    if (edge === "bottom") {
      nx = margin + Math.random() * (w - margin * 2 - BODY_W);
      ny = h - BODY_H - 18 - Math.random() * 30;
      nr = 0;
    }
    if (edge === "left") {
      nx = 8 + Math.random() * 18;
      ny = margin + Math.random() * (h - margin * 2 - BODY_H);
      nr = 90;
    }
    if (edge === "right") {
      nx = w - BODY_W - 8 - Math.random() * 18;
      ny = margin + Math.random() * (h - margin * 2 - BODY_H);
      nr = -90;
    }
    return { nx, ny, nr, edge };
  }, []);

  // Roaming behavior
  useEffect(() => {
    if (!mounted || !enabled) return;
    if (reduced) {
      // perched quietly in a corner
      setMode("roam");
      x.set(Math.max(16, window.innerWidth - BODY_W - 22));
      y.set(14);
      rot.set(180);
      setThreadLen(0);
      return;
    }

    let cancelled = false;
    clearTimers();

    const runDrop = () => {
      if (cancelled) return;
      setMode("drop");
      const w = window.innerWidth;
      const h = window.innerHeight;
      // pick a calm spot away from center
      const leftZone = 60 + Math.random() * Math.max(80, w * 0.22);
      const rightZone = w - BODY_W - 60 - Math.random() * Math.max(80, w * 0.22);
      const ax = Math.random() > 0.5 ? leftZone : rightZone;
      const dropY = 90 + Math.random() * Math.min(220, h * 0.28);
      setAnchorX(ax);
      x.set(ax);
      y.set(-80);
      rot.set(0);
      animate(y, dropY, { duration: 1.8, ease: [0.22, 1, 0.36, 1] });
      animate(x, ax, { duration: 0.4 });
      setThreadLen(dropY);
      // keep thread length in sync during drop
      const sync = window.setInterval(() => {
        setThreadLen(Math.max(0, y.get()));
      }, 40);
      timers.current.push(sync as unknown as number);

      // gentle swing
      later(() => {
        if (cancelled) return;
        const swing = 10 + Math.random() * 10;
        animate(x, [ax - swing, ax + swing, ax - swing * 0.6, ax + swing * 0.5, ax], {
          duration: 4.8,
          ease: "easeInOut",
        });
        animate(rot, [-4, 4, -3, 2, 0], { duration: 4.8, ease: "easeInOut" });
      }, 1600);

      // reel up then roam
      later(() => {
        if (cancelled) return;
        animate(y, -90, { duration: 1.4, ease: [0.4, 0, 0.8, 0.2] });
        animate(x, ax, { duration: 1.2 });
      }, 6800);
      later(() => {
        if (!cancelled) runRoam();
      }, 8400);
    };

    const runRoam = () => {
      if (cancelled) return;
      setMode("roam");
      setThreadLen(0);
      const crawl = (steps: number) => {
        if (cancelled || steps <= 0) {
          if (!cancelled) runDrop();
          return;
        }
        const { nx, ny, nr, edge } = pickEdgeTarget();
        const curX = x.get();
        void curX; // facing is implied by rotation/motion
        const dist = Math.hypot(nx - curX, ny - y.get());
        const dur = Math.max(2.2, Math.min(5.5, dist / 90));
        animate(x, nx, { duration: dur, ease: "easeInOut" });
        animate(y, ny, { duration: dur, ease: "easeInOut" });
        animate(rot, nr, { duration: 0.6, ease: "easeOut" });
        // pause at destination
        later(() => {
          if (cancelled) return;
          // little look around
          animate(rot, [nr, nr + (edge === "top" ? 10 : -10), nr], { duration: 1.2, ease: "easeInOut" });
          later(() => crawl(steps - 1), 1400 + Math.random() * 1200);
        }, dur * 1000);
      };
      crawl(2 + Math.floor(Math.random() * 2));
    };

    // start
    runDrop();
    return () => {
      cancelled = true;
      clearTimers();
    };
  }, [mounted, enabled, reduced, pickEdgeTarget, x, y, rot]);

  // proximity scoot (small playful reaction)
  useEffect(() => {
    if (!scared || reduced || !enabled) return;
    if (mode === "drop") {
      const cur = x.get();
      const nudge = cur > vw / 2 ? -26 : 26;
      animate(x, cur + nudge, { duration: 0.35, ease: "easeOut" });
    } else {
      const curY = y.get();
      animate(scale, [1, 1.08, 1], { duration: 0.35 });
      animate(y, [curY, curY - 6, curY], { duration: 0.35 });
    }
  }, [scared, reduced, enabled, mode, x, y, scale, vw]);

  if (!mounted || !enabled) return null;

  const showThread = mode === "drop" && threadLen > 0;

  return (
    <div
      className="pointer-events-none fixed inset-0 z-40 overflow-hidden"
      aria-hidden="true"
      data-testid="studio-spider"
    >
      {/* silk thread */}
      {showThread ? (
        <svg className="absolute left-0 top-0 h-full w-full" style={{ overflow: "visible" }}>
          <line
            x1={anchorX + BODY_W / 2}
            y1={0}
            x2={anchorX + BODY_W / 2}
            y2={Math.max(0, threadLen + 8)}
            stroke="rgba(255,255,255,0.18)"
            strokeWidth="1"
            strokeDasharray="3 4"
          />
          <circle cx={anchorX + BODY_W / 2} cy={0} r="2" fill="rgba(245,158,11,0.35)" />
        </svg>
      ) : null}

      <motion.div
        data-testid="studio-spider-body"
        style={{ x: xs, y: ys, rotate: rs, scale, width: BODY_W, height: BODY_H, position: "absolute", top: 0, left: 0, transformOrigin: "center center" }}
      >
        <motion.svg
          viewBox="0 0 64 58"
          width="100%"
          height="100%"
          style={{ filter: "drop-shadow(0 0 10px rgba(245,158,11,0.22)) drop-shadow(0 0 18px rgba(20,184,166,0.12))" }}
        >
          <defs>
            <radialGradient id="spiderBodyGrad" cx="35%" cy="30%" r="70%">
              <stop offset="0%" stopColor="#2A2C36" />
              <stop offset="100%" stopColor="#14151C" />
            </radialGradient>
            <radialGradient id="spiderEyeGrad" cx="35%" cy="30%" r="75%">
              <stop offset="0%" stopColor="#FFFFFF" />
              <stop offset="100%" stopColor="#D7F3FF" />
            </radialGradient>
            <filter id="spiderFuzz">
              <feTurbulence type="fractalNoise" baseFrequency="0.9" numOctaves="2" result="noise" />
              <feDisplacementMap in="SourceGraphic" in2="noise" scale="1.2" xChannelSelector="R" yChannelSelector="G" />
            </filter>
          </defs>

          {/* legs (8) */}
          <g stroke="#C9CDD6" strokeWidth="1.5" strokeLinecap="round" fill="none" opacity="0.9">
            {/* left legs */}
            <motion.g
              animate={mode === "roam" && !reduced ? { rotate: [0, -8, 0, 6, 0] } : { rotate: 0 }}
              transition={{ duration: 0.7, repeat: mode === "roam" && !reduced ? Infinity : 0, ease: "easeInOut" }}
              style={{ originX: "32px", originY: "30px" }}
            >
              <path d="M22 24 L10 16 L4 20" />
              <path d="M20 30 L8 28 L2 32" />
              <path d="M20 36 L8 40 L3 46" />
              <path d="M24 42 L14 50 L10 56" />
            </motion.g>
            {/* right legs */}
            <motion.g
              animate={mode === "roam" && !reduced ? { rotate: [0, 8, 0, -6, 0] } : { rotate: 0 }}
              transition={{ duration: 0.7, repeat: mode === "roam" && !reduced ? Infinity : 0, ease: "easeInOut", delay: 0.12 }}
              style={{ originX: "32px", originY: "30px" }}
            >
              <path d="M42 24 L54 16 L60 20" />
              <path d="M44 30 L56 28 L62 32" />
              <path d="M44 36 L56 40 L61 46" />
              <path d="M40 42 L50 50 L54 56" />
            </motion.g>
          </g>

          {/* body */}
          <g filter="url(#spiderFuzz)">
            <ellipse cx="32" cy="34" rx="16" ry="14" fill="url(#spiderBodyGrad)" stroke="rgba(255,255,255,0.22)" strokeWidth="1.1" />
            <ellipse cx="32" cy="20" rx="11" ry="10" fill="url(#spiderBodyGrad)" stroke="rgba(255,255,255,0.2)" strokeWidth="1" />
          </g>
          {/* fuzz bumps */}
          <g fill="#2E3140" opacity="0.7">
            <circle cx="24" cy="30" r="1.2" />
            <circle cx="40" cy="29" r="1.1" />
            <circle cx="32" cy="42" r="1.3" />
            <circle cx="27" cy="38" r="1" />
            <circle cx="38" cy="39" r="1" />
            <circle cx="20" cy="36" r="0.9" />
            <circle cx="44" cy="35" r="0.9" />
          </g>

          {/* cute cheeks glow */}
          <ellipse cx="24" cy="24" rx="3.2" ry="2" fill="rgba(245,158,11,0.10)" />
          <ellipse cx="40" cy="24" rx="3.2" ry="2" fill="rgba(20,184,166,0.10)" />

          {/* eyes */}
          <g>
            {/* left eye */}
            <ellipse cx="26.5" cy="18.5" rx="6.2" ry="6.8" fill="url(#spiderEyeGrad)" stroke="rgba(255,255,255,0.5)" strokeWidth="0.8" />
            <motion.g style={{ x: pupilXS, y: pupilYS }}>
              <circle cx="27.5" cy="19.5" r="3.1" fill="#7DD3FC" />
              <circle cx="28.2" cy="20.2" r="1.7" fill="#111827" />
              <circle cx="29.1" cy="18.6" r="0.7" fill="white" opacity="0.95" />
            </motion.g>
            {/* right eye */}
            <ellipse cx="37.5" cy="18.5" rx="6.2" ry="6.8" fill="url(#spiderEyeGrad)" stroke="rgba(255,255,255,0.5)" strokeWidth="0.8" />
            <motion.g style={{ x: pupilXS, y: pupilYS }}>
              <circle cx="38.5" cy="19.5" r="3.1" fill="#7DD3FC" />
              <circle cx="39.2" cy="20.2" r="1.7" fill="#111827" />
              <circle cx="40.1" cy="18.6" r="0.7" fill="white" opacity="0.95" />
            </motion.g>

            {/* blink lids */}
            <motion.ellipse
              cx="26.5"
              cy="18.5"
              rx="6.5"
              ry="7.2"
              fill="#171920"
              animate={{ scaleY: blink ? 1 : 0.05, opacity: blink ? 1 : 0 }}
              style={{ originX: "26.5px", originY: "18.5px" }}
              transition={{ duration: 0.08 }}
            />
            <motion.ellipse
              cx="37.5"
              cy="18.5"
              rx="6.5"
              ry="7.2"
              fill="#171920"
              animate={{ scaleY: blink ? 1 : 0.05, opacity: blink ? 1 : 0 }}
              style={{ originX: "37.5px", originY: "18.5px" }}
              transition={{ duration: 0.08 }}
            />
          </g>

          {/* little smile */}
          <path d="M29 27 Q32 29.5 35 27" stroke="rgba(255,255,255,0.35)" strokeWidth="0.9" fill="none" strokeLinecap="round" />
        </motion.svg>
      </motion.div>

      <style>{`
        @media (max-width: 640px) {
          [data-testid="studio-spider-body"] { width: 38px !important; height: 35px !important; }
        }
      `}</style>
    </div>
  );
}
