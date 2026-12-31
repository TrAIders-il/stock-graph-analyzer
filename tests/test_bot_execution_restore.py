"""Pin the bot's trading execution to the reviewed baseline, commit 8337e8d.

Why this exists: commit 74d23d0 on ``dev`` rewired *when, where and on what* the
bots ran, while presenting itself as a view/performance change. No scoring formula
changed, so every indicator and strategy test still passed, yet the recorded
trades changed. It was rolled back in 9493702; see docs/bot-execution-rollback.md.
This file is the guard that rollback added: any edit to these execution entry
points must fail CI until it is reviewed as a bot-behavior change.

Ten functions are pinned whole. ``_portfolio_panel`` is pinned by its trading
structure instead (see that test), because its *reporting* changes more often
(per-bot report card, ``virtualbook.bot_report``) than the statements that touch a
position.

Seven of these pins were reviewed again on 2026-12-31: ``_quiet_price``,
``_radar_body``, ``_run_bots``, ``_run_reversal_bots``, ``run_forever``,
``process_analysis`` and the calls of ``_portfolio_panel``. What changed, why, and the
tests that check the behavior: docs/bot-audit-64ef514/pinned-functions.md.
"""
import ast
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _functions(path: str) -> dict[str, ast.FunctionDef]:
    # Explicit UTF-8: app.py holds emoji, and Windows defaults to cp1252.
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}


def _fingerprint(node: ast.AST) -> str:
    return hashlib.sha256(ast.dump(node, include_attributes=False).encode()).hexdigest()


@pytest.mark.parametrize("path,name,expected", [
    ('app.py', '_quiet_price', 'ee003869c1b86b0fa543ed400d340fda8ee462d9da022714afe13577a2ddd00e'),
    ('app.py', '_radar_panel', '88b031dc0e4afd862bd67f85596d9869fdd71a71889c6fec060d44d265f89503'),
    # _radar_body and process_analysis re-pinned 2026-11-25 by the [ALGO] PR that adds
    # the live setup bots: each gained exactly one call (_run_setup_bots /
    # run_setup_bots) after the reversal bots; nothing else in them changed.
    # _radar_body, _run_bots, _run_reversal_bots, _sidebar and the _portfolio_panel
    # mark loop re-pinned 2026-12-17 by the [ALGO] PR that cleans their labels: only
    # string literals, ``icon=`` / ``format_func=`` arguments and one ``theme.md()``
    # wrapper around a toast changed, and ``_sidebar`` lost its page buttons (the top
    # bar replaces them). No call, condition or order that touches a position changed.
    ('app.py', '_radar_body', 'b2bd68b551c6fc863bc025241ef328bf1cb79e5b09a4f2f1f47cca52bf787750'),
    # _run_bots and _run_reversal_bots re-pinned 2026-12-23 by the [ALGO] PR that adds
    # the cost gate: open_position returns None for a trade not worth its fee, and the
    # "opened" toast is then skipped. The gate itself is in virtualbook.open_position.
    ('app.py', '_run_bots', '7b4bbc01683f9f069b9c6c5f17f5881a4d54ee87de8cbe611d068b2f2e02dc08'),
    ('app.py', '_run_reversal_bots', '3e322b380061424527df35c715b4bc9ea54fa313a8749bb51ec01263a35696b6'),
    ('app.py', '_radar_plan', '75dbd52c4a7fd38e22fa5d4bcb4b406eac827f837e2afa7904ecbf0e901a9038'),
    # _sidebar re-pinned 2026-12-18 by the [ALGO] PR that rethinks the menus: it keeps
    # the widgets behind its eight return values (same keys, options and defaults)
    # and no longer holds the ticker box, the follow button or the radar's add and
    # remove buttons. Those moved to _search_bar, _radar_add_row and _radar_card,
    # with the same watchlist / swingwatch calls.
    ('app.py', '_sidebar', '6d82a6842a3897efde268449a15ea12a13c0f387e07c13524701e5f07987c14f'),
    ('stockanalyzer/radar_worker.py', 'run_forever', 'aad0ce7b6a7f8146e16cb511d0fcac7ebf50ddb65940e958ed7a7ad95a71c19d'),
    ('stockanalyzer/radar_worker.py', 'process_analysis', '6855132569e6bff021725b3f8e5f952b57539a4043fc7e1c91a043cfd6a3ae45'),
    ('stockanalyzer/radar_worker.py', 'build_radar_plan', '29e2b2a05fef6ae8509d9cb4d6cdd7eb4201c363d34a3faabdb98b4bee8cf321'),
])
def test_original_trading_execution_is_preserved(path, name, expected):
    assert _fingerprint(_functions(path)[name]) == expected, f"Trading execution changed: {path}:{name}"


