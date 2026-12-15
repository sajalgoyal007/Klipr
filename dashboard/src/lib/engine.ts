/** Shared remote-engine URL helper for Vercel-hosted dashboards. */

const DEFAULT_ENGINE_URL = "http://127.0.0.1:8001";

export function engineBaseUrl(): string {
  const configured = (process.env.NEXT_PUBLIC_ENGINE_URL ?? "").trim();
  return (configured || DEFAULT_ENGINE_URL).replace(/\/+$/, "");
}

export function hasRemoteEngine(): boolean {
  return Boolean((process.env.NEXT_PUBLIC_ENGINE_URL ?? "").trim());
}

export function engineApiUrl(path: string): string {
  const suffix = path.startsWith("/") ? path : `/${path}`;
  return `${engineBaseUrl()}${suffix}`;
}
