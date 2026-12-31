"""The app's visual system: palette, CSS tokens and small HTML builders.

Presentation only. Nothing here reads prices, plans or the book, so nothing here
can change a bot decision. The palette is duplicated in ``.streamlit/config.toml``
(Streamlit's own widgets read it from there); change both together. The design
rules behind these choices are in ``DESIGN.md``.
"""
from __future__ import annotations

import html
import re

import streamlit as st

FONT_SANS = '"General Sans", ui-sans-serif, system-ui, sans-serif'
FONT_MONO = '"Geist Mono", ui-monospace, monospace'

# Warm grey paper and near-black ink; the dark theme is the same paper as a warm
# board. ``up`` / ``down`` are reserved for gains and losses, ``accent`` marks
# the current selection and focus only.
PALETTES: dict[str, dict[str, str]] = {
    "light": {
        "paper": "#f8f4f1", "paper2": "#f1ece8", "paper3": "#e8e1dd",
        "raised": "#fdfbf8", "ink": "#1d1614", "ink2": "#312926",
        "muted": "#615955", "rule": "#d9d3cf", "rule2": "#c7bfba",
        "accent": "#ef8b7b", "focus": "#bd3a2b",
        "up": "#146c39", "down": "#b51e26", "warn": "#925b00", "info": "#3b5e81",
        "up_soft": "#d5f0db", "down_soft": "#ffdfdc",
        "warn_soft": "#fae7c8", "info_soft": "#dee9f5",
        "series1": "#2a75ba", "series2": "#c87a15", "series3": "#8b4a9a",
        "on_fill": "#fdfbf8", "on_accent": "#1d1614",
    },
    "dark": {
        "paper": "#181412", "paper2": "#110d0b", "paper3": "#2a2523",
        "raised": "#221d1a", "ink": "#eeeae7", "ink2": "#d8d3cf",
        "muted": "#a59d97", "rule": "#322d2a", "rule2": "#47413d",
        "accent": "#f49383", "focus": "#f49383",
        "up": "#5fcf83", "down": "#f97770", "warn": "#edb755", "info": "#8ab5e3",
        "up_soft": "#193220", "down_soft": "#41211e",
        "warn_soft": "#3a2b11", "info_soft": "#202d3a",
        "series1": "#67aaed", "series2": "#f0a556", "series3": "#c889d7",
        "on_fill": "#181412", "on_accent": "#181412",
    },
}

TONES = ("up", "down", "warn", "info", "muted")

# The engine hands back a few literal colours with its verdicts (traffic light,
# preset banner). They are mapped to a tone here so the UI draws them from the
# palette instead of the engine's hex.
_ENGINE_TONES = {
    "#1b9e3e": "up", "#2e7d32": "up", "#43a047": "up", "#66bb6a": "up",
    "#8bc34a": "up", "#26a69a": "up", "#00897b": "up", "#4caf50": "up",
    "#e53935": "down", "#c62828": "down", "#ef5350": "down", "#d32f2f": "down",
    "#f9a825": "warn", "#fb8c00": "warn", "#ff9800": "warn", "#ef6c00": "warn",
    "#fbc02d": "warn", "#f57c00": "warn",
}

_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u26FF\u2700-\u27BF\u2B00-\u2BFF"
    "\u23E9-\u23FA\u2190-\u2191\u2193-\u21FF\u20E3\uFE0F\u200D]")


def mode() -> str:
    """'light' or 'dark' — the theme the browser is showing right now."""
    try:
        kind = st.context.theme.type
    except Exception:
        kind = None
    return "dark" if kind == "dark" else "light"


def pal() -> dict[str, str]:
    """The active palette, as hex. Use for Plotly; HTML should use the tokens."""
    return PALETTES[mode()]


def engine_tone(color: str | None, default: str = "muted") -> str:
    """Tone for one of the engine's literal verdict colours."""
    return _ENGINE_TONES.get((color or "").lower(), default)


def plain(text) -> str:
    """Engine text with its emoji removed (labels and verdicts carry them)."""
    cleaned = _EMOJI.sub("", str(text or ""))
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def md(text) -> str:
    """Engine text made safe for st.markdown: emoji removed, and dollar signs
    escaped so two prices on one line are not read as a LaTeX formula."""
    return re.sub(r"(?<!\\)\$", r"\\$", plain(text))


