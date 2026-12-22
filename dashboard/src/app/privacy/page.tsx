export const metadata = {
  title: "Privacy — Klipr",
  description: "Klipr privacy policy for YouTube Data API usage.",
};

export default function PrivacyPage() {
  return (
    <main className="min-h-screen bg-[#0A0A0B] px-6 py-16 text-white">
      <div className="mx-auto max-w-3xl">
        <p className="text-[11px] font-medium uppercase tracking-[0.18em] text-white/35">Klipr</p>
        <h1 className="mt-3 text-3xl font-semibold tracking-tight text-white">Privacy Policy</h1>
        <p className="mt-4 max-w-2xl text-[14px] leading-7 text-white/55">
          Klipr is a private creator tool used by its owner to research ideas, render short-form videos, and
          manage uploads to the owner&apos;s own YouTube channel.
        </p>

        <div className="mt-10 space-y-8 text-[14px] leading-7 text-white/58">
          <section className="border-t border-white/[0.07] pt-6">
            <h2 className="text-[15px] font-semibold text-white/88">YouTube Data API</h2>
            <p className="mt-2">
              When the owner connects YouTube, Klipr requests YouTube Data API access only to read channel
              information/statistics and upload or manage videos on the owner&apos;s own channel. Klipr does not sell
              YouTube data and does not use it for advertising.
            </p>
          </section>
          <section className="border-t border-white/[0.07] pt-6">
            <h2 className="text-[15px] font-semibold text-white/88">Stored data</h2>
            <p className="mt-2">
              Klipr stores configuration, drafts, and OAuth credentials needed to operate the owner&apos;s studio.
              Access is limited to the owner&apos;s deployment.
            </p>
          </section>
          <section className="border-t border-white/[0.07] pt-6">
            <h2 className="text-[15px] font-semibold text-white/88">Contact</h2>
            <p className="mt-2">For privacy questions, contact the Klipr workspace owner.</p>
          </section>
        </div>
      </div>
    </main>
  );
}
