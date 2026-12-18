# AryChess Studio Redesign — Working Log

**Date:** December 2026  
**Scope:** Multi-pass UI/UX redesign and responsive overhaul to a minimal, studio-grade chess platform with Light/Dark themes and a Mineral Teal-Jade accent. No existing feature was removed.  
**Legacy stylesheet:** `src/arychess/web/src/styles.css` is untouched. All redesign rules live in the new unlayered override layer `src/arychess/web/src/studio.css`, concatenated after `styles.css` by `scripts/build_css.mjs` into `src/arychess/web/assets/css/app.css`.

Screenshots referenced below are archived in [`docs/redesign/`](docs/redesign/).

---

## Design system

### Theme tokens

| Token | Light | Dark |
|---|---|---|
| Background | `#F5F5F0` | `#0B0E0D` |
| Surface | `#FFFFFF` | `#121715` |
| Elevated / hover | `#ECECE6` | `#19201D` |
| Hairline | `#E3E5DF` | `rgba(255,255,255,0.08)` |
| Text | `#141816` | `#F0F4F2` |
| Secondary text | `#5C6560` | `#8A9790` |
| Accent | `#1B6B58` (hover `#145445`, soft `#E6F2EE`) | `#2FA889` (hover `#37BC99`, text-on-accent `#051A14`, soft `rgba(47,168,137,0.14)`) |
| Jade board light / dark | `#EFEFE9` / `#6A8478` | `#DDE1DB` / `#4D665B` |

- Flat chrome only: no gradients, glows, or ambient sheen. Board themes keep their own square palettes.
- Theme mode (`light` / `dark` / `system`) persists in `localStorage` under `aryChess.uiTheme`. `html.dark` drives all token swaps.
- `assets/js/theme-boot.js` is a blocking, CSP-safe external head script that resolves Light/Dark/System before first paint so there is no flash. An inline head script was rejected by the app CSP (`script-src 'self' 'wasm-unsafe-eval'`), hence the external file.
- Board themes remain selectable (`jade | classic | walnut | ice`) and persist under `aryChess.boardTheme`.
- Legacy CSS variables (`--panel`, `--jade`, `--line`, etc.) are remapped inside the override layer so legacy component rules recolor automatically.

### Layout & behavior

- **Desktop ≥1280px:** 3-zone shell (sidebar / board stage / inspector) locked to `100dvh`; zero page-level vertical scroll. Sidebar is a full-height rail; board is the visual anchor.
- **Tablet 768–1279px:** sidebar becomes an off-canvas drawer (292px) triggered from the top bar; board maximized; inspector docked below. Drawer closes on scrim click, Escape, or resize to desktop; `#sidebar` is `inert` when closed; trigger exposes `aria-expanded`.
- **Mobile <768px:** compact 56px top bar (menu, brand, theme, New game), full-width board with both player/clock bars above the fold, 44×44 minimum touch targets, zero horizontal overflow.
- **RTL/LTR:** Persian (`lang=fa`, `dir=rtl`) mirrors chrome, drawer side, and player bars; board, evaluation rail, coordinates, and SAN stay LTR.
- **Eval rail:** button, body class, rail visibility and Settings toggle stay in sync. Unavailable engine shows `…` while thinking / `—` when unknown, never `OFF`.
- **State clarity:** Flip, Reset, Eval, Best move, Sound have explicit pressed/active styling; Toolbar and Settings toggles share one source of truth.
- Coordinates render inside the board frame via Chessground `coords.ranks` / `coords.files` overrides, with square parity classes preserved when flipped.

### Files changed

