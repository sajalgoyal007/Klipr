export const metadata = {
  title: "Privacy — klipr.",
  description: "Klipr privacy policy for YouTube Data API usage.",
};

export default function PrivacyPage() {
  return (
    <main className="relative min-h-screen overflow-x-hidden bg-[#060608] px-6 py-16 text-white">
      <div aria-hidden className="pointer-events-none fixed inset-0 z-0 overflow-hidden">
        <div
          className="ambient-orb"
          style={{ width: 560, height: 560, top: -220, left: "20%", background: "rgba(245,158,11,0.12)" }}
        />
        <div
          className="ambient-orb"
          style={{ width: 460, height: 460, bottom: -240, right: "10%", background: "rgba(20,184,166,0.09)" }}
        />
      </div>
      <div aria-hidden className="film-grain" />

      <div className="glass relative z-10 mx-auto max-w-3xl rounded-[28px] p-7 sm:p-10">
        <p className="font-mono text-[10px] uppercase tracking-[0.22em] text-solar/80">klipr. · Legal</p>
        <h1 className="mt-3 text-3xl font-semibold tracking-tight text-white">
          Privacy <span className="font-serif-edit font-normal italic text-amber-100/90">Policy</span>
        </h1>
        <p className="mt-4 max-w-2xl text-[14px] leading-7 text-white/58">
          Klipr is a private creator tool used by its owner to research ideas, render short-form videos, and
          manage uploads to the owner&apos;s own YouTube channel.
        </p>

        <div className="mt-10 space-y-8 text-[14px] leading-7 text-white/60">
          <section className="border-t border-white/[0.09] pt-6">
            <h2 className="text-[15px] font-semibold text-white/92">YouTube Data API</h2>
            <p className="mt-2">
              When the owner connects YouTube, Klipr requests YouTube Data API access only to read channel
              information/statistics and upload or manage videos on the owner&apos;s own channel. Klipr does not sell
              YouTube data and does not use it for advertising.
            </p>
          </section>
          <section className="border-t border-white/[0.09] pt-6">
            <h2 className="text-[15px] font-semibold text-white/92">Stored data</h2>
            <p className="mt-2">
              Klipr stores configuration, drafts, and OAuth credentials needed to operate the owner&apos;s studio.
              Access is limited to the owner&apos;s deployment.
            </p>
          </section>
          <section className="border-t border-white/[0.09] pt-6">
            <h2 className="text-[15px] font-semibold text-white/92">Contact</h2>
            <p className="mt-2">For privacy questions, contact the Klipr workspace owner.</p>
          </section>
        </div>
      </div>
    </main>
  );
}