# --------------------------------------------------------------------------- #
# _portfolio_panel: the reporting may change, the trading may not.
# --------------------------------------------------------------------------- #
# Calls into trading modules the panel may make, and why each is allowed. A call
# to anything else in these modules (manage, open_position, a bot runner, …)
# fails: it would make a page render trade.
_PORTFOLIO_READS = {
    "virtualbook.load", "virtualbook.stats", "virtualbook.bot_report",
    "virtualbook.algorithm_correctness", "virtualbook.managed_vs_fixed",
    "virtualbook.TRADER_RULES.items",
}
# Calls that change a position, in order: the 30-second stop/target marking, and the
# user's own "close" button. Re-pinned 2026-12-31: the button cancels an armed order
# without ever selling, and sells shares only at a fresh price (it used the entry price
# when there was none). ``tests/test_app_execution.py`` checks what it does.
_PORTFOLIO_WRITES = [
    "_quiet_price(tk)",
    "virtualbook.mark(tk, px, user_id=st.session_state.auth_user_id)",
    "virtualbook.cancel_order(pid, user_id=st.session_state.auth_user_id)",
    "virtualbook.close_position(pid, px, user_id=st.session_state.auth_user_id)",
]
_TRADING_PREFIXES = ("virtualbook.", "papertrade.", "swingwatch.", "_run_", "_quiet_")
# The marking loop (which positions, which price source, the mark call), hashed
# from 8337e8d, then re-pinned 2026-12-17: only the toast's text and icon changed.
_MARK_LOOP = "28188f2afc6ded1ede169e65c249b9d9afe51530a0d9a454821eb75198fe47b9"


def _portfolio_panel() -> ast.FunctionDef:
    return _functions("app.py")["_portfolio_panel"]


def test_portfolio_panel_keeps_its_30s_marking_cadence():
    fn = _portfolio_panel()
    decorators = [ast.unparse(d) for n in ast.walk(fn)
                  if isinstance(n, ast.FunctionDef) and n is not fn for d in n.decorator_list]
    assert decorators == ["st.fragment(run_every='30s')"]


def test_portfolio_panel_marks_the_same_positions_the_same_way():
    loops = [n for n in ast.walk(_portfolio_panel())
             if isinstance(n, ast.For) and "_quiet_price" in ast.unparse(n)]
    assert len(loops) == 1, "expected exactly one price-and-mark loop"
    assert _fingerprint(loops[0]) == _MARK_LOOP, "the portfolio's stop/target marking changed"
    live = {ast.unparse(n) for n in ast.walk(_portfolio_panel()) if isinstance(n, ast.Assign)
            and any(getattr(t, "id", "") == "live" for t in n.targets)}
    assert live == {"live = [p for p in book if p['status'] in ('open', 'pending')]"}


def test_portfolio_panel_trades_only_through_the_reviewed_calls():
    calls = [n for n in ast.walk(_portfolio_panel()) if isinstance(n, ast.Call)]
    trading = [n for n in calls if ast.unparse(n.func).startswith(_TRADING_PREFIXES)]
    writes = [ast.unparse(n) for n in trading if ast.unparse(n.func) not in _PORTFOLIO_READS]
    assert writes == _PORTFOLIO_WRITES, f"new or changed trading call in _portfolio_panel: {writes}"
