"use client";

import { useEffect, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from "react";

function usePointerSpring(magnetic = false) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    const fine = matchMedia("(pointer: fine)");
    let x = 0, y = 0, vx = 0, vy = 0, tx = 0, ty = 0, frame = 0, previous = 0;
    const tick = (now: number) => {
      const dt = Math.min((now - previous) / 1000 || 0.016, 0.032);
      previous = now;
      vx += ((tx - x) * 150 - vx * 20) * dt;
      vy += ((ty - y) * 150 - vy * 20) * dt;
      x += vx * dt; y += vy * dt;
      node.style.transform = magnetic ? `translate3d(${x}px,${y}px,0)` : `perspective(1200px) rotateX(${-y}deg) rotateY(${x}deg)`;
      if (Math.abs(tx - x) + Math.abs(ty - y) + Math.abs(vx) + Math.abs(vy) > 0.01) frame = requestAnimationFrame(tick);
      else frame = 0;
    };
    const start = () => { if (!frame) { previous = performance.now(); frame = requestAnimationFrame(tick); } };
    const leave = () => { tx = ty = 0; start(); };
    const move = (event: PointerEvent) => {
      if (motion.matches || !fine.matches) return;
      if ((event.target as HTMLElement).closest("video,input,select,textarea")) { leave(); return; }
      const box = node.getBoundingClientRect();
      const px = (event.clientX - box.left) / box.width;
      const py = (event.clientY - box.top) / box.height;
      tx = (px - 0.5) * 10; ty = (py - 0.5) * 10;
      node.style.setProperty("--spot-x", `${px * 100}%`);
      node.style.setProperty("--spot-y", `${py * 100}%`);
      start();
    };
    const reset = () => { cancelAnimationFrame(frame); frame = 0; tx = ty = x = y = vx = vy = 0; node.style.transform = "none"; };
    node.addEventListener("pointermove", move);
    node.addEventListener("pointerleave", leave);
    motion.addEventListener("change", reset);
    return () => { reset(); node.removeEventListener("pointermove", move); node.removeEventListener("pointerleave", leave); motion.removeEventListener("change", reset); };
  }, [magnetic]);
  return ref;
}

export function Tilt3DCard({ children, className = "" }: { children: ReactNode; className?: string }) {
  const ref = usePointerSpring();
  return <div ref={ref} className={`tilt-card ${className}`}>{children}</div>;
}

export function MagneticActionButton({ children, className = "", ...props }: ButtonHTMLAttributes<HTMLButtonElement>) {
  const ref = usePointerSpring(true);
  return <div ref={ref} className="magnetic-wrap"><button type="button" className={`studio-action ${className}`} {...props}>{children}</button></div>;
}

export function KineticCounter({ value }: { value: number }) {
  const [display, setDisplay] = useState(value);
  const last = useRef(value);
  useEffect(() => {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) { setDisplay(value); last.current = value; return; }
    const from = last.current;
    const start = performance.now();
    let frame: number;
    const tick = (now: number) => {
      const p = Math.min(1, (now - start) / 650);
      const next = Math.round(from + (value - from) * (1 - Math.pow(1 - p, 3)));
      setDisplay(next); last.current = next;
      if (p < 1) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return <span className="kinetic-counter" aria-label={value.toLocaleString()}><span aria-hidden="true">{display.toLocaleString()}</span></span>;
}

export function AuroraStageBackground() {
  return <div className="aurora-stage" aria-hidden="true"><div className="aurora-light" /><div className="aurora-grid" /></div>;
}
