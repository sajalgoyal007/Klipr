import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx,mdx}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        velvet: "#060608",
        solar: "#F59E0B",
        coral: "#FF5A36",
        kodak: "#14B8A6",
        ink: {
          950: "#060608",
          900: "#0D0D10",
          850: "#141418",
        },
      },
      fontFamily: {
        sans: ["var(--font-space)", "var(--font-devanagari)", "ui-sans-serif", "sans-serif"],
        display: ["var(--font-space)", "ui-sans-serif", "sans-serif"],
        serif: ["var(--font-serif)", "Georgia", "serif"],
        devanagari: ["var(--font-devanagari)", "var(--font-space)", "sans-serif"],
        mono: ["var(--font-mono)", "ui-monospace", "monospace"],
      },
      boxShadow: {
        panel: "0 24px 60px -40px rgba(0,0,0,0.9)",
        halo: "0 0 80px -20px rgba(245,158,11,0.35)",
      },
      keyframes: {
        pulseSoft: {
          "0%, 100%": { opacity: "1", transform: "scale(1)" },
          "50%": { opacity: "0.45", transform: "scale(0.85)" },
        },
        rise: {
          "0%": { opacity: "0", transform: "translateY(6px)" },
          "100%": { opacity: "1", transform: "translateY(0)" },
        },
        shimmer: {
          "0%": { backgroundPosition: "-200% 0" },
          "100%": { backgroundPosition: "200% 0" },
        },
      },
      animation: {
        pulseSoft: "pulseSoft 2.2s ease-in-out infinite",
        rise: "rise 0.28s ease-out both",
        shimmer: "shimmer 1.6s linear infinite",
      },
    },
  },
  plugins: [],
};

export default config;