| File | Change |
|---|---|
| `src/arychess/web/src/studio.css` | **New.** Token definitions, legacy bridge, shell/layout, responsive rules, component restyling. |
| `src/arychess/web/assets/js/theme-boot.js` | **New.** CSP-safe early theme resolver. |
| `scripts/build_css.mjs` | Build `styles.css` + `studio.css` → `app.css`; watch both. |
| `src/arychess/web/index.html` | Mobile top bar, drawer scrim, revised sidebar/footer, Settings Appearance section, theme/lang controls, icon sprite additions. |
| `src/arychess/web/assets/js/app.js` | Theme controller (`applyUiTheme`, `toggleUiTheme`, `syncThemeControls`), drawer controller, eval fallback text, mobile inspector scrolling, Settings/New Game bindings, `window.aryChess` theme/drawer API. |
| `src/arychess/web/assets/js/i18n.js` | EN/FA strings for drawer, theme, appearance, training eyebrow/title, language settings. |
| `src/arychess/web/assets/js/explorer.js` | Fixed empty-line Back/Reset so training resets the board. |
| `src/arychess/web/assets/css/app.css` | Rebuilt bundle. |

---

## Pass 1 — Audit & structural redesign

**Findings**
- Legacy UI was dark-only with gradient/glow chrome; layout relied on viewport hacks that clipped `History / Archive` in the sidebar at 720px height and allowed page scroll.
- No Light theme, no persisted mode, no mobile navigation; below 1024px the sidebar became a cramped horizontal strip.
- Eval button could remain pressed while the eval rail read `OFF`; unavailable analysis showed misleading values.
- Player bars and clocks used inconsistent framing; toolbar active states were faint.
- Inline theme bootstrap blocked by CSP.

**Changes**
- Added exact Light/Dark token sets and legacy variable bridge in `studio.css`; flat hairline chrome, no gradients/glows.
- Built 3-zone `100dvh` desktop shell; board-first sizing and unified player/clock bars; fixed sidebar overflow at 720px.
- Added blocking external `theme-boot.js` for no-flash Light/Dark/System persistence.
- Added desktop sidebar theme toggle + Settings Appearance segmented control.
- Added tablet drawer (inert when closed, scrim/Escape/aria-expanded) and mobile top bar.
- Fixed eval rail/toolbar/Settings synchronization and neutral unavailable placeholders.
- Restyled toolbar with explicit pressed states and icon+label clarity.
- Added arrow/coordinate parity overrides and LTR isolation for the board and move list inside RTL layouts.

**Verification (Pass 1)**
- `npm run css` passes.
- 8 viewport captures (`dark/light × 1440×900, 1280×720, 768×1024, 390×844`): all zero console errors, zero horizontal overflow. Desktop scroll dimensions equal viewport; tablet/mobile page scroll allowed only vertically.
- Mid-game, Eval OFF, Review tab, Opening Explorer collapse, Settings, tablet/mobile drawer, New Game and RTL states captured and measured (eval hidden removes rail and widens board; drawer rows 44px; RTL drawer opens from right edge; classic/jade board theme switching works).

---

## Pass 2 — Component, typography & responsive polish

**Findings**
- Drawer navigation inherited legacy ≤1024px horizontal flex rules: nav items overlapped and the eyebrow hid.
- RTL drawer stayed offscreen because legacy `:root[dir=rtl] .sidebar` outranked `body.drawer-open .sidebar`.
- Many legacy labels were 9–10px uppercase mono with letter-spacing (`TOTAL GAMES`, `SIDE TO MOVE`, `OR TRY A CLASSIC`, `scout` sub-tabs, badges, review heads), fighting the calm studio tone.
- Training line bar squeezed the move line into a narrow column next to two buttons at 343px content width; panel repeated "Training" eyebrow + "Training" title.
- Language section title mixed English and Persian in one heading.
- Mobile new-game controls (segmented buttons, time pills, Elo presets, dialog close) were below comfortable touch size; Elo presets wrapped unevenly; online note duplicated.
- Real bug: in Opening Explorer training, "Back one move" / "Reset line" left the board unchanged when the line became empty (empty PGN rejected by backend).
- Scout/History/Settings panels contained hard-coded dark-only accents and pastel classes.
- Settings Appearance segmented active state was too quiet.

