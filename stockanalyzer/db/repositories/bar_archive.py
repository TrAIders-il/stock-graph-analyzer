from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from stockanalyzer.db.models import ArchivedBar, BarArchiveState
from stockanalyzer.db.session import session_scope

_PRICES = ("open", "high", "low", "close", "volume")
_CHUNK = 1000


def normalize(ticker: str) -> str:
    return ticker.strip().upper()


def _key(model, provider: str, ticker: str, interval: str):
    return (model.provider == provider, model.ticker == normalize(ticker),
            model.interval == interval)


def _upsert(session, model, rows: list[dict], keys: list[str]) -> None:
    dialect = session.get_bind().dialect.name
    insert = (pg_insert if dialect == "postgresql" else sqlite_insert)(model.__table__)
    changed = {c: insert.excluded[c] for c in rows[0] if c not in keys}
    session.execute(insert.values(rows).on_conflict_do_update(index_elements=keys, set_=changed))


class BarArchiveRepository:
    def __init__(self, provider: str = "twelvedata", interval: str = "5min") -> None:
        self.provider, self.interval = provider, interval

    def states(self) -> dict[str, dict]:
        with session_scope() as s:
            rows = s.scalars(select(BarArchiveState).where(
                BarArchiveState.provider == self.provider,
                BarArchiveState.interval == self.interval).order_by(BarArchiveState.ticker))
            return {r.ticker: {"first_available": r.first_available,
                               "covered_through": r.covered_through} for r in rows}

    def save(self, ticker: str, bars: pd.DataFrame, *, first_available: date,
             covered_through: date | None, replace: bool = False) -> None:
        """Store ``bars`` (tz-aware index) and move the ticker's state, in one
        transaction: an interrupted run never claims a range it did not store.
        ``replace`` swaps the ticker's whole history (after a stock split)."""
        ident = {"provider": self.provider, "ticker": normalize(ticker),
                 "interval": self.interval}
        rows = [{**ident, "bar_time": ts.to_pydatetime(),
                 **{c: float(v) for c, v in zip(_PRICES, values)}}
                for ts, *values in bars[list(_PRICES)].tz_convert("UTC").itertuples()]
        with session_scope() as s:
            if replace:
                s.execute(delete(ArchivedBar).where(*_key(ArchivedBar, **ident)))
            for i in range(0, len(rows), _CHUNK):
                _upsert(s, ArchivedBar, rows[i:i + _CHUNK], [*ident, "bar_time"])
            _upsert(s, BarArchiveState, [{
                **ident, "first_available": first_available,
                "covered_through": covered_through,
                "updated_at": datetime.now(timezone.utc)}], [*ident])

    def load(self, ticker: str, start: datetime | None = None,
             end: datetime | None = None) -> pd.DataFrame:
        """Bars with ``start <= bar_time < end`` on a UTC index (empty when none)."""
        columns = [ArchivedBar.bar_time, *(getattr(ArchivedBar, c) for c in _PRICES)]
        query = select(*columns).where(*_key(ArchivedBar, self.provider, ticker, self.interval))
        if start is not None:
            query = query.where(ArchivedBar.bar_time >= start)
        if end is not None:
            query = query.where(ArchivedBar.bar_time < end)
        with session_scope() as s:
            rows = s.execute(query.order_by(ArchivedBar.bar_time)).all()
        index = pd.DatetimeIndex(pd.to_datetime([r[0] for r in rows], utc=True))
        return pd.DataFrame([tuple(r[1:]) for r in rows], index=index, columns=list(_PRICES))

    def totals(self) -> dict[str, int]:
        with session_scope() as s:
            return dict(s.execute(select(ArchivedBar.ticker, func.count()).where(
                ArchivedBar.provider == self.provider,
                ArchivedBar.interval == self.interval).group_by(ArchivedBar.ticker)).all())
