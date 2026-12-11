# Workflow: changing guidance

For a change to `AGENTS.md`, `CLAUDE.md` or anything under `.claude/` (the skill, agents, hooks, rules,
settings).

**Ask first.** Every file in scope is on the ask-first list. Show the owner the exact new wording, or the
diff, and wait for confirmation before committing. Unattended, do not change guidance; record the proposal
in the pull request description instead.

1. **Find the one home.** A fact lives in one file: the contract for the rule in short, the routed skill
   file for its detail, `ROADMAP.md` for scope and decisions. Point to it rather than copy it.
2. **Prefer a guard.** If the change states a rule a checker, a lint rule, a hook or a permission could
   enforce, add that guard instead of the prose, or with it (see
   [../recipes.md](../recipes.md#the-lessons-loop)).
3. **Keep the shapes.** The contract stays within its budget (80 lines and 8 KiB each). A new skill
   reference gets exactly one routing row in `SKILL.md`. Path rules under `.claude/rules/` and command
   skills stay pointer-only: they name the routed file and its ask-first gate, nothing more. Agent tiers
   change in the agent's frontmatter and the roles table of `recipes.md` together, as aliases.
4. **Check.** Run `python tools/verify.py`; its `guidance` step runs `tools/check_guidance_integrity.py`.
5. **Run the evals by hand.** In a fresh session, give each prompt of `evals/evals.json` and check that the
   answer reads the expected file and, where marked, stops to ask first. Record the result (passed, or
   which prompt failed and why) in the pull request under *QA gates run*.
6. **Review.** The `reviewer` agent reviews the diff; list the guidance files under *Ask-first items
   touched* in the pull request.