def change_tone(value: float | None) -> tuple[str, str]:
    """(tone, arrow) for a signed change, so every surface agrees."""
    if value is None:
        return "muted", ""
    return ("up", "▲") if value >= 0 else ("down", "▼")


def direction_tone(direction) -> tuple[str, str]:
    """(tone, mark) for a bull / bear / neutral direction."""
    name = str(getattr(direction, "name", direction)).upper()
    if name.startswith("BULL"):
        return "up", "▲"
    if name.startswith("BEAR"):
        return "down", "▼"
    return "muted", "–"


def direction_md(direction) -> str:
    """A direction as coloured markdown, for st.write / st.markdown lines."""
    tone, mark = direction_tone(direction)
    color = {"up": "green", "down": "red"}.get(tone, "gray")
    return f":{color}[{mark} {getattr(direction, 'value', direction)}]"


def tag(text: str, tone: str = "muted") -> str:
    """A small outlined state label."""
    return f"<span class='sa-tag sa-{tone}'>{html.escape(str(text))}</span>"


def num(text: str, tone: str | None = None) -> str:
    """A figure in tabular numerals."""
    cls = f"sa-num sa-{tone}" if tone else "sa-num"
    return f"<span class='{cls}'>{html.escape(str(text))}</span>"


def meter(pct: float, tone: str = "muted") -> str:
    """A flat progress track, 0–100."""
    pct = max(0.0, min(100.0, float(pct)))
    return (f"<div class='sa-meter'><div class='sa-meter-fill sa-bg-{tone}' "
            f"style='width:{pct:.0f}%'></div></div>")


def notice(body_html: str, tone: str = "muted") -> str:
    """A ruled verdict line: tone-coloured lead on a soft ground."""
    return f"<div class='sa-notice sa-notice-{tone}'>{body_html}</div>"


def plotly_layout(**extra) -> dict:
    """Layout shared by every Plotly figure so charts sit on the page's paper."""
    p = pal()
    layout = dict(
        template="plotly_dark" if mode() == "dark" else "plotly_white",
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family=FONT_SANS, color=p["ink"]),
        hoverlabel=dict(bgcolor=p["raised"], bordercolor=p["rule2"],
                        font=dict(family=FONT_SANS, color=p["ink"])),
    )
    layout.update(extra)
    return layout


def _alpha(hex_color: str, alpha: float) -> str:
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return f"rgba({r},{g},{b},{alpha})"


def chart_colors() -> dict:
    """The palette in the shape ``charting.candlestick_figure(colors=...)`` takes."""
    p = pal()
    return {
        "template": "plotly_dark" if mode() == "dark" else "plotly_white",
        "paper": "rgba(0,0,0,0)", "text": p["ink"], "font": FONT_SANS,
        "up": p["up"], "down": p["down"],
        "grid": _alpha(p["muted"], 0.16), "note": p["muted"],
        "shade": _alpha(p["muted"], 0.08),
        "last_tag": p["ink"], "last_tag_text": p["paper"],
        "ma20": p["series1"], "ma50": p["series2"], "ma200": p["series3"],
        "rsi": p["info"], "last_line": _alpha(p["ink"], 0.45),
        "legend": _alpha(p["paper"], 0.7),
        # Plan lines drawn on top of the chart by the live view and the replay.
        "entry": p["info"], "stop": p["down"], "target": p["up"],
        "trigger": p["warn"], "live": p["ink"], "tag_text": p["paper"],
        "win_zone": _alpha(p["up"], 0.10), "loss_zone": _alpha(p["down"], 0.10),
    }


def apply(narrow: bool = False, hide_stale: bool = False, slot=None):
    """Inject the tokens and component styles. Call once per run, first.

    ``narrow`` is the sign-in screen: one short column instead of the wide page.

    ``hide_stale`` hides main-area elements left over from the previous run.
    Streamlit marks an element ``data-stale`` from the start of a run until that
    run redraws it, so a slow page otherwise shows the old screen underneath.
    Use it only for a run that changes page, and call ``apply(slot=...)`` with
    the returned slot when that run ends: left in place, the rule would blank
    every fragment while it refreshes.
    """
    p = pal()
    tokens = "".join(f"--sa-{k.replace('_', '-')}:{v};" for k, v in p.items())
    slot = slot if slot is not None else st.empty()
    slot.html(f"<style>{_STAMP}:root{{{tokens}"
              f"--sa-font:{FONT_SANS};--sa-mono:{FONT_MONO};}}{_CSS}"
              f"{_CSS_NARROW if narrow else ''}{_CSS_HIDE_STALE if hide_stale else ''}"
              "</style>")
    return slot


