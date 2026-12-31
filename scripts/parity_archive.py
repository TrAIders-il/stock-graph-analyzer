"""The bars behind the parity evidence: a download adds to them and never replaces them.

Yahoo keeps 1-minute bars for 30 days and 5-minute bars for 60, so no single download holds the
signals ``algo_evidence.MIN_SIGNALS`` asks for. ``keep`` merges each one into the folder that
``live_parity.py load`` has always written (``<T>.pkl``, ``<T>.minutes``):

- A bar enters when its New York day is over (a weekly one when its week is). While it still
  forms, the next download would contradict it.
- A bar that is there stays. When a later download has other values for it, both go to
  ``conflicts.json`` and nothing is overwritten.
- A download that brings fewer bars removes nothing.
- A download on another price basis (a split) is refused whole.

``freeze`` copies the folder as it stands to ``snapshots/<hash of its files>``. Evidence names
that copy, which no later download touches. ``adopt`` does the same for a folder from before this
file, so its first merge loses nothing.

Nothing here downloads, schedules or reaches the running app.
"""
from __future__ import annotations

import json
import os
import pickle
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

if __package__:
    from . import algo_evidence as proof
else:
    import algo_evidence as proof

ET = "America/New_York"
COLUMNS = ["open", "high", "low", "close", "volume"]
SAME = 1e-6                     # relative: two spellings of one number
OTHER_BASIS = .01               # over half of the known closes off by more: not the same prices
SNAPSHOTS = "snapshots"
MARK = "archived"               # in a history that went through ``keep``
WEEKLY = "daily 5Y"


def settled(frame: pd.DataFrame, asof: pd.Timestamp, name: str) -> pd.DataFrame:
    """The bars of ``frame``, downloaded at ``asof``, that can't change any more.

    A daily frame also loses its last bar: the app's cache may hand out one that was downloaded
    in the middle of an earlier day, and only its last bar was still forming then."""
    if not len(frame):
        return frame
    edge = asof.tz_convert(ET).tz_localize(None).normalize()
    if name == WEEKLY:
        edge -= pd.Timedelta(days=edge.weekday())
    if "daily" in name:
        frame = frame.iloc[:-1]
    return frame[frame.index < (edge if frame.index.tz is None else edge.tz_localize(ET))]


def merged(old: pd.DataFrame, new: pd.DataFrame, name: str = "") -> tuple[pd.DataFrame, int, list]:
    """(all bars, how many ``new`` added, [(time, kept values, offered values)])."""
    if not len(new):
        return old, 0, []
    if not new.index.is_unique or not old.index.is_unique:
        raise ValueError(f"{name}: one timestamp twice")
    if not len(old):
        return new.sort_index(), len(new), []
    if (old.index.tz is None) != (new.index.tz is None):
        raise ValueError(f"{name}: one side has no time zone")
    if old.index.tz is not None:
        new = new.tz_convert(old.index.tz)
    both = old.index.intersection(new.index)
    if name == WEEKLY:                      # five years back starts in the middle of a week
        both = both[both != new.index.min()]
    a, b = (x.loc[both, COLUMNS].to_numpy(float) for x in (old, new))
    if len(both) and (np.abs(b[:, 3] / a[:, 3] - 1) > OTHER_BASIS).mean() > .5:
        raise ValueError(f"{name}: most known prices are different now, as after a split. The archive stays as it "
                         "is. Start another folder for the new prices")
    other = ~np.isclose(b, a, rtol=SAME, atol=0, equal_nan=True).all(axis=1)
    fresh = new[~new.index.isin(old.index)]
    return (pd.concat([old, fresh]).sort_index() if len(fresh) else old, len(fresh),
            [(t, x.tolist(), y.tolist()) for t, x, y in zip(both[other], a[other], b[other])])


def _write(path: Path, raw: bytes) -> None:
    part = path.with_name(path.name + ".tmp")
    part.write_bytes(raw)
    os.replace(part, path)                  # a crash leaves the old file, never half a new one


