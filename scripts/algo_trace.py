"""Pytest plugin: which lines of this tree does each test run?

``algo_gate.py`` loads it (``-p algo_trace``, with ``ALGO_TRACE_OUT`` naming the file to write) to see
whether a test named as proof really runs the change it claims to cover (``algo_evidence.not_run``).

- Calls through other functions and in other threads of the process count.
- Only the test's own call counts. Fixtures don't: an automatic one runs code that has nothing to
  do with the test.
- Another process is not seen. A test that fails or skips leaves no record. Both end in HOLD, not in
  a wrong pass.

It uses ``sys.monitoring`` of Python 3.12, which reports each line once per test, so it costs
little and needs no package.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

TOOL = 4                                    # a free id: debuggers, coverage and profilers have 0 to 2


class Trace:
    def __init__(self, root: Path, out: Path):
        self.root, self.out = Path(root).resolve(), Path(out)
        self.names: dict[str, str] = {}
        self.tests: dict[str, dict] = {}
        self.now: dict[str, dict] | None = None
        on, events = sys.monitoring, sys.monitoring.events
        on.use_tool_id(TOOL, "algo_trace")
        on.register_callback(TOOL, events.LINE, lambda code, line: self.saw("lines", code, line))
        on.register_callback(TOOL, events.PY_START, lambda code, _: self.saw("starts", code, code.co_firstlineno))

    def path(self, name: str) -> str:
        """``name`` relative to the tree, "" for anything that isn't its own code."""
        if name not in self.names:
            try:
                inside = "" if name.startswith("<") else (self.root / name).resolve().relative_to(self.root).as_posix()
            except (OSError, ValueError):
                inside = ""
            self.names[name] = "" if inside.startswith(".") or "site-packages/" in inside else inside
        return self.names[name]

    def saw(self, kind: str, code, line: int):
        now, path = self.now, self.path(code.co_filename)
        if path and now is not None:
            now[kind].setdefault(path, set()).add(line)
        return sys.monitoring.DISABLE       # this place, until the next test

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item):
        on = sys.monitoring
        self.now = {"lines": {}, "starts": {}}
        on.restart_events()
        on.set_events(TOOL, on.events.LINE | on.events.PY_START)
        outcome = yield
        on.set_events(TOOL, 0)
        now, self.now = self.now, None
        if outcome.excinfo is None:
            self.tests[item.nodeid] = {kind: {path: sorted(lines) for path, lines in files.items()}
                                       for kind, files in now.items()}

    def pytest_sessionfinish(self):
        self.out.write_text(json.dumps(self.tests), encoding="utf-8")


def pytest_configure(config):
    if out := os.environ.get("ALGO_TRACE_OUT"):
        config.pluginmanager.register(Trace(config.rootpath, out), "algo-trace-recorder")
