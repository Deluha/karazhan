---
name: karazhan-development
description: Routes every development task in the Karazhan repository to the one file that holds its detail. Use before changing code, tests, docs, CI or guidance here, and for every commit of a roadmap phase.
---

# Karazhan development

The contract is `AGENTS.md`; this skill holds the detail behind it. Find the task in the table, read the ONE
file it names, and follow it. Scope, codenames, phases and the owner's decisions live in `ROADMAP.md` only.

| Task | Read |
|---|---|
| Writing or changing engine, command or test code: the hard rules in full, the simplicity audit, error handling | [conventions.md](conventions.md) |
| Comments, docstrings, console messages, command-line flags and exit codes | [style.md](style.md) |
| Where code goes: the module map, codenames, naming | [architecture.md](architecture.md) |
| The gates, the verify command, CI workflows, the dependency policy | [qa-and-ci.md](qa-and-ci.md) |
| What each checker, hook and lint rule enforces, and how to add a rule | [checkers.md](checkers.md) |
| Before coding (grep for an existing helper first), recording a decision, delegating to agents, review, the lessons loop | [recipes.md](recipes.md) |
| Changing `AGENTS.md`, `CLAUDE.md` or anything under `.claude/` | [workflows/changing-guidance.md](workflows/changing-guidance.md) |
| Changing what a tower stores: a migration, a table, a column, an index, the meta rows | [workflows/schema-changes.md](workflows/schema-changes.md) |
| Adding or changing a source kind: the protocol, the registry, scanning | [workflows/adding-a-source.md](workflows/adding-a-source.md) |
| Adding or changing a parser or the chunker: the protocol, the registry, versions and staleness | [workflows/adding-a-parser.md](workflows/adding-a-parser.md) |
| Changing what a search returns or its order: query building, ranking, weights, tokenizer, chunking; the golden questions and the baseline | [workflows/retrieval-changes.md](workflows/retrieval-changes.md) |
| Adding or changing an MCP tool: its name, parameters, output, description, notes and size cap | [workflows/adding-an-mcp-tool.md](workflows/adding-an-mcp-tool.md) |

Each later phase adds one workflow file and one row here. Before a guidance change merges, run the prompts
of [evals/evals.json](evals/evals.json) by hand, as `workflows/changing-guidance.md` describes.
