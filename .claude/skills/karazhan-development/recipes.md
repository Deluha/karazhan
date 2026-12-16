# Recipes

## Grep before coding

Before writing a helper, a constant, a test fixture or a message, look for the existing one:

```bash
git grep -n "def <verb>_" -- src tools tests
git grep -n "<CONSTANT_NAME>\|<literal value>"
```

Reuse what you find, or extend it in place. If the established pattern conflicts with the request, flag
it and say so, with both options, before writing code; stop only for an ask-first item.

## The Implementation Decision format

An architectural call (a new module, a protocol, a data shape, a trade-off between two designs) is written
down before it is coded, in the pull request description or in the reply to the owner:

```text
Decision: <what is decided, in one sentence>
Options: <A>, <B> (and why each)
Chosen: <A>, because <reason>
Confidence: high | medium | low, and what would change it
Ask-first: <the item it touches, or "none">
```

Never drop the confidence label. A low-confidence call that touches an ask-first item waits for the owner.

## Orchestration

The main session is the orchestrator: it reads the roadmap and the routed files, writes the brief, gets
the sign-off and integrates. It edits by itself only within the limit of `AGENTS.md` (one file, about
20 changed lines, no ask-first item, no new logic); everything else goes to an agent.

| Agent | Role | Model tier | Effort | Tools |
|---|---|---|---|---|
| `implementer` | Writes code, tests and docs from a complete brief | `sonnet` | high | Read, Grep, Glob, Edit, Write, Bash |
| `reader` | Reads more than three files and returns the conclusion | `haiku` | low | Read, Grep, Glob |
| `reviewer` | Reviews a diff independently; never its author, never edits | `opus` | high | Read, Grep, Glob, Bash |
| `scribe` | Keeps notes outside the repository, never committed | `haiku` | low | Read, Write |

The tiers live only here and in each agent's frontmatter, as aliases, never as dated model identifiers.

A brief for the `implementer` holds: the goal and the acceptance criteria; the files to read and to
change; the pattern to follow (a file and line); the confirmed decisions it must not reopen; the ask-first
items it must not touch; and "run `python tools/verify.py` and report its table".

## Review

Every non-trivial diff gets the `reviewer` agent (`/review-diff`) after the simplicity audit of
[conventions.md](conventions.md#simplicity-audit). Give it the diff range, not your conclusions. Fix its
findings in further commits and ask it again until nothing important remains. Before a phase's pull
request opens, it reviews the whole phase diff.

## The lessons loop

A review finding or a repeated mistake is fixed twice: in the code, and in the cheapest guard that stops it
recurring, in this order: a lint rule, a checker rule or a test, a hook or a permission, one guidance line.
A guard for a rule arrives with the code it guards, not before. Each lesson goes into the pull request's
*Lessons* section with the guard it produced. Prose that a checker comes to enforce is replaced by a
pointer to the checker.
