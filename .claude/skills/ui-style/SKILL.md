---
name: ui-style
description: The OOTP app's UI style guide - read before writing or changing any user-facing text, label, caption, tooltip, empty state, tab or table header in the Angular frontend (frontend/src/app), or laying out a new page. Covers minimal labeling (cut words a knowledgeable user can assume), sabermetric voice, tabs over toggles, touch-friendly tooltips and the phone layout.
---

# UI style guide

The app is read by people who know baseball and sabermetrics. Write for
them: show the number, name it in a word or two, and stop.

## Labels: as few words as possible

- **A label is one or two words plus the stat.** "WAR", "Net", "Best 26",
  "Hit · SP · RP", "Base rate 44%", "Range 0.5–5.1". Never a sentence.
- **Cut what a knowledgeable user can assume.** Before adding any word, ask
  whether a reader who knows WAR, wRC+, LI and roster rules would miss it.
  If not, leave it out.
  - Write "SU", not "Pen · SU". Write "WAR", not "WAR as SP".
  - Don't write "also", "when a starter goes down", "on current ratings" or
    "from each org" when the page or tab already says it.
  - Don't print a "Call-up" label next to a level badge (AAA) that already
    says he's in the minors.
  - Don't caption the total ("53.3 active WAR"): the tab says which roster
    it is. "53.3 → 54.2 WAR" is enough.
- **Don't repeat what's on screen.** No tooltip that restates the row's
  columns (a bar titled "Hit 31.0 · SP 16.4 · RP 6.8" next to those
  columns). No subtitle that restates the tab.
- **No explanatory sentences in the UI.** "Offseason: a move adds him to
  the MLB roster; the player he displaces leaves the best 26" belongs in
  the plan doc or a reply. In the UI, a fact the reader can't infer gets a
  word or a number ("Best 26 of 39"), or a one-word tooltip ("Offseason").
- **Show context only when it differs from the default.** An in-season
  Active roster shows no "26 active" caption; only the offseason's "Best 26
  of 39" does.
- **Empty states are short.** "No moves", "None", "No snapshot yet —
  refresh from StatsPlus." No explanation of the threshold.
- **Badges and chips over words.** Level (AAA), days out (105d), 40-man,
  SS / no SS, a ⚠ for a hole with the spot in its tooltip.

## Voice

- **Sabermetric, not model internals.** "Platoon bat", "high-leverage
  reliever", "rotation starter", "% of a regular's PA". Never spot indices,
  team counts, shadow prices or fitting jargon.
- **Standard abbreviations:** WAR, wRC+, ERA, LI, LHB/RHB, vR/vL, SP/RP,
  CL/SU/MR, C2, IF Util / OF Util. Splits always read **vR then vL**, for
  hitters and pitchers alike.
- **Rate stats the baseball way:** OBP .364, not 0.364; ERA 3.66; WAR to
  one decimal; wRC+ whole.

## Structure

- **Views are tabs; filters, pickers and sorts are controls.** Use the
  shared `app-tabs` (`pages/tabs.ts`) at `top` or `sub` level, with routes
  so Back works. No toggle or segmented control for switching views.
- **Tabs carry a `short` label for phones** when the long one won't fit
  ("Prospects" → "Farm", "Best 26" → "Best"). Five top tabs must fit at
  390px with no sideways scroll.
- **Tooltips work on touch.** The same tip element opens on hover on desktop
  (no native `title` beside it) and on tap on phones, closing on a tap
  elsewhere (see the bench role and the leaderboard's ⚠ and position cells).
  A tooltip is a phrase or a short list, never a paragraph.

## Phones (max-width 640px, `Viewport.narrow`)

- Keep the key columns. Move the rest to a line under the name (`.sub`), or
  drop it (bars, split ranks).
- Use nicknames ("Padres"), with the club name when the nickname isn't one
  on its own ("Diablos Rojos", not "de CDMX").
- Rows are tap targets: about 8–10px of vertical cell padding.
- Check 390px for horizontal overflow and that the tabs fit (the
  `run-ootp-dev` skill drives headless Chrome).

## Before you ship text

Read every new string on the page and delete each word the page, the tab,
the column header or a badge already says. Then do it again.
