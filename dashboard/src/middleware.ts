import { NextResponse, type NextRequest } from "next/server";

/**
 * Optional HTTP Basic auth for the dashboard and all private /api routes.
 * Enable by setting DASHBOARD_USER + DASHBOARD_PASSWORD. The OAuth callback and
 * cron endpoint are excluded because they are invoked by Google / a scheduler.
 */
export function middleware(request: NextRequest) {
  const user = process.env.DASHBOARD_USER;
  const password = process.env.DASHBOARD_PASSWORD;
  if (!user || !password) return NextResponse.next();

  const header = request.headers.get("authorization") ?? "";
  if (header.startsWith("Basic ")) {
    try {
      const decoded = atob(header.slice(6));
      const separator = decoded.indexOf(":");
      const suppliedUser = decoded.slice(0, separator);
      const suppliedPassword = decoded.slice(separator + 1);
      if (suppliedUser === user && suppliedPassword === password) {
        return NextResponse.next();
      }
    } catch {
      // fall through to challenge
    }
  }

  return new NextResponse("Authentication required", {
    status: 401,
    headers: { "WWW-Authenticate": 'Basic realm="Klipr", charset="UTF-8"' },
  });
}

export const config = {
  matcher: [
    /*
     * Protect everything except:
     *  - Next internals and static assets
     *  - the Google OAuth callback (Google cannot send your Basic credentials)
     *  - /api/cron/* (protected by CRON_SECRET instead)
     */
    "/((?!_next/static|_next/image|favicon.ico|api/auth/youtube/callback|api/cron/).*)",
  ],
};
