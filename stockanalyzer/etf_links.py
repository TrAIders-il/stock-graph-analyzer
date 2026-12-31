"""ETF -> underlying linkage, so the bots never trade the same exposure twice.

The book is long-only: a bearish view is expressed by buying an inverse ETF. That
makes ``SNDK`` (long), ``SNDU`` (2x long SNDK) and ``SNDQ`` (inverse SNDK) three
tickers for ONE underlying. A bot already holding any of them must not open another:
the same sign doubles the exposure (overlap), the opposite sign is a self-hedge that
can only pay the fund's fees (opposite).

Every tracked ticker gets one row, and ``source`` says what is known about it:

``auto``     parsed from the fund's own name ("GraniteShares 2x Long SNDK Daily ETF" -> SNDK, +2),
             or a well-known index fund (SOXL -> SOXX, +3)
``user``     typed in, for names that carry no ticker; nothing ever overwrites it
``plain``    looked up and verified: an ordinary stock or fund, its own underlying
``unknown``  a leveraged or inverse fund whose name does not say what it follows. Its
             underlying is ``UNKNOWN``; two such funds count as related, and a setup that
             reads the underlying stands aside

No row means nobody could look it up yet, which is not the same as ``plain``. The table is
filled by :func:`ensure`: when a ticker is tracked and by the worker before it decides
anything. It is the one place that looks a name up, once per ticker per process, and again
after a failure.

The rule itself is enforced where a trade is written (``TradeRepository.insert``), under the
owner's lock. A ticker without a row, or with an ``unknown`` one, can only be held alone:
whether it is the same exposure as another cannot be told. :func:`related_held` is the same
question for simulators, whose tickers are all looked up before they start.
"""
from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Iterable

from .db.repositories.etf_links import EtfLinkRepository, normalize

logger = logging.getLogger(__name__)
_LINKS = EtfLinkRepository()

_LEVERAGE = re.compile(r"^(\d+(?:\.\d+)?)[xX]$")
_INVERSE = re.compile(r"\b(short|bear|inverse|ultrashort)\b", re.I)
_DIRECTION = re.compile(r"^(long|short|bull|bear|inverse|ultrashort)$", re.I)
_GEARED = re.compile(r"\b(inverse|short|bear|bull|leveraged|ultra\w*|\d+(?:\.\d+)?x)\b", re.I)
_FUND = re.compile(r"\bET[FNP]\b")
# Index funds carry no ticker in their name: the plain ETF on the same index stands in.
_INDEX_FUNDS = {
    "SOXL": ("SOXX", 3), "SOXS": ("SOXX", -3),
    "TQQQ": ("QQQ", 3), "SQQQ": ("QQQ", -3), "QLD": ("QQQ", 2), "QID": ("QQQ", -2),
    "PSQ": ("QQQ", -1),
    "UPRO": ("SPY", 3), "SPXL": ("SPY", 3), "SPXU": ("SPY", -3), "SPXS": ("SPY", -3),
    "SSO": ("SPY", 2), "SDS": ("SPY", -2), "SH": ("SPY", -1),
    "TNA": ("IWM", 3), "TZA": ("IWM", -3),
}
UNKNOWN = "?"                 # the underlying of a geared fund whose name does not say it
RETRY_S = 900.0               # a failed lookup is tried again after this long
_TICKER = re.compile(r"^[A-Z]{1,5}$")
_NOT_TICKERS = frozenset({
    "ETF", "ETN", "ETP", "DAILY", "LONG", "SHORT", "BULL", "BEAR", "INVERSE", "SHARES",
    "TARGET", "NYSE", "USD", "TRUST", "FUND", "THE", "AND", "ULTRA", "X", "INC", "CORP",
    "LLC", "ADR", "NASDAQ", "INDEX", "LEVERAGED", "I", "II",
})


@dataclass(frozen=True)
class EtfLink:
    etf: str
    underlying: str
    leverage: float          # signed: +2 = 2x long, -1 = inverse
    source: str = "user"

    @property
    def sign(self) -> int:
        return -1 if self.leverage < 0 else 1

    @property
    def follows(self) -> bool:
        """Does it follow another, known ticker?"""
        return self.underlying not in (self.etf, UNKNOWN)