_CSS_HIDE_STALE = """
[data-testid="stMain"] [data-stale="true"] { display: none !important; }
"""

_CSS_NARROW = """
[data-testid="stMainBlockContainer"] {
  max-width: 25rem; padding: 16vh 1.5rem 3rem;
}
[data-testid="stMainBlockContainer"] h1 { font-size: 1.6rem; padding-bottom: 0; }
"""


_STAMP = (
    "/* Hallmark · v2.0.0 · shape: app screen · theme: Coral (dealt 1/3) · "
    "genre: modern-minimal · scope: app · light + dark\n"
    " * critique: palette, faces and radius from the theme; ink carries the "
    "primary action so green and red stay free for gains and losses.\n"
    " * waive 48: Plotly figures and pandas Stylers take hex, read from "
    "PALETTES in this module (the same tokens). */\n")

_CSS = """
html, body { overflow-x: clip; }
::selection { background: var(--sa-accent); color: var(--sa-on-accent); }
* { scrollbar-width: thin; scrollbar-color: var(--sa-rule2) transparent; }
input, textarea { caret-color: var(--sa-focus); }

/* ── page frame ─────────────────────────────────────────────────────────── */
[data-testid="stHeader"] { background: transparent; }
[data-testid="stMainBlockContainer"] {
  max-width: 1320px; padding-top: 2.6rem; padding-bottom: 4rem;
}
[data-testid="stSidebarUserContent"] { padding-top: 0.5rem; }
h1, h2, h3, h4 { letter-spacing: -0.02em; text-wrap: balance; }
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p {
  color: var(--sa-muted) !important; opacity: 1 !important;
}
hr { border-color: var(--sa-rule) !important; margin: 1.1rem 0 !important; }

/* ── focus, everywhere ──────────────────────────────────────────────────── */
button:focus-visible, a:focus-visible, summary:focus-visible,
input:focus-visible, [role="radio"]:focus-visible, [role="tab"]:focus-visible,
[tabindex]:focus-visible {
  outline: 2px solid var(--sa-focus) !important; outline-offset: 2px;
  box-shadow: none !important;
}

/* ── buttons ────────────────────────────────────────────────────────────── */
[data-testid^="stBaseButton"], [data-testid="stPopover"] button,
[data-testid="stBaseLinkButton-secondary"] {
  min-height: 2.4rem; font-weight: 500; white-space: nowrap;
  transition: background-color 120ms ease-out, border-color 120ms ease-out,
              color 120ms ease-out;
}
/* Streamlit names a button's kind in its test id, and a form's submit button
   gets its own ("primaryFormSubmit"), so every rule matches by prefix. Its
   default primary label is white whatever the theme: on the dark theme's light
   primary that is unreadable, so the label colour is always set here, and on
   the label's own elements too. */
[data-testid^="stBaseButton-secondary"], [data-testid="stPopover"] button,
[data-testid^="stBaseLinkButton-secondary"] {
  background: var(--sa-raised); border-color: var(--sa-rule2); color: var(--sa-ink);
}
[data-testid^="stBaseButton-secondary"]:hover, [data-testid="stPopover"] button:hover,
[data-testid^="stBaseLinkButton-secondary"]:hover {
  background: var(--sa-paper3); border-color: var(--sa-muted); color: var(--sa-ink);
}
[data-testid^="stBaseButton-secondary"]:active { background: var(--sa-rule); }
[data-testid^="stBaseButton-primary"], [data-testid^="stBaseLinkButton-primary"] {
  background: var(--sa-ink); border-color: var(--sa-ink); color: var(--sa-paper);
}
[data-testid^="stBaseButton-primary"]:hover, [data-testid^="stBaseLinkButton-primary"]:hover,
[data-testid^="stBaseButton-primary"]:active, [data-testid^="stBaseLinkButton-primary"]:active,
[data-testid^="stBaseButton-primary"]:focus-visible {
  background: var(--sa-ink2); border-color: var(--sa-ink2); color: var(--sa-paper);
}
[data-testid^="stBaseButton-primary"] :is(p, span, div),
[data-testid^="stBaseLinkButton-primary"] :is(p, span, div) { color: inherit; }
[data-testid^="stBaseButton-tertiary"] { color: var(--sa-ink2); }
[data-testid^="stBaseButton-tertiary"]:hover { color: var(--sa-ink); }
/* A switch that is on: Streamlit paints the track and the knob with the
   primary colour's pair, which on the dark theme is light on light. */
[data-testid="stCheckbox"] label[data-selected="true"]:has(input[role="switch"])
  > div:first-of-type > div { background: var(--sa-paper); }
[data-testid^="stBaseButton"]:disabled {
  background: transparent; border-color: var(--sa-rule); color: var(--sa-muted);
  cursor: not-allowed;
}

/* ── top bar ────────────────────────────────────────────────────────────── */
.st-key-sa_topbar {
  border-bottom: 1px solid var(--sa-rule); padding-bottom: 0.35rem;
  margin-bottom: 0.9rem; align-items: center;
}
.sa-wordmark {
  font-weight: 600; font-size: 1.07rem; letter-spacing: -0.02em;
  color: var(--sa-ink); white-space: nowrap; padding-right: 0.9rem;
}
.st-key-sa_nav { align-items: center; }
.st-key-sa_nav [data-testid^="stBaseButton"] {
  background: transparent; border: 0; border-radius: 0; box-shadow: none;
  color: var(--sa-muted); padding: 0.35rem 0.15rem; margin-right: 0.85rem;
  min-height: 2.2rem; font-weight: 500;
}
.st-key-sa_nav [data-testid^="stBaseButton"]:hover {
  background: transparent; color: var(--sa-ink);
}
.st-key-sa_nav [data-testid="stBaseButton-primary"] {
  color: var(--sa-ink); box-shadow: inset 0 -2px 0 var(--sa-accent);
}
/* search row: the main action, under the top bar on the Analyzer page */
.st-key-sa_search { margin: -0.2rem 0 1.1rem; flex-wrap: wrap; row-gap: 0.4rem; }
.st-key-sa_following { min-width: 0; overflow-x: auto;
  flex-wrap: nowrap; scrollbar-width: none; padding-left: 0.4rem; }
.st-key-sa_following button {
  color: var(--sa-ink2); font-family: var(--sa-mono); font-size: 0.86rem;
  padding: 0.2rem 0.55rem; margin-right: 0.15rem; border-radius: 999px;
}
.st-key-sa_following button:hover { background: var(--sa-paper3); color: var(--sa-ink); }
.st-key-sa_radar_add { margin-bottom: -0.4rem; }
[class*="st-key-sa_cardact_"] { flex-wrap: nowrap; }
[class*="st-key-sa_cardact_"] > div:first-child { flex: 1 1 auto; }
[class*="st-key-radar_rm_"] button { color: var(--sa-muted); padding: 0.25rem 0.45rem; }
[class*="st-key-radar_rm_"] button:hover { color: var(--sa-down); }
.st-key-sa_theme { margin-left: auto; }
.st-key-sa_theme button { color: var(--sa-ink2); padding: 0.25rem 0.4rem; }
.st-key-sa_theme button:hover { color: var(--sa-ink); background: var(--sa-paper2); }
.st-key-sa_account [data-testid="stPopover"] button {
  background: transparent; border-color: transparent; color: var(--sa-muted);
}
.st-key-sa_account [data-testid="stPopover"] button:hover {
  background: var(--sa-paper3); color: var(--sa-ink);
}

/* ── native containers ──────────────────────────────────────────────────── */
[data-testid="stExpander"] details {
  border: 0; border-bottom: 1px solid var(--sa-rule); border-radius: 0;
  background: transparent;
}
[data-testid="stExpander"] summary { padding-left: 0.15rem; font-weight: 500; }
[data-testid="stExpander"] summary:hover { color: var(--sa-ink); background: var(--sa-paper2); }
[data-testid="stVerticalBlockBorderWrapper"] { border-color: var(--sa-rule); }
[data-testid="stAlert"] { border: 1px solid var(--sa-rule); }
[data-testid="stMetricLabel"] { color: var(--sa-muted); }
[data-testid="stMetricValue"] { letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }
[data-testid="stTabs"] [role="tablist"] { border-bottom-color: var(--sa-rule); }
[data-testid="stSidebar"] h2, [data-testid="stSidebar"] h3 {
  font-size: 0.867rem; font-weight: 600; color: var(--sa-muted);
  letter-spacing: 0; padding-top: 0.2rem;
}

/* Rows of a list (top movers): ruled lines, not a stack of cards. */
[class*="st-key-sa_row_"] { border-bottom: 1px solid var(--sa-rule);
  padding: 0.55rem 0 0.75rem; }

/* ── tones ──────────────────────────────────────────────────────────────── */
.sa-up { color: var(--sa-up); } .sa-down { color: var(--sa-down); }
.sa-warn { color: var(--sa-warn); } .sa-info { color: var(--sa-info); }
.sa-muted { color: var(--sa-muted); }
.sa-bg-up { background: var(--sa-up); } .sa-bg-down { background: var(--sa-down); }
.sa-bg-warn { background: var(--sa-warn); } .sa-bg-info { background: var(--sa-info); }
.sa-bg-muted { background: var(--sa-muted); }
.sa-num { font-family: var(--sa-mono); font-variant-numeric: tabular-nums; }
.sa-small { font-size: 0.867rem; }
.sa-label { font-size: 0.8rem; font-weight: 500; color: var(--sa-muted); }

.sa-tag {
  display: inline-block; font-size: 0.8rem; font-weight: 600; line-height: 1.5;
  padding: 0 0.45rem; border: 1px solid currentColor; border-radius: 4px;
  white-space: nowrap;
}

/* ── quote header ───────────────────────────────────────────────────────── */
.sa-quote { display: flex; align-items: baseline; gap: 0.4rem 1rem; flex-wrap: wrap; }
.sa-quote-title { font-size: 1.1rem; font-weight: 500; color: var(--sa-ink2);
  overflow-wrap: anywhere; min-width: 0; }
.sa-quote-price { font-size: 2.35rem; font-weight: 600; letter-spacing: -0.035em;
  line-height: 1.05; font-variant-numeric: tabular-nums; }
.sa-quote-chg { font-size: 1.07rem; font-weight: 500; }
.sa-quote-ext { display: flex; align-items: baseline; gap: 0.35rem 0.7rem;
  flex-wrap: wrap; margin-top: 0.3rem; }
.sa-quote-ext b { font-weight: 600; }

/* ── radar card ─────────────────────────────────────────────────────────── */
.sa-card {
  background: var(--sa-raised); border: 1px solid var(--sa-rule);
  border-radius: 8px; padding: 0.7rem 0.8rem 0.75rem; margin: 0.15rem 0 0.35rem;
}
.sa-card-row { display: flex; justify-content: space-between; align-items: baseline;
  gap: 0.6rem; }
.sa-card-row + .sa-card-row { margin-top: 0.3rem; }
.sa-card-ticker { font-size: 1.07rem; font-weight: 600; letter-spacing: -0.01em; }
.sa-card-meta { font-size: 0.8rem; color: var(--sa-muted); margin-top: 0.35rem;
  display: flex; flex-wrap: wrap; gap: 0.1rem 0.75rem; }
.sa-card-do { font-size: 0.867rem; margin-top: 0.3rem; }
.sa-levels { display: inline-flex; gap: 4px; margin-left: 0.4rem; vertical-align: 1px; }
.sa-levels i { width: 8px; height: 4px; border-radius: 1px; background: var(--sa-rule2); }
.sa-levels i.on { background: currentColor; }

/* ── stat row ───────────────────────────────────────────────────────────── */
.sa-stats { display: flex; flex-wrap: wrap; gap: 0.6rem 0; margin: 0.4rem 0 0.2rem; }
.sa-stat { flex: 1 1 8.5rem; min-width: 7.5rem; padding: 0 0.9rem;
  border-left: 1px solid var(--sa-rule); }
.sa-stat:first-child { padding-left: 0; border-left: 0; }
.sa-stat-value { font-size: 1.07rem; font-weight: 600; white-space: nowrap;
  font-variant-numeric: tabular-nums; }
.sa-stat-sub { font-size: 0.8rem; color: var(--sa-muted); }

/* ── bars ───────────────────────────────────────────────────────────────── */
.sa-split { display: flex; height: 1.5rem; border-radius: 4px; overflow: hidden;
  font-size: 0.8rem; font-weight: 600; color: var(--sa-on-fill); gap: 2px;
  margin: 0.2rem 0 0.6rem; }
.sa-split > div { display: flex; align-items: center; justify-content: center;
  white-space: nowrap; overflow: hidden; }
.sa-meter { background: var(--sa-paper3); border-radius: 3px; height: 6px;
  overflow: hidden; }
.sa-meter-fill { height: 6px; border-radius: 3px; }
.sa-range { position: relative; height: 6px; border-radius: 3px;
  background: var(--sa-paper3); margin: 0.45rem 0 0.2rem; }
.sa-range .sa-meter-fill { position: absolute; left: 0; top: 0; }
.sa-gate { position: absolute; top: -4px; width: 1px; height: 14px;
  background: var(--sa-muted); }
.sa-scale { position: relative; height: 1.2rem; margin-bottom: 1rem; }
.sa-scale span { position: absolute; transform: translateX(-50%);
  font-family: var(--sa-mono); }
.sa-scale span:first-child { transform: none; }
.sa-scale span:last-child { transform: translateX(-100%); }
.sa-range-mark { position: absolute; top: -5px; width: 3px; height: 16px;
  background: var(--sa-ink); border-radius: 1px; transform: translateX(-50%); }

/* ── verdicts and notices ───────────────────────────────────────────────── */
.sa-notice { border: 1px solid var(--sa-rule); border-radius: 8px;
  padding: 0.7rem 0.9rem; margin: 0.5rem 0; background: var(--sa-raised); }
.sa-notice-up { background: var(--sa-up-soft); border-color: transparent; }
.sa-notice-down { background: var(--sa-down-soft); border-color: transparent; }
.sa-notice-warn { background: var(--sa-warn-soft); border-color: transparent; }
.sa-notice-info { background: var(--sa-info-soft); border-color: transparent; }
.sa-verdict { font-size: 1.3rem; font-weight: 600; letter-spacing: -0.02em; }
.sa-read { background: var(--sa-raised); border: 1px solid var(--sa-rule);
  border-radius: 8px; padding: 0.7rem 0.85rem; height: 100%; }
.sa-read-value { font-size: 1.07rem; font-weight: 600; margin: 0.1rem 0; }
.sa-read-sub { font-size: 0.867rem; color: var(--sa-muted); }

/* ── chips, zones, feed ─────────────────────────────────────────────────── */
.sa-chips { display: flex; flex-wrap: wrap; gap: 0.3rem 0.35rem; }
.sa-chip { display: inline-flex; align-items: center; gap: 0.35rem;
  border: 1px solid var(--sa-rule2); border-radius: 6px; background: var(--sa-raised);
  padding: 0.12rem 0.5rem; font-size: 0.867rem; font-weight: 500;
  white-space: nowrap; color: var(--sa-ink); }
.sa-chip .sa-num { font-size: 0.8rem; color: var(--sa-muted); }
.sa-feed-row { display: flex; gap: 0.7rem; padding: 0.22rem 0;
  border-top: 1px solid var(--sa-rule); font-size: 0.933rem; }
.sa-feed-row:first-child { border-top: 0; }
.sa-feed-time { color: var(--sa-muted); font-family: var(--sa-mono);
  font-size: 0.8rem; flex: none; padding-top: 0.12rem; }

/* Narrow screens: the navigation drops under the wordmark and scrolls sideways. */
@media (max-width: 40rem) {
  .st-key-sa_topbar { flex-wrap: wrap; row-gap: 0; }
  /* Streamlit wraps each child container, so the wrappers are the flex items:
     wordmark, theme and account share the first row, the navigation takes the
     second one whole and scrolls sideways, fading where there is more. */
  .st-key-sa_topbar > :has(> .st-key-sa_nav), .st-key-sa_topbar > .st-key-sa_nav {
    order: 3; flex: 1 0 100%; max-width: 100%; min-width: 0;
  }
  .st-key-sa_topbar > :has(.st-key-sa_theme) { margin-left: auto; }
  .st-key-sa_nav { flex-wrap: nowrap; overflow-x: auto; scrollbar-width: none;
    mask-image: linear-gradient(to right, #000 calc(100% - 1.6rem), transparent); }
  .st-key-sa_nav::-webkit-scrollbar { display: none; }
  .st-key-sa_nav [data-testid^="stBaseButton"] { flex: 0 0 auto; }
  .st-key-sa_nav > :last-child { padding-right: 1.4rem; }
  [data-testid="stMainBlockContainer"] { padding-top: 3.2rem; }
}

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition-duration: 0.01ms !important;
    animation-duration: 0.01ms !important; }
}
"""