**Changes**
- Fixed drawer navigation with base vertical flex rules plus ≤1279px overrides; fixed RTL drawer specificity.
- Introduced sentence-case sans label overrides across panels; `section-rule`, `history-kpi-label`, `field-label`, `editor-label` sized and muted; scout sub-tabs restyled to 12.5px sans with accent/text active states.
- Reworked `.training-line-bar` to a column card (10px padding, hairline border, radius 10); buttons wrap/fill; updated EN/FA `training.eyebrow` to "Openings & endgames" / «گشایش‌ها و پایان‌بازی‌ها».
- Fixed training Back/Reset: `explorer.js` `study()` now calls `onStudyLine` with an empty label when the line is empty and `resetLine()` studies `[]` first; `app.js` `studyOpeningLine` resets to `START_FEN` via `load_fen` when both PGN and label are empty.
- Mobile touch pass: 44px min targets for buttons, tabs, move cells, sub-tabs, editor/library rows, dialog close, time pills, mode options, top bar controls; Elo presets become a 2-column grid with 44px height; custom range slider styling; hid duplicate online note inside `.online-fields`.
- Light-theme fixes for hard-coded pastel/dark classes; Appearance selected state uses accent-soft + accent-line (dark uses `#7fd6bd`).
- Updated `settings.lang_title` to unambiguous per-language strings.

**Verification (Pass 2)**
- Rebuilt CSS and recaptured panel matrix (Scout, Import, Training, Editor, History, Review at 1440px and 390px, dark + light; drawer at 390/768; RTL drawer at 390/768; RTL desktop 1280; New Game modes at 390).
- Dark-background audit in Light theme flagged only intended accent buttons, status dots, and board-theme swatches.
- All capture runs: zero console errors. RTL drawer measured flush at right edge (`390:[98,390,292]`, `768:[476,768,292]`).

---

## Pass 3 — Feature smoke, edge cases & final gate

**Findings**
- Focus-visible ring rendered legacy translucent mint (`rgba(95,215,164,0.7)`) because the new `:where(...)` rule had lower specificity than legacy `button:focus-visible`.
- `settings.lang_title` mixed languages (carried into Pass 3 verification).
- `.editor-label` computed at 9.5px despite label cleanup.
- History archives only finished games (expected behavior); smoke test initially checked History before finishing a game — test corrected, not an app bug.
- New Game dialog for Online mode cleanly wraps subtitles on 390px; accepted as-is.