def parse_fund_name(name: str) -> tuple[str, float] | None:
    """(underlying ticker, signed leverage) from a leveraged/inverse single-stock
    fund name, or None when the name is not one (plain ETF, ticker not in the name)."""
    words = (name or "").split()
    levs = [i for i, w in enumerate(words) if _LEVERAGE.match(w)]
    dirs = [i for i, w in enumerate(words) if _DIRECTION.match(w)]
    if not (levs or dirs):
        return None                           # a plain ETF, or "Ultra" alone: too weak

    def is_ticker(i: int) -> bool:
        return 0 <= i < len(words) and bool(_TICKER.match(words[i])) \
            and words[i] not in _NOT_TICKERS

    # The underlying sits right next to the direction or leverage word:
    # "2X Long SNDK", "TSLA Bull 2X", "Corgi NBIS 2x Daily". Never a stray capital
    # elsewhere in the name ("T-REX", "Trust I").
    near = [j for i in dirs + levs for j in (i + 1, i - 1)]
    ticker = next((words[j] for j in near if is_ticker(j)), None)
    if ticker is None:
        return None
    lev = float(_LEVERAGE.match(words[levs[0]]).group(1)) if levs else 1.0
    return ticker, -lev if _INVERSE.search(name) else lev


def classify(ticker: str, names: Iterable[str]) -> EtfLink:
    """What ``ticker`` is, from its fund names (none for an ordinary stock)."""
    t, names = normalize(ticker), list(names)
    if t in _INDEX_FUNDS:
        return EtfLink(t, _INDEX_FUNDS[t][0], float(_INDEX_FUNDS[t][1]), "auto")
    for name in names:
        parsed = parse_fund_name(name)
        if parsed and parsed[0] != t:
            return EtfLink(t, parsed[0], parsed[1], "auto")
    if any(_GEARED.search(name) for name in names):
        return EtfLink(t, UNKNOWN, -1.0 if any(map(_INVERSE.search, names)) else 1.0, "unknown")
    return EtfLink(t, t, 1.0, "plain")


def fund_names(info: dict) -> tuple[str, list[str]]:
    """("ETF", its names), ("EQUITY", []) or ("", []) when Yahoo's answer does not say.

    A name that calls itself an ETF beats the label: Yahoo files new funds as shares
    ("Defiance 2X ANT Short Daily ETF" is an EQUITY there, 2026-12-30), and a fund taken for
    a share could be held together with its opposite."""
    kind = str(info.get("quoteType") or "").upper()
    # Both: longName sometimes title-cases the ticker ("2X Long Sndk"), shortName not.
    names = [n for n in (info.get("longName"), info.get("shortName")) if n]
    if any(_FUND.search(n) for n in names):
        return "ETF", names
    if kind == "ETF":
        return ("ETF", names) if names else ("", [])
    return ("EQUITY", []) if kind else ("", [])


def _yf_names(ticker: str) -> list[str]:
    """The names of a fund, [] for anything else. Raises when Yahoo does not say which."""
    import yfinance as yf
    kind, names = fund_names(yf.Ticker(ticker).info or {})
    if not kind:
        raise LookupError(f"no classification for {ticker}")
    return names


# Swappable: tests replace it so nothing ever reaches the network.
_NAME_LOOKUP: Callable[[str], str | list[str] | None] = _yf_names
_attempted: dict[tuple[str, str], float] = {}        # (owner, ticker) -> when to look again
_found: dict[str, EtfLink] = {}                      # one lookup serves every owner


def lookup(ticker: str, name_lookup: Callable[[str], str | list[str] | None] | None = None
           ) -> EtfLink | None:
    """``classify`` with the names looked up now; None when nobody could say."""
    t = normalize(ticker)
    if t in _INDEX_FUNDS:
        return classify(t, ())
    try:
        names = (name_lookup or _NAME_LOOKUP)(t)
    except Exception:
        logger.warning("etf link lookup failed for %s", ticker, exc_info=True)
        return None
    if names is None:
        return None
    return classify(t, [names] if isinstance(names, str) else names)


def detect(ticker: str, name_lookup: Callable[[str], str | list[str] | None] | None = None
           ) -> EtfLink | None:
    """Auto-detect ``ticker``'s link from its fund name(s); None if it isn't one."""
    link = lookup(ticker, name_lookup)
    return link if link and link.follows else None


def ensure(ticker: str, *, user_id: str, clock: Callable[[], float] = time.monotonic) -> None:
    """Store what ``ticker`` is, looked up once per process. A failed lookup leaves the stored
    row as it is and is tried again after ``RETRY_S``. The owner's own link always stays."""
    t = normalize(ticker)
    key = (user_id, t)
    if not t or clock() < _attempted.get(key, float("-inf")):
        return
    _attempted[key] = clock() + RETRY_S
    try:
        stored = _LINKS.get(user_id, t)
        if stored is None or stored["source"] != "user":
            link = _found.get(t) or lookup(t)
            if link is None:
                return
            _found[t] = link
            _LINKS.upsert(user_id, t, link.underlying, link.leverage, link.source)
        _attempted[key] = float("inf")
    except Exception:
        logger.warning("etf link not stored for %s", ticker, exc_info=True)


