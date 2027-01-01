# Workflow: adding an MCP tool

For a new tool of the MCP server (Netherspite, `src/karazhan/_netherspite.py`), or a change to the name,
parameters, output or description of one.

**Ask first.** Tool names, descriptions, annotations and schemas are public under the stability policy, and
`ROADMAP.md` (*Netherspite*) records what was decided for them. Show the owner the tool as a client lists it,
with a sample result. A tool that writes, downloads or opens a file is outside v0.1: the server is read-only.

1. **Start from the engine.** A tool calls a method of `Tower` and adds no capability of its own (hard
   rule 9): the Python API and the command line have it first, or in the same pull request. Its work runs
   through `run`, on the one thread that owns the tower.
2. **Prefer fewer tools.** An agent chooses badly between two that are alike: add a parameter to an existing
   tool when the question is the same one.
3. **Describe it for a reader who sees nothing else.** Say what it returns and when to use it in the first
   sentence or two, as clients match on the start and cut the rest. Each parameter has a description and its
   bounds. A tool that returns document text says that it is untrusted. No text from a tower goes into a
   description or into `INSTRUCTIONS`: a document must not speak in Karazhan's name.
4. **Declare the output.** A model with a description for every field. The data must be complete by itself,
   `notice` and `notes` included, as several clients show their model nothing else; the text says the same as
   Markdown.
5. **Keep it under `CAP`.** Name in the result what was left out and how to get it. Cut text only when it is
   over the cap by itself, and mark it `truncated`.
6. **Fail in words.** An expected failure is the engine's `KarazhanError`, which `run` turns into a tool error
   with its message. "Nothing found" is a result with a note, not an error.
7. **Annotate it** read-only, idempotent and closed-world.
8. **Test it** through the SDK's in-process client, in `tests/test_netherspite.py`: the listed tool, a result
   against its schema, each note and error, the cap, and a hostile document. Run that file at the lowest `mcp`
   version too when the change uses more of the SDK ([../qa-and-ci.md](../qa-and-ci.md#dependency-policy)).
9. **Move the docs.** *Serving agents* in `README.md`, `RELEASE_NOTES.md`, and the agent-facing part of
   `SECURITY.md` when what an agent can reach changes.
