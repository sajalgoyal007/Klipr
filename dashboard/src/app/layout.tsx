import type { Metadata } from "next";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: "Klipr — Autonomous Shorts Studio",
  description:
    "Klipr scouts viral Shorts, writes high-retention scripts, renders captioned Shorts, and keeps review-only V2 drafts ready for approval.",
  icons: {
    icon: "/favicon.svg",
  },
  openGraph: {
    title: "Klipr — Autonomous Shorts Studio",
    description: "Scout. Remix. Render. Publish. A cinematic_story_v2 Shorts studio.",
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
          href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Noto+Sans+Devanagari:wght@400;500;600;700&display=swap"
          rel="stylesheet"
        />
      </head>
      <body className="min-h-screen overflow-x-hidden bg-[#0A0A0B] text-white antialiased">
        {children}
      </body>
    </html>
  );
}