def prewarm(assignments: Iterable[tuple[str, str]]) -> None:
    """``ensure`` for every (owner, ticker), the name lookups side by side: each is a
    network read of ~0.7 s, kept for the process."""
    due = {(owner, normalize(t)) for owner, t in assignments
           if time.monotonic() >= _attempted.get((owner, normalize(t)), float("-inf"))}
    todo = sorted({t for _, t in due} - set(_found))
    if len(todo) > 1:
        def find(t):
            link = lookup(t)
            if link is not None:
                _found[t] = link
        with ThreadPoolExecutor(max_workers=min(8, len(todo))) as pool:
            list(pool.map(find, todo))
    for owner, t in sorted(due):
        ensure(t, user_id=owner)


def load(*, user_id: str) -> list[EtfLink]:
    return [EtfLink(**row) for row in _LINKS.list(user_id)]


def set_link(etf: str, underlying: str, leverage: float, *, user_id: str) -> None:
    """Define (or override) a link by hand. Leverage is signed; 0 is rejected."""
    if not leverage:
        raise ValueError("leverage must be non-zero (negative for an inverse ETF)")
    if normalize(etf) == normalize(underlying):
        raise ValueError("an ETF cannot be linked to itself")
    _LINKS.upsert(user_id, etf, underlying, leverage, "user")


def remove_link(etf: str, *, user_id: str) -> None:
    _LINKS.remove(user_id, etf)
    _attempted.pop((user_id, normalize(etf)), None)


def unverified(links: Iterable[EtfLink], tickers: Iterable[str]) -> list[str]:
    """The tickers whose exposure is not known: never looked up, or a geared fund whose
    underlying nobody has named. Real money must not be added next to one."""
    known = {link.etf for link in links if link.underlying != UNKNOWN}
    return sorted({normalize(t) for t in tickers} - known)


def _root(links: Iterable[EtfLink], ticker: str) -> tuple[str, int]:
    """(underlying, sign) a ticker gives exposure to; an unlinked ticker is its own."""
    t = normalize(ticker)
    for link in links:
        if link.etf == t:
            return link.underlying, link.sign
    return t, 1


def related_held(links: list[EtfLink], ticker: str, held: Iterable[str]
                 ) -> list[tuple[str, str]]:
    """Held tickers that share ``ticker``'s underlying, as (held ticker, 'overlap' |
    'opposite'). The ticker itself is not reported (same-ticker is has_open's job)."""
    root, sign = _root(links, ticker)
    out = []
    for h in held:
        if normalize(h) == normalize(ticker):
            continue
        h_root, h_sign = _root(links, h)
        if h_root == root:
            out.append((h, "overlap" if h_sign == sign else "opposite"))
    return out


def blocked_trades(trades: list[dict], links: list[EtfLink]) -> list[int]:
    """The linked-ticker rule of ``virtualbook.has_open`` over one session's trades
    from several tickers, for simulators that replay each ticker in its own book.

    ``trades``: dicts with ``ticker``, ``trader``, ``in`` and ``out`` ("HH:MM";
    ``out`` None = held to the close). Walked in entry order; a trade is refused when
    the same trader still holds another ticker on the same underlying, and a refused
    trade holds nothing. A clock is its 5-minute bar's start: a trade that leaves inside a
    bar was still held when that bar opened. Returns the refused indices."""
    held: list[tuple[str, str, str]] = []           # (trader, ticker, out)
    refused = []
    for i in sorted(range(len(trades)), key=lambda k: (trades[k]["in"], trades[k]["ticker"], k)):
        t = trades[i]
        mine = [tk for trader, tk, out in held if trader == t["trader"] and out >= t["in"]]
        if related_held(links, t["ticker"], mine):
            refused.append(i)
            continue
        held.append((t["trader"], t["ticker"], t["out"] or "99:99"))
    return sorted(refused)


def instruments_for(links: list[EtfLink], underlying: str, bullish: bool
                    ) -> list[EtfLink]:
    """Known ETFs that give ``underlying`` the wanted direction, most leveraged
    first. A long view wants positive-leverage funds, a bearish view inverse ones."""
    u = normalize(underlying)
    pool = [l for l in links if l.underlying == u and (l.sign > 0) == bullish]
    return sorted(pool, key=lambda l: -abs(l.leverage))
