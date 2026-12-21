export const metadata = {
  title: "Privacy — Klipr",
  description: "Klipr privacy policy for YouTube Data API usage.",
};

export default function PrivacyPage() {
  return (
    <main className="mx-auto max-w-3xl px-6 py-16 text-white/80">
      <p className="text-[11px] font-semibold uppercase tracking-[0.24em] text-acid/80">Klipr</p>
      <h1 className="mt-3 text-3xl font-bold tracking-tight text-white">Privacy Policy</h1>
      <p className="mt-4 text-sm leading-7 text-white/55">
        Klipr is a private creator tool used by its owner to research ideas, render short-form videos, and
        manage uploads to the owner&apos;s own YouTube channel.
      </p>
      <div className="mt-8 space-y-5 text-sm leading-7 text-white/60">
        <section>
          <h2 className="text-base font-semibold text-white/85">YouTube Data API</h2>
          <p className="mt-2">
            When the owner connects YouTube, Klipr requests YouTube Data API access only to read channel
            information/statistics and upload or manage videos on the owner&apos;s own channel. Klipr does not sell
            YouTube data and does not use it for advertising.
          </p>
        </section>
        <section>
          <h2 className="text-base font-semibold text-white/85">Stored data</h2>
          <p className="mt-2">
            Klipr stores configuration, drafts, and OAuth credentials needed to operate the owner&apos;s studio.
            Access is limited to the owner&apos;s deployment.
          </p>
        </section>
        <section>
          <h2 className="text-base font-semibold text-white/85">Contact</h2>
          <p className="mt-2">For privacy questions, contact the Klipr workspace owner.</p>
        </section>
      </div>
    </main>
  );
}
