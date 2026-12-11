---
name: review-diff
description: Independent review of the current branch's diff by the reviewer agent, which never edits.
argument-hint: "[base ref, default origin/main]"
context: fork
agent: reviewer
---

Review the diff to `HEAD` from the base ref given, or `origin/main` if none, as
`.claude/skills/karazhan-development/recipes.md` ([Review](../karazhan-development/recipes.md#review)) describes. Base: $ARGUMENTS

Ask first: nothing; report the findings, do not fix them.
