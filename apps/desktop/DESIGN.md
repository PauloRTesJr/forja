# Forja desktop visual system

## The dwarven forge

The desktop opens inside a mountain hall. The anvil is the image drop target. As soon as
an image is staged, that image takes the place of the painting. The 3D viewer and previews
keep neutral backgrounds so the light in the hall never changes how an asset reads.

- Use warm ivory for primary text, pale gold for headings, and ember for actions and selection.
  The cool iron panels keep detailed text legible over the illustration.
- Choose Cinzel for inscriptions, navigation, headings and the Forge button. Marcellus keeps
  the original case of asset names. Use Inter for controls and explanations and JetBrains Mono
  for paths, hashes and measured values. All four fonts ship with the app.
- Keep navigation and errors literal. The smith can speak more freely in short, actionable tips.
- Use the brass corner inlays on the image target and viewer. Diamond marks link section
  headings, selections and job states. The stage track uses angled bars that cool from orange
  to steel as each stage completes.

## Artwork

The WebP illustrations in `src/renderer/src/artwork/` were generated for Forja. Keep them local.
The hall frames every screen. The anvil and smith belong to the empty workspace.
The navigation sprite has three columns and two rows. The preset sprite has two of each.
Keep the text label for each choice and hide decorative icons from assistive technology.
The preset picker uses the preset ID for artwork, with a scroll as the fallback. Longer
catalogs use the native select. The SVG corner inlay scales independently of the artwork.

## Tokens and layout

See `styles/tokens.css` for colors, gradients, spacing, type and control sizes. The Electron
window background matches `--bg`. Use `--panel` for large surfaces and `--raised` for buttons.
The inset highlight belongs to controls, the edge shadow to panels, and the heavier
shadow to floating menus, dialogs and notices.

- The top bar holds the brand, five destinations with keyboard shortcuts, and live status.
  Reserve room for the macOS window controls. Generate stays first and Library stays active
  while inspecting an asset.
- Generate pairs the image target and smith with presets, model choices, finishing options,
  estimates and the Forge action. Keep the source image and all provider or cost notices visible.
- Use `ScreenHead` for a screen title and actions, `SectionHead` to divide its content,
  and `SectionLinks` to jump to focusable sections in long forms and catalogs.
- Center forms and lists within `--column`. Let grids and viewers fill the available space.
  Changes to library card dimensions must match the virtual grid metrics in Library.tsx.
- Test at the minimum 960 × 600 window size and the default 1360 × 860. Compact windows
  use smaller spacing and icons. A long plan scrolls with the page.

## Shared primitives

Components are in `components/Controls.tsx` unless another file is named; classes are in
`styles/controls.css`.

| Primitive | How | When |
|---|---|---|
| Button | `.btn`; `.primary` (chamfered, ember), `.ghost`, `.danger`; sizes `.sm`, `.lg`; `.icon` for icon-only (give it an `aria-label`) | `.primary` once per view at most: the action the view exists for. `.ghost` for the lesser action beside it. `.sm` inside rows and toolbars. |
| Text action | `.text-btn` | An action inside a sentence or caption |
| Disclosure | `.disclosure` + `aria-expanded` + `ChevronIcon` | Show or hide details in place |
| Input | `.input` on `input`, `select`, `textarea`; `.sm`; `NumberInput`, `TextInput` (commit on Enter or blur) | `select.input` draws its own chevron |
| Field | `label.field` (a span, then the input) | Label over input, in dialogs |
| Search | `label.search` with `SearchIcon` and `.input` | |
| Switch | `<Switch>` | A boolean that applies at once. Name it with children, `label`, or a `<label htmlFor>`. |
| Slider | `<Slider value label onChange>` (`.slider`); show the value beside it in `.num` | A value from 0 to 1 that is set by feel and saved a moment after the last move (materials). Not for a number that must be exact: that is a `NumberInput`. |
| Choices | `<Choices>` (`.choices` / `.choice`; `.two` for two columns) | One of 2 to 5 options that deserve a line of help each |
| Hint | `<Hint>` | The `?` beside an option whose effect is not obvious |
| Pill | `<Pill tone dot live>`, `<StatusPill status>` | A state or a short tag. `StatusPill` for job, task and benchmark states, so they read the same everywhere. No tone for neutral tags. |
| Brackets | `.brackets` | Brass corners, drawn by the host's `::before`. The drop target and the viewer only. |
| Dot | `.dot` (`.ok`, `.bad`, `.live`) | A diamond: a state with no room for words; give it a label for screen readers |
| Progress | `<Progress value label>` (`.bar`) | 0..1, or indeterminate without a value |
| Stage track | `<StageTrack>` (`components/StageTrack.tsx`, `styles/queue.css`) | Anything that shows a job's pipeline |
| Thumbnail well | `.thumb` | A 48px input image or preview, never cropped |
| Menu | `<MoreMenu>` + `<MenuItem>` (`components/Menu.tsx`); `.menu-anchor > .menu` for a menu under its own button (see `ExportMenu`) | Rare actions behind a "more" button; a destructive item gets `danger` |
| Dialog | `<Dialog title size alert keepOpen>` + `<DialogActions>` (`components/Dialog.tsx`) | Every modal. It handles Escape, the scrim, the focus trap and returning focus. Pass `keepOpen` while typed work would be lost. Primary button last. |
| Toast | `useToast()(text, bad?, action?)` (`lib/toast.tsx`) | The result of an action the user just took. Not for state that should stay on screen. A notice leaves by itself; an error (`bad`) stays until dismissed. The same words show once, four toasts at most. |
| Table | `.table`; `.compact`, `.flush`; `.n` for numeric cells | Tabular data. `.flush` when it stands in a column with no panel around it. |
| Group | `.group` | One bordered panel of rows with hairlines between them: settings, providers, jobs, models |
| Label/value rows | `dl.kv` > `.kv-row` > `dt` + `dd` | Properties of one thing |
| Skeleton | `.skeleton` with the final layout's size | Loading. Never a spinner. |
| Empty state | `<Empty icon title action>` (`components/Empty.tsx`) | Nothing to show: say what is missing and how it gets here |
| Error block | `<ErrorBlock>` | Something failed: a plain sentence on what happened and what to do |
| Notice | `.notice` (a `div` with `strong` + `span`, then a button) | A call to action beside the sentence that explains it |
| Caution | `.caution` | A warning inside a row: a stand-in result, a license limit |

