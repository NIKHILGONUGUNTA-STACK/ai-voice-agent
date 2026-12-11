# DESIGN.md: Voice Agent UI Design System

Audience: Antigravity agents and humans building `frontend/`. Save at repo root as `DESIGN.md`. Every UI change must follow it. If a request conflicts with this file, stop and ask.

Product: a multilingual inbound banking voice agent demo (simulated bank, synthetic data). Screens: Call, Back-Office, Agent Desk, Analytics.

## 1. Design intent
Look: a calm, enterprise banking tool. Pure white background, dark grey text, one dark teal accent. No gradients, glass, 3D, neon, orbs, illustrations, stock photos or decorative icons. Feel: trustworthy, plain, fast. The screen must always answer three questions: Is it listening? What did it understand? What is it about to do?

## 2. Inspiration research and what we take
Take: explicit state indicator (voice chrome), minimal waveform or level meter, always-visible live transcript, agent-desk three-zone layout, masked identifiers, clear failure messages.
Reject: orb and sphere animations, dark neon themes, glassmorphism, neumorphism, mascot or robot imagery, marketing-style hero sections.
Rule: do not copy any Dribbble shot. If the team wants references, save 3 to 5 screenshots under `docs/inspiration/` for internal use only and describe what to borrow (layout, hierarchy), never the artwork.

## 3. Principles
- State is always visible. Listening, Thinking, Speaking, Waiting for confirmation, Muted, Transferring, Ended. Text plus colour plus shape, never colour alone.
- Show the transcript. Live partials in grey, finals in black. It confirms understanding and helps in noisy places.
- No silent gaps. Thinking appears within 300 ms of the end of speech. After 3 s show Still checking.
- Confirm what matters on screen. Every sensitive action shows the exact read-back sentence with Yes and No.
- Mask by default. Only last 4 digits anywhere. No tokens, OTPs or full numbers in the DOM or logs.
- Simulated is labelled. Permanent banner plus a Simulated tag on bank data.
- Plain language. Short sentences, low reading level, no banking jargon in UI text.
- Every failure has a next step. Retry, text mode, or a human.

## 4. Design tokens (CSS variables in `src/styles/tokens.css`)
| Token | Value | Use |
| --- | --- | --- |
| `--bg` | `#FFFFFF` | Page and panels |
| `--surface-subtle` | `#F5F7F8` | Table headers, code, disabled fields only |
| `--border` | `#D9DEE3` | 1 px borders |
| `--text` | `#1F2937` | Body text |
| `--text-secondary` | `#4B5563` | Labels |
| `--text-muted` | `#6B7280` | Hints, timestamps (still above 4.5:1 on white) |
| `--accent` | `#0F4C5C` | Primary buttons, links, active state, focus |
| `--accent-hover` | `#0B3A47` | Hover and pressed |
| `--accent-tint` | `#E6F0F2` | Selected row, active tab background |
| `--success` / bg | `#1E7B4F` / `#E8F5EE` | Executed, verified |
| `--warning` / bg | `#8A5A00` / `#FFF4D6` | Waiting, retry |
| `--danger` / bg | `#B42318` / `#FDECEA` | Failed, blocked, violation |
| `--overlay` | `rgba(17,24,39,0.4)` | Modal backdrop |

Verify every text and background pair for 4.5:1 (3:1 for large text and UI borders) with a contrast checker before merging.

Voice state colours (do not reuse for other meanings): Listening = accent outline plus pulse; Thinking = neutral grey plus animated dots; Speaking = solid accent; Waiting for confirmation = warning; Muted = grey with slash; Error = danger.

Type: font stack `Inter, Arial, system-ui, sans-serif`; Hindi `Noto Sans Devanagari`; Telugu `Noto Sans Telugu`; Tamil `Noto Sans Tamil`. Scale 12, 14, 16, 20, 24, 32 px; body 14 or 16; weights 400 and 600 only; line-height 1.5 (1.6 for Indic scripts). Money and counts use `font-variant-numeric: tabular-nums`. References use `ui-monospace`.
Space: 4 px base: 4, 8, 12, 16, 24, 32, 48. Radius: 6 px controls, 8 px panels, 0 in tables. Shadow: none. Focus ring: 2 px `--accent`, offset 2 px, always visible.
Motion: 150 ms ease-out for state changes; one 1.2 s pulse ring on the mic button while Listening; nothing else animates. Respect `prefers-reduced-motion` (replace pulse with a static ring).
Formats: amounts with `Intl.NumberFormat('en-IN')` (Rs 1,00,000); dates 10 Dec 2026; times 24 h; never hard-code locale strings, use the i18n catalog.

## 5. Layout and screens
Breakpoints: 1280 (desktop), 1024, 768, 390. Max content width 1440.
Global shell: top bar (product name, provider status dots for STT, TTS, LLM, DB, language chip), then a full-width SIMULATED INTEGRATION banner (warning style, always visible), then tabs: Call, Back-Office, Agent Desk, Analytics.

Call screen (desktop): Left 280 px, right 340 px (collapsible), centre flexible. Mobile: transcript fills the screen, controls pinned at the bottom, right panel becomes a bottom sheet.
Back-Office: full-width tool-call table, workflow stepper (Requested to Executed), confirmation status (issued, used, expired; never the token), simulated SMS box with the mock OTP labelled SIMULATED, audit trail with filters.
Agent Desk: left queue list (Queued, Open, Closed; Fraud and Disputes first); centre header with customer name, masked mobile, language, verification status, call timer; tabs Summary, Transcript, Actions taken, Audit; right actions Accept, Transfer, Resolve.
Analytics: KPI tiles, tables for unresolved intents, high-friction journeys, escalation reasons by language; date filter. Plain tables and simple bar charts only; show `Not enough data` when empty.

## 6. Components
`StatePill`, `MicButton`, `LevelMeter`, `TranscriptLine`, `ConfirmationCard`, `SecureKeypad`, `SimulatedBanner`, `ToolCallRow`, `WorkflowStepper`, `HandoffCard`, `ProviderDot`, `Toast`.
Icons: only mic, mute, end call, check, warning, close, as inline SVG with text labels beside them. No icon-only buttons except Close with an `aria-label`.

## 7. Voice-specific UX rules
- Recording notice while mic is open.
- Barge-in: stop playback instantly, mark agent line `Interrupted`, show `Listening` within 100 ms.
- Partial transcripts update in place; do not reflow the list.
- Waiting: after 3 s with no reply show `Still checking`, with a text-mode link after 8 s.
- Language chip shows detected language; user can change any time.

## 8. Content and microcopy
All UI strings live in `src/i18n/<lang>/ui.json`; none in components. Tone: calm, direct, no exclamation marks, no blame.

## 9. Accessibility (target WCAG 2.2 AA)
Text 4.5:1, UI borders and focus 3:1; full keyboard operation; visible focus; touch targets 44 px on mobile; `aria-live=polite` on transcript, `role=alertdialog` on confirmation; reduced-motion support; bundled Indic fonts; text mode alternative.

## 10. Engineering rules
React 18 + Vite + TypeScript, plain CSS with tokens file. No UI kit themes, no gradients, no box shadows, no external image assets. Components are presentational; WebSocket and REST live in `src/api/`. Feature flags and provider status come from `/health`. Every component has loading, empty, error and disabled states. No literal bank data, rates or names in the UI; everything from the API.

## 11. Acceptance checklist
Screenshots at 1280, 768 and 390 px for all four screens; contrast & a11y scan; keyboard-only J3 run; error states demonstrated; no string literals in components.
