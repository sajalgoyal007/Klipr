import type { Metadata } from "next";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: "Klipr — Autonomous Shorts Studio",
  description:
    "Klipr scouts viral Shorts, writes high-retention scripts, renders captioned 9:16 videos, and publishes them on autopilot. Built entirely on free tools.",
  icons: {
    icon: "/favicon.svg",
  },
  openGraph: {
    title: "Klipr — Autonomous Shorts Studio",
    description: "Scout. Remix. Render. Publish. A zero-cost YouTube Shorts engine.",
    type: "website",
  },
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className="dark">
      <head>
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="anonymous" />
        <link
          href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800;900&display=swap"
          rel="stylesheet"
        />
      </head>
      <body className="min-h-screen overflow-x-hidden">
        <div className="pointer-events-none fixed inset-0 -z-20 bg-[#07080a]" />
        <div className="pointer-events-none fixed inset-0 -z-10 bg-[radial-gradient(ellipse_70%_50%_at_18%_-10%,rgba(200,255,63,0.11),transparent_60%),radial-gradient(ellipse_55%_45%_at_100%_0%,rgba(98,182,255,0.07),transparent_60%)]" />
        <div className="app-grid pointer-events-none fixed inset-0 -z-10" />
        {children}
      </body>
    </html>
  );
}
