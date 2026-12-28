# DESIGN.md — Stock Analyzer UI

The interface is a working tool: a quiet page, one strong action per view, and
colour that always means something. This file is the reference for any UI change.

## Where the system lives

| What | File |
|---|---|
| Streamlit theme (colours, fonts, radius, light and dark) | `.streamlit/config.toml` |
| Tokens, shared CSS and HTML helpers | `stockanalyzer/ui/theme.py` |
| Font files (served by Streamlit static serving) | `static/fonts/` |
| Phone app: name, icon, window (`icon.svg` is the source of the PNGs) | `static/app.webmanifest`, `static/icon*`, linked by `_link_phone_app()` in `app.py` |
| Chart colours | `theme.chart_colors()`, passed to `charting/render.py` |

`config.toml` and `theme.PALETTES` hold the same palette twice (Streamlit widgets
read the first, our own HTML reads the second). Change both together.

## Colour

Warm grey paper, near-black ink. Light and dark follow the browser setting; every
text/background pair is at least 4.5:1.

- **Ink is the primary action.** One primary button per view.
- **Coral accent** marks selection and keyboard focus only (active nav item,
  focus ring). It is never a fill for content.
- **Green and red mean gain and loss**, nothing else. Amber is a warning, blue is
  neutral information.
- No gradients, no coloured card backgrounds, no shadows on content. Sections are
  separated by a hairline rule and space.

Never write a literal colour in page code. Use `theme.pal()["up"]`, a
`var(--sa-*)` token in CSS, or Streamlit's `:green[...]` / `:red[...]` markdown.

## Type

- **General Sans** (400/500/600) for everything read as text.
- **Geist Mono** (400/500) for prices, levels and other figures that are compared
  in columns (`theme.num()`).
- Labels are sentence case, never tracked capitals. Headings use one weight.

Licences: General Sans is distributed by Fontshare under the ITF Free Font
License; Geist Mono is under the SIL Open Font License.

## Layout

Each control lives where its effect shows.

- **Top bar**: wordmark, page navigation, theme switch, account menu (`_top_bar`).
- **Search row**, under it on every page: the ticker box (Enter analyzes), the
  Analyze button, Follow, and one chip per followed ticker (`_search_bar`). This
  is the main action; nothing else on a page is a primary button unless it
  commits something.
- **Sidebar**: how to read the stock, nothing else. Situation, buy price,
  strategy, pace, live mode, then a closed "Settings" group for the rarely
  touched options (`_sidebar`).
- **Radar**: managed where it is shown. The add box sits above the cards
  (`_radar_add_row`) and each card carries its own remove button (`_radar_card`).
- Content is capped at 1320px and centred. Lists are ruled rows
  (`st.container(key="sa_row_<id>")`), not boxed cards.
- Below 40rem the navigation scrolls horizontally and the search row wraps.

## Theme switch

The sun/moon button in the top bar switches light and dark; the account menu
has "Follow the system theme". Streamlit has no Python API for this: the choice
is written to its own `localStorage` key and the page reloads (`_set_theme` in
`app.py`). The key name belongs to the Streamlit front end (1.59), so check it
when upgrading Streamlit.

## Loading and navigation

- The current page is in the URL (`?page=`), so a reload stays on it.
- Streamlit keeps the previous screen's elements until the new run redraws
  them. On a page or ticker change, `theme.apply(hide_stale=True)` hides those
  leftovers and `main()` lifts the rule when the page is drawn. Never leave the
  rule on: it would blank every auto-refreshing fragment.
- A slow first paint says what it is doing (`st.spinner`), it does not stay blank.

## Icons and engine text

- No emoji as icons. Use Material icons (`icon=":material/..."`).
- Engine modules (`stockanalyzer/explain`, `strategy.py`, …) still emit emoji and
  hex colours in their strings. The UI never edits them at the source: pass text
  through `theme.plain()` / `theme.md()` and map colours with
  `theme.engine_tone()`.

## Helpers

`theme.tag()`, `theme.num()`, `theme.meter()`, `theme.notice()`,
`theme.direction_md()`, `theme.plotly_layout()`, `theme.chart_colors()`. Reach for
these before writing new HTML.

## Constraint: pinned functions

`tests/test_bot_execution_restore.py` pins `_sidebar`, `_radar_panel`,
`_radar_body`, `_run_bots`, `_run_reversal_bots`, `_radar_plan`, `_quiet_price`
and the mark loop of `_portfolio_panel` by hash, because the radar fragment runs
the bots. Even a label or an icon inside them changes the hash, so any edit there
is an `[ALGO]` change with its own PR and a re-pin (see `CLAUDE.md`). Keep such a
PR to presentation only and say so next to the new hashes.

## Buttons and switches on the dark theme

Streamlit paints a primary button's label white whatever the theme, and names a
form's submit button `stBaseButton-primaryFormSubmit`. On the dark theme the
primary colour is light, so an unmatched button is white on near-white. Every
button rule in `stockanalyzer/ui/theme.py` therefore matches the kind by prefix
(`[data-testid^="stBaseButton-primary"]`) and sets the label colour itself; the
knob of a switch that is on gets the paper colour for the same reason. Check a
new widget kind in both themes before shipping it.

## Narrow screens

Under 40rem the top bar is two rows: wordmark, theme switch and account on the
first, the navigation alone on the second, scrolling sideways with a fade where
more is hidden. Streamlit wraps each child container, so the layout rules target
the wrappers (`.st-key-sa_topbar > :has(> .st-key-sa_nav)`).

## Sign-in screen first

`app.py` imports only what the sign-in screen needs, draws it when the run cannot
be a signed-in one (no session, no remembered browser), and only then imports the
engine; a background thread loads the engine while the visitor types. Keep heavy
imports below that gate.