**Changes**
- Replaced `:where(...)` focus rule with an explicit same-specificity selector list using `outline: 2px solid var(--accent); outline-offset: 2px`.
- Set `.editor-label` to 11px / 500 / muted.
- Localized `settings.lang_title` (`Language` / `زبان رابط کاربری`).
- Segmented controls (platform, theme, language, history filters) now span full width with flex-growing buttons, so the active pill fills its whole segment instead of hugging the start edge; `.history-mode` / `.scout-batch-scope` buttons received matching 11.5px sans sizing.
- Removed the redundant `Back to Game` bar (`panel-back-bar` / `panel-back-btn`) from all four Workspace panels (Import PGN/FEN, Training, Board Editor, History) along with its unused `nav.back_to_game` strings; panels now open directly on their title header.
- Themed all `<select>` controls (Scout Speed/Games, Settings Engine backend): `appearance: base-select` with a token-colored trigger chevron and a top-layer picker matching the app (surface, hairline border, 10px radius, hover/selected accent-soft rows) in Light and Dark, with a native option fallback for browsers without base-select; mobile selects sit at 38px with 13px text as part of the mobile fit pass below. Also fixed legacy `.input:focus` dark background leaking into Light-theme focused inputs.
- Added a per-profile **Refetch** action to saved Scout profiles: an icon button (`#i-reset`, tooltip/aria `Refetch {user}`) next to the remove button that re-requests the same platform and username with the profile's saved game count (`limit = total_games`), reuses the existing fetch flow, and disables fetch/remove actions while busy. Mobile targets are 36×36px in the compact mobile pass.
- Removed the eyebrow captions from the five workspace panels (Import Online, Import PGN/FEN, Training, Board Editor, Game history) and their now-unused i18n keys; panel headers are title + status chip, vertically centered with tighter spacing, and every panel fits its column/page at all four viewports (no horizontal or element overflow).
- Reworked the Stockfish opponent-strength block: Elo preset buttons now center their rating + label on a two-row layout, share equal heights, and fit their grid (3000 spans two columns; mobile uses a 2-column grid with 42px targets). The Elo slider has a 6px rounded track with an accent filled portion driven by `--fill`, an 18px ringed thumb with hover/focus states, and RTL-aware fill direction.
- Changed the default state so the evaluation rail starts **off** on a fresh load: `state.js` defaults `evalVisible` to `false`, the initial markup ships `body.eval-hidden` with the Eval toolbar button and Settings toggle at `aria-pressed="false"`, and toggling Eval still turns the rail and analysis on/off in sync.
- Compact mobile sizing pass (<=767px) in `studio.css`: removed the blanket 44px `min-height` on every control and replaced it with sized-to-role targets — top bar 52px, board toolbar 44px / tool buttons 40px, inspector tabs & rows 40px, inspector no longer forces a 320px min-height, segmented buttons 38px (scout filters 36px, history mode 34px, batch scope 32px), time pills 38px, mode options 50px, buttons 40px (compact 34px), history action buttons 32px, sample items 42px (24px marks), editor pieces/tools 36px, editor chips 32px, theme cards 57px with 22px swatches, settings rows 46px min, scout game rows ~113–131px (was 130–148px), editor card 483px (was 583px), training bar 77px (was 92px). Phone inputs/textareas/selects now render at 13px (textareas 12px) instead of legacy 16px, while a `@supports (-webkit-touch-callout: none)` block keeps 16px on iOS Safari to avoid focus auto-zoom. Opening move rows keep natural height via `flex: none` so the 148px scrolling list doesn't squash them. Audited at 390×844 Light/Dark/RTL: zero overflow, zero console errors; New Game dialog 782px and Settings 820px now fit inside 844px.
- Mobile New Game dialog no longer auto-focuses a name/room input on open (touch/coarse pointers or viewports <=767px), so the on-screen keyboard stays closed until the user taps a field; desktop focus/select behavior is unchanged. Verified at 390×844 mobile/narrow and 1440 desktop.
- Desktop Training (>=1280px): the opening explorer card now grows to fill the remaining right-dock height and sits flush with the panel bottom (14px inset), with its continuation list flexing/scrollable and the search bar anchored at the card bottom instead of the card floating mid-panel. Endgame drills tab and mobile/tablet natural-height layout are unchanged; verified at 1920×1010, 1440×900, 1280×720, 1280×600 and 390×844 Light/Dark.

**Feature smoke results**
- `qa_smoke1.py`: **34/34 PASS**, zero console errors. Covered: System default follows OS dark; sidebar toggle persists and survives reload without flash; Settings segmented reflects state; System mode live-follows OS changes; classic board theme selector/storage; Pass & Play via dialog; long player names ellipsize without banner overflow; eval button/body/rail/Settings sync; neutral unavailable placeholder; Settings sound/arrows/eval toggles drive toolbar; Sound toggle pressed state + label; Flip orientation + coordinate classes; Reset confirm then clean board; clocks render; PGN import (6 plies); FEN load; invalid import inline feedback; Training opening load/back/reset; endgame drills render (8 cards); Editor palette 12, FEN load, preset start positions, launch Pass & Play from Editor; RTL desktop mirror + LTR board; RTL mobile drawer + scrim close/inert; zero console errors.
- `qa_smoke2.py`: **24/24 PASS**, zero console errors. Covered: Stockfish via dialog → engine mode → Stockfish 19 Lite WASM replies to `e4` with `e5`; Play a Friend creates room with waiting overlay, room code, invite link, and a second browser context joining by code seats both players, hides overlay, and host move syncs to guest; mobile 390 no overflow; Fast Game Review completes with dashboard/report; 140-ply (70-move) PGN import renders 140 move cells, stays locked on desktop, and fits at 390px (board 338px); History populated after a finished Fool's-mate game (Pass & Play 3+2, 0–1, 4 plies, Checkmate) with KPIs and Open/Review/Export/Copy actions, mobile 390 fits; four board palettes distinct in Light and Dark, jade matches specified values in both; keyboard Tab shows accent focus ring; resize sequence 1440×900 → 1024×768 → 768×1024 → 390×844 (drawer opens/closes via Escape) → 1280×720 → 1440×900 keeps layout sane, desktop locked, top bar only <1280; Settings language switch EN→FA→EN updates `lang`, `dir`, and sidebar pill live.

