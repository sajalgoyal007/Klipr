# Optional katha audio bed

Drop a **royalty-free acoustic loop** here (`.mp3`, `.wav`, `.ogg`, `.m4a` or
`.flac`) — a bansuri flute, tanpura drone or soft santoor works best.

The 2D katha renderer (`engine/animator.py`) automatically picks the first audio
file in this folder, loops it under the voiceover, low-passes it at 7 kHz and
fades it over the final second at `ANIMATED_MUSIC_VOLUME` (default `0.06`).

If this folder is empty, Klipr synthesises a warm low-passed harmonic pad
instead, so renders never fail for a missing asset. Keep the loop instrumental
and licence-safe for monetised YouTube Shorts.
