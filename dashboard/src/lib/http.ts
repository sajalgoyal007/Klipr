export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

type ApiFetchInit = RequestInit & {
  /** Override the default client timeout (ms). */
  timeoutMs?: number;
  /** Override the timeout error message shown to the user. */
  timeoutMessage?: string;
};

function timeoutMessageFor(url: string): string {
  // /api/dashboard reads Supabase; engine wake-ups are handled server-side with a
  // short timeout so they should not block this route. Keep the message explicit.
  if (url.includes("/api/dashboard")) {
    return "Dashboard data took too long to load. Supabase may be slow right now — try Refresh in a moment. (If you just triggered the engine, give it a minute to wake up and retry.)";
  }
  if (url.includes("/api/autopilot") || url.includes("/api/produce") || url.includes("/api/scout")) {
    return "The engine took too long to respond. It may be waking up on Render — wait a moment and try again.";
  }
  return "The request took too long to respond. Please try again in a moment.";
}

export async function apiFetch<T>(url: string, init?: ApiFetchInit): Promise<T> {
  // Let the browser set the multipart boundary for FormData uploads; a manual
  // application/json header would corrupt the body.
  const isForm = typeof FormData !== "undefined" && init?.body instanceof FormData;
  const controller = new AbortController();
  const timeoutMs = Number(init?.timeoutMs ?? process.env.NEXT_PUBLIC_API_TIMEOUT_MS ?? 15000);
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const outerSignal = init?.signal;
  const onAbort = () => controller.abort();
  if (outerSignal) {
    if (outerSignal.aborted) controller.abort();
    else outerSignal.addEventListener("abort", onAbort, { once: true });
  }

  let response: Response;
  try {
    const { timeoutMs: _timeoutMs, timeoutMessage: _timeoutMessage, ...fetchInit } = init ?? {};
    response = await fetch(url, {
      ...fetchInit,
      cache: "no-store",
      signal: controller.signal,
      headers: {
        ...(isForm ? {} : { "Content-Type": "application/json" }),
        ...(init?.headers ?? {}),
      },
    });
  } catch (error) {
    if (error instanceof Error && error.name === "AbortError") {
      throw new ApiError(init?.timeoutMessage ?? timeoutMessageFor(url), 408);
    }
    throw new ApiError(
      error instanceof Error ? error.message : "Network request failed. Check your connection.",
      0,
    );
  } finally {
    clearTimeout(timer);
    outerSignal?.removeEventListener("abort", onAbort);
  }

  const text = await response.text();
  let payload: unknown = {};
  try {
    payload = text ? (JSON.parse(text) as unknown) : {};
  } catch {
    payload = {};
  }

  if (!response.ok) {
    const message =
      payload && typeof payload === "object" && "error" in payload
        ? String((payload as { error: unknown }).error)
        : `Request failed (${response.status})`;
    throw new ApiError(message, response.status);
  }

  return payload as T;
}