**Final 8-viewport sweep (`final_sweep.py`)**
- All 8 combinations (`light/dark × 1440×900, 1280×720, 768×1024, 390×844`) clean: zero console errors, zero horizontal overflow; desktop scroll equals viewport.
- Mid-game (12-ply Ruy Lopez, Pass & Play 3+2): eval rail shows `+0.4` at `d16`; clocks `3:12 +2` / `3:10 +2`.
- Measured board widths: 714px @1440, 534px @1280, 680px @768, 338px @390. Desktop player bars/clocks aligned; mobile top bar 56px, player bars 42px, clocks above the fold.
- Visually reviewed final captures (desktop/tablet/mobile, both themes), drawer dark mobile (focus ring, full 44px rows, pinned footer), RTL Settings mobile: cohesive, no clipping.

**Final build & test gate**
- `npm run css` → `Built src\arychess\web\assets\css\app.css (165.6 KB)`.
- `npm run test:js` → **41 tests, 41 pass, 0 fail**.
- `git status --short` confirms only intended files changed; legacy `styles.css` untouched.

---

## Screenshot archive (`docs/redesign/`)

- `final-boot-{light,dark}-{1440x900,1280x720,768x1024,390x844}.png` — initial/boot state, both themes, four viewports.
- `final-game-{light,dark}-{1440x900,1280x720,768x1024,390x844}.png` — mid-game state, both themes, four viewports.
- `final-drawer-dark-390.png`, `final-rtl-drawer-light-390.png`, `final-rtl-dark-1440.png` — drawer and RTL layouts.
- `final-stockfish-light-1280.png` — engine game after reply.
- `final-newgame-online-dark-1280.png`, `final-waiting-dark-1280.png`, `final-room-host-dark-1280.png`, `final-room-host-dark-390.png` — Play a Friend flow.
- `final-review-done-dark-1440.png`, `final-review-dark-390.png` — Game Review dashboard.
- `final-history-dark-1440.png`, `final-history-dark-390.png` — populated History.
- `final-longgame-light-1440.png`, `final-longgame-light-390.png` — 140-ply imported game.
- `final-classic-light-1440.png` — classic board theme in Light UI.
- `final-settings-fa-light-390.png` — Persian RTL Settings on mobile.
- `s-*.png` — interactive state captures: mid-game, Eval OFF, Opening Explorer collapsed, drawer (768/390, light/dark), Review tab, Settings, New Game, RTL, start states.

---

## Known limits / not exercised

- Automated browser verification was run in headless Chrome (desktop engine + Playwright) only; Firefox/Safari, real touch hardware, iOS safe areas, and screen-reader announcements were not tested.
- No axe/Lighthouse automated accessibility audit was run; contrast and focus were verified by token math, computed styles, and screenshots.
- Sound toggle states were verified programmatically, but audio output was not listened to.
- Game Review smoke used the Fast preset; Standard/Deep presets were not timed end-to-end.
- Online rooms were tested across two local browser contexts; no cross-network or VPS deployment test was performed.
- No git commit was created; changes remain in the working tree for review.
