# Klipr — The spatial editing room

## 1. Visual theme & atmosphere
An autonomous Hindi film studio, presented as a working editing desk. A pale
contact sheet sits above the dark screening room. The defining object is a
three-plane vertical reel: source, story, finished film. Strong typography and
physical depth carry the identity; decoration never substitutes for live data.

## 2. Palette & semantic roles
| Token | Value | Role |
|---|---|---|
| `--studio-ink` | `#11191d` | Screening-room canvas, dark text on paper |
| `--studio-panel` | `#1b252b` | Tactile controls and archive surfaces |
| `--studio-paper` | `#f1efe5` | Hero/contact-sheet surface, primary text |
| `--studio-muted` | `#a8b5ba` | Secondary text on dark surfaces |
| `--studio-signal` | `#ff8b54` | Active controls and camera markers |
| `--studio-blue` | `#94c9df` | Source/research layer |
| `--studio-green` | `#a9d7ba` | Confirmed healthy/published state |
Status always includes text; orange is activity, not success. No invented view
counts, empty charts, or looping progress that claims a job is running.

## 3. Typography
Space Grotesk for display and interface; IBM Plex Mono for timecodes, measured
counts, and pipeline telemetry. Noto Sans Devanagari for Hindi titles/captions.
Fallbacks: Segoe UI, Consolas, Nirmala UI, sans-serif. Display 40–76px / 1.03,
section title 26–32px / 1.2, body 14–16px / 1.6, metadata 12px / 1.4.
Display tracking -0.055em; paragraph measure <= 65ch. Sentence-case labels.

## 4. Layout principles
1440px maximum shell; 24–48px desktop gutters and 16px mobile gutters. An
asymmetric 52:48 hero puts the editorial title beside the reel. Pipeline steps
form a real sequence under the stage. The archive uses 1/2/3 columns, retaining
9:16 media ratios. Settings precede navigation; actions remain reachable on
mobile. Spacing scale: 4, 8, 12, 16, 24, 32, 48, 72.

## 5. Component stylings
- **Studio3DHero:** paper stage, orbital camera guides, layered 9:16 reels,
  actual latest draft preview, readable engine state and UTC daily capacity.
- **Tilt3DCard:** matte panel, narrow highlight rim, pointer spotlight. Max
  rotation 5 degrees; stop tilt while operating media/input controls.
- **MagneticActionButton:** max 5px displacement, 44px target, disabled/loading
  states and visible keyboard focus. No magnetic movement on touch.
- **KineticCounter:** tabular numerals, animated changes, fixed minimum width.
  Accessibility exposes the final value rather than frame-by-frame updates.
- **Video player:** dark phone bezel, native controls, playsInline,
  preload=metadata, no autoplay with sound. Rejected renders remain previews.
- **Autopilot controls:** daily target selector includes 7/8, independent
  publishing toggle, engine heartbeat. Unknown/offline is explicit.

## 6. Depth & elevation
Perspective 1200px. Source plane -70px, script plane -25px, film plane +35px,
status overlays +60px. Card radius 20px, reel bezel 28px, control radius 10px.
Panels use `0 18px 44px -28px #0008`; hero reels use
`0 35px 55px -24px #11191d70`. Inset highlights imply clean tactile surfaces.
Avoid nested backdrop filters; gradients paint ambient light without WebGL.

## 7. Motion system
Pointer springs use stiffness 150, damping 20, mass 1, integrated with a capped
delta; stop requesting frames once settled. UI easing cubic-bezier(.22,1,.36,1),
160ms feedback / 360ms reveal / 650ms counter. Ambient background is a slow
transform-only drift. Never animate layout size. Pause unnecessary animation
for reduced motion; no pointer tilt on coarse pointers. Scene renderer camera
positions derive exclusively from seek(t), so exported frames are repeatable.

## 8. Responsive & accessibility
At <=900px stack the hero; <=600px use one reel column and wrap controls.
44px controls, 2px focus outlines, native keyboard-operable video and selects.
Reserve stage/media geometry to prevent CLS. Reduced-motion removes decorative
animation and counter interpolation. Keep functional controls flat/readable.

## 9. Guardrails
Do: show actual pipeline stage, clearly distinguish source views from channel
analytics, preserve Hindi shaping, make errors actionable, keep storage URLs
server-issued. Don't: show faux-live bars, fabricate quota progress, put service
keys in NEXT_PUBLIC variables, require hover to operate the studio, or claim
eight successful daily uploads from configuration alone.

## 10. Reference synthesis
- Anthropic frontend-design: subject-led identity, one characteristic hero,
  intentional typography, review at real viewport sizes.
- UI UX Pro Max: hierarchy, contrast, 44px targets, reduced motion, bounded CLS.
- awesome-design-md / Stitch format: semantic colors, surface hierarchy,
  component states and responsive rules recorded as a reusable design system.
- Google Stitch: clean tactile cards and predictable layout hierarchy.
- React Bits: pointer tilt, spotlight and magnetic feedback, implemented locally
  with React and CSS rather than adding a heavyweight rendering dependency.

References: github.com/anthropics/skills/tree/main/skills/frontend-design;
github.com/nextlevelbuilder/ui-ux-pro-max-skill;
github.com/VoltAgent/awesome-design-md; reactbits.dev;
stitch.withgoogle.com/docs/design-md/specification/.