Utilities (`styles/base.css`): `.row`, `.grow`, `.muted` (`--text-2`), `.dim` (`--text-3`),
`.small`, `.mono`, `.num`, `.truncate`, `.selectable`, `.sr-only`.

## Motion (`styles/motion.css`)

- Animate `transform` and `opacity` only. A hover or selected ground may change colour at once,
  without a transition; to fade a border or a tint in, draw it on a pseudo-element and animate
  that element's opacity.
- Durations: `--dur-1` 120ms (hover, press), `--dur-2` 180ms (state changes), `--dur-3` 260ms
  (enter, screen change). Easing: `--ease-out` by default. Nothing overshoots.
- The forge uses these motions for feedback.

  | Name | What moves | When |
  |---|---|---|
  | Heat (`heat`, `sweep`) | A running stage's fill pulses and a light crosses it | While a stage runs |
  | Quench | A finished stage's ember fill fades to show steel | Once, when a stage succeeds |
  | Strike | The primary button scales to 0.97 and flashes | On press |
  | Sparks (`spark`) | Five sparks leave a job's thumbnail | Once, when a job on screen finishes |
  | Kindle (`flicker`) | The status flame flickers and the brand glows | Only while generating or installing |
  | Fade and rise | The active tab lights up and new content rises 4px | Navigation, new rows |

  A loop runs only while real work does: an idle app is still.
- `.enter` makes new content rise 4px and fade in; `style={{ '--i': index }}` staggers a list.
- Screen changes go through `transition()` in `lib/nav.ts` (the View Transitions API).
- `prefers-reduced-motion` zeroes the durations; an infinite animation must also be switched off
  in a `@media (prefers-reduced-motion: reduce)` block next to its rule.

## Icons

`components/icons.tsx` holds the vector icons, drawn for Forja and named for what it means here
(`DeleteIcon`, `ExportIcon`, `QueueIcon`): 16px by default, hidden from assistive technology.
There is no icon library. Import icons from that file only, and add a new one there with a name
that says its meaning, not its shape. An icon never stands alone as a control without an
`aria-label` on the control.

Drawing one:

- A 24 unit grid, a 1.75 stroke, square caps, mitred joins, no fill.
- Straight segments only: a corner is cut at 45 degrees, never rounded; a circle becomes an
  octagon or a diamond.
- Keep 2.5 units clear of the edge; snap points to half units.
- At most one filled detail. A `Solid` detail takes the icon's colour. A `Hot` detail is grey
  until an ancestor sets `--icon-hot`: the Forge button colours its hammer this way, and the
  status flame is lit while the forge works.
- Prefer the forge's own objects where they are understood at a glance (a hammer for Generate,
  ingots for Queue, a chest for Library, a tome for Models); keep the conventional shape where a
  metaphor would cost a second of thought (search, delete, close, back).

`BrandMark` is the app's emblem, traced from the app icon.

## CSS file map

`styles/app.css` only imports the others, in this order. Each rule lives in exactly one file.

| File | Owns |
|---|---|
| `tokens.css` | Every colour, radius, space, size and type token |
| `motion.css` | Durations, easings, keyframes, `.enter`, the screen transition |
| `base.css` | Reset, type, scrollbars, focus ring, utilities |
| `shell.css` | App grid, navigation bar, `.screen`, screen and section heads, `.back` |
| `controls.css` | Every shared primitive above |
| `generate.css` | The workspace, drop target, settings form, preparing and views cards, the views sheet |
| `queue.css` | Job rows, the stage track and the stage list |
| `library.css` | The asset grid, cards, the selection toolbar |
| `asset.css` | Asset detail: the viewer and its bracketed frame (`.viewer-frame`), the inspector as a stat block (`.stat-bar`, `.stat-taper`, `.stat-grid`, `.stat`) |
| `models.css` | Model lists, task progress, checks, the guided setup, the hub catalog |
| `settings.css` | Setting rows, this computer's facts, providers, sharing, cloud, prices |
| `bench.css` | The benchmark section |

A class used by one screen goes in that screen's file. A component drawn on several screens keeps
its rules in the file of the area it belongs to (the stage track in `queue.css`, setup and checks
in `models.css`). A class that is a general control goes in `controls.css`.

## Do and don't

- Do reuse a primitive before writing a new class; if two screens need the same new thing, it is
  a primitive: add it to `controls.css` and to this file.
- Reuse tokens for shared colours, radii and spacing.
- Do give every list its loading (skeleton), empty (`Empty`) and error (`ErrorBlock`) states.
- Do write copy in plain words and sentence case: "Queue", "Delete 3 assets?", "1 asset".
- Don't put a bordered card inside a bordered card. Inside a panel, separate with a hairline.
- Reserve status colours for status. Keep imagery away from dense text.
- Don't run a looping animation while nothing is working.
- Don't animate `width`, `height`, `top`, `background` or `border-color`.
- Keep shared vector icons in `components/icons.tsx`.
- Don't hand-roll a dialog, menu or toast: use the shared ones, which carry the keyboard and
  focus behaviour.
