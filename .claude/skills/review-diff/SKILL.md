---
name: review-diff
description: Independent review of the current branch's diff by the reviewer agent, which never edits.
argument-hint: "[base ref, default origin/main]"
context: fork
agent: reviewer
---

Review the diff from `$ARGUMENTS` (or `origin/main`) to `HEAD` as [recipes.md](../karazhan-development/recipes.md#review) describes.

Ask first: nothing; report the findings, do not fix them.
