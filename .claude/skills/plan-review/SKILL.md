---
name: plan-review
description: Write a plan with Claude and have Codex (Astra) review it, round after round, until no serious finding is left; only then implement. Use for "plan this setup and let Codex review it", "agent against agent", "get Astra's feedback on the plan", "review loop on the plan", or before building any setup, bot rule or change too big to get wrong.
model: opus
---

# plan-review — Claude plans, Codex attacks the plan, then we build

Two roles that never mix. **Claude** writes the plan and answers every finding.
**Codex** only reads and criticises: it runs in a read-only sandbox and never edits.
`scripts/plan_review.py` runs one round, keeps the ledger and decides when to stop, so
neither model declares its own work finished.

`model: opus` applies when the user types `/plan-review`. If Claude started the skill
itself, the session keeps its model: say so if that is not Opus.

```bash
PR=.claude/skills/plan-review/scripts/plan_review.py    # standard library only, any Python >= 3.10
python $PR check                                        # Codex installed, signed in, model found
python $PR review  docs/plans/<plan>.md                 # one round
python $PR respond docs/plans/<plan>.md F1 fixed    "what changed, and where in the plan"
python $PR respond docs/plans/<plan>.md F2 rejected "why, with file:line"
python $PR status  docs/plans/<plan>.md                 # ledger so far
```

## 1. Check first

Run `check` before writing anything. If Codex is missing or signed out, show the user
the message and stop. Never replace the review with Claude reviewing itself, or with a
Claude subagent, and call it reviewed.

## 2. Write the plan

`docs/plans/YYYY-MM-DD-<topic>-plan.md`, in English. Read the code first; every claim
about today's behavior carries a `file:line`. Someone else must be able to build it
without making a decision of their own:

- **Goal** and **not in scope**.
- **Today**: what the code does now.
- **Change**: per file and function; for rules and thresholds, a before → after table.
- **Tests** that would fail without the change.
- **Algorithm change?** yes or no, and why (`CLAUDE.md`, `[ALGO]`).
- **Rollout and undo**, including migrations.
- **Risks and assumptions**: mark each value you chose yourself as *assumed*.

For a trading setup, also the spec card and the pre-registration from `setup-lab`,
sections 1 and 3. Review **before the first backtest**: a rule changed after seeing
results is a new variant, not a better plan.

Ask the user anything only they can decide before round 1. Codex must not decide it.

## 3. The loop

1. `review`. A round can take many minutes: run it in the background and wait for it.
2. Read the last line:

| Result | Meaning | Next |
|---|---|---|
| `REVISE` | a blocker or major finding is open | step 3, then `review` again |
| `CONVERGED` | none is open | settle the minor ones, go to section 4 |
| `ESCALATE` | round limit reached, or the same finding was rejected twice and Codex still holds it | show the user both sides and let them decide |

3. For **every** open finding, minor ones included, check it against the code first.
   - Right: change the plan, then `respond ... fixed`.
   - Wrong: `respond ... rejected`, with evidence. Do not give in to end the loop, and do
     not reject to end it either.

The script refuses a new round while a finding is unanswered, or when something is marked
fixed and the plan did not change. The limit is 5 rounds (`--max-rounds`). Raise it only
if the user asks.

A finding that asks for more scope than the user wanted is not a flaw in the plan: reject
it as out of scope, and list it in the report.

## 4. Close and hand over

- Add a **Review** section to the plan: rounds, model, findings by severity, and each
  rejected one with its reason. The ledger lives in `.local/` and is not committed.
- Tell the user, briefly: what the plan does, what the review changed, what stayed in
  dispute.
- `[ALGO]`, a schema change or a new decision: wait for the user's approval of the plan.
  Anything else: continue, if they asked for the implementation too.
- Then build it: a setup with `setup-lab` from section 4, a backlog task with
  `task-runner` from section 4. If the build shows the plan was wrong in a way that
  matters, stop, fix the plan and run another round.

Convergence means two models found nothing serious left. It is not evidence that a setup
makes money: the backtest, its holdout and `algo-gate` still decide.

## Options and limits

- `--model astra` (default) picks the newest listed Astra from `codex debug models`. An
  exact name such as `gpt-6.3-astra` also works. `--effort high` is the default.
- What Codex reads goes to OpenAI. The reviewer is told to stay out of `.env`,
  `secrets/`, `exports/` and `.local/`, but a read-only sandbox does not enforce that.
- Start over: delete `.local/plan-review/<plan name>/`.
- `round-N.log` in that folder shows what Codex is doing, live, and why a round failed.