def conflicts(folder: Path) -> list[dict]:
    path = Path(folder) / proof.CONFLICTS
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def keep(folder: Path, symbol: str, hist: dict, minutes: pd.DataFrame | None = None,
         asof: pd.Timestamp | None = None) -> dict:
    """Merge one download (``replay.load_history``, ``live_parity.yf_minutes``) into ``folder``.
    ``{"added": {frame: bars}, "conflicts": how many were not known yet}``. An error writes nothing."""
    from stockanalyzer.analysis.asof import trading_days
    folder = Path(folder)
    if folder.resolve().parent.name == SNAPSHOTS:
        raise ValueError("a snapshot never changes")
    asof = asof or pd.Timestamp.now(tz=ET)
    path, path1 = folder / f"{symbol}.pkl", folder / f"{symbol}.minutes"
    # Pickles run code when read: only those this program wrote itself.
    old = pickle.loads(path.read_bytes()) if path.exists() else {}
    old1 = pickle.loads(path1.read_bytes()) if path1.exists() else None
    legacy = bool(old) and MARK not in old      # then its last day may have been cut short
    added, found = {}, []

    def join(name, a, b, file=path):
        if a is not None and legacy:
            a = settled(a, pd.Timestamp(file.stat().st_mtime, unit="s", tz="UTC"), name)
        if b is not None:
            b = settled(b, asof, name)
        if a is None or b is None:
            a, added[name] = (b, len(b)) if a is None else (a, 0)
            return a
        out, added[name], clashes = merged(a, b, name)
        for t, kept, offered in clashes:
            t = t.tz_convert(ET) if t.tzinfo else t
            found.append({"symbol": symbol, "frame": name, "t": t.isoformat(), "kept": kept, "offered": offered,
                          "asof": asof.isoformat()})
        return out

    was, now = old.get("daily") or {}, hist["daily"]
    legs, new_legs = old.get("sector") or {}, hist.get("sector") or {}
    out = {**old, **hist, MARK: True,
           "i5": join("i5", old.get("i5"), hist["i5"]), "i30": join("i30", old.get("i30"), hist["i30"]),
           "daily": {k: join(f"daily {getattr(k, 'value', k)}", was.get(k), now.get(k)) for k in {**was, **now}},
           "sector": {leg: tuple(join(f"{leg} {kind}", x, y) for kind, x, y in zip(
               ("i5", "daily"), legs.get(leg, (None, None)), new_legs.get(leg, (None, None))))
               for leg in {**legs, **new_legs}}}
    out["days"] = trading_days(out["i5"])
    before = old.get("prev_close") or {}
    out["prev_close"] = {d: hist["prev_close"].get(d) if before.get(d) is None else before[d] for d in out["days"]}
    out1 = None if minutes is None and old1 is None else join("i1", old1, minutes, path1)

    known = conflicts(folder)
    seen = {json.dumps([c["symbol"], c["frame"], c["t"], c["offered"]]) for c in known}
    found = [c for c in found if json.dumps([c["symbol"], c["frame"], c["t"], c["offered"]]) not in seen]
    # A file is only written when it says something new: equal bars don't always make equal pickles.
    if found:
        _write(folder / proof.CONFLICTS, json.dumps(known + found, indent=1).encode())
    if out1 is not None and (added["i1"] or legacy):
        _write(path1, pickle.dumps(out1))
    if any(n for name, n in added.items() if name != "i1") or not old or legacy:
        _write(path, pickle.dumps(out))         # last: it carries the mark
    return {"added": added, "conflicts": len(found)}


def freeze(folder: Path) -> Path:
    """The folder as it stands, copied once under the hash of its files. A copy that no longer
    matches its name raises."""
    folder = Path(folder).resolve()
    files = proof.data_id(folder)
    if not files:
        raise ValueError(f"no bars in {folder}")
    name = proof.digest(files)[:16]
    if folder.parent.name == SNAPSHOTS:
        if folder.name != name:
            raise ValueError(f"the snapshot {folder.name} was changed")
        return folder
    home = folder / SNAPSHOTS / name
    if not home.exists():
        part = home.with_name(f"{name}.{os.getpid()}.part")
        part.mkdir(parents=True)
        try:
            for file in files:
                shutil.copyfile(folder / file, part / file)
            if proof.data_id(part) != files:
                raise ValueError(f"{folder} changed while it was copied")
            part.rename(home)
        finally:
            shutil.rmtree(part, ignore_errors=True)
    if proof.data_id(home) != files:
        raise ValueError(f"the snapshot {name} was changed")
    return home


def adopt(folder: Path) -> Path | None:
    """A snapshot of a folder that still holds files from before ``keep``, else None."""
    old = any(MARK not in pickle.loads(p.read_bytes()) for p in sorted(Path(folder).glob("*.pkl")))
    return freeze(folder) if old else None
