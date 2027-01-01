# Workflow: changing retrieval

For a change to what a search returns or in which order: query building, the tokenizer, ranking and its
weights, chunking, what is embedded, fusion, reranking, result shaping, the budget. A parser change that alters
passages counts too.

**Ask first.** Every default named above, the golden questions, the baseline after a significant drop, and
the rule that decides what is significant.

1. **Score before.** On the unchanged code, with the real model (`karazhan model pull`), for the bundled set
   and each held-out set:
   `karazhan eval --set tests/evaluation --mode hybrid --json > <scratch>/before-<set>-hybrid.json`, then the
   same with `--set scifact` and `--set nfcorpus` (`karazhan eval pull NAME` fetches each once; both pulls need
   the network). Score `lexical` or `vector` too when the change is in that side, and every mode when it is in
   chunking or result shaping. Always name the mode: without it an evaluation is lexical where the model
   is missing. The offline gate's hashing embedder says nothing of a model's quality. The label `real-model` has
   CI score the changed code only, hybrid against lexical and vector: it does not replace the scores before and
   after.
2. **State the hypothesis.** Which stratum should move, and why. Try variants outside the repository; keep one.
3. **Score after.** The same commands with `--baseline <scratch>/before-<set>-<mode>.json`. A difference
   counts only when its interval leaves out zero. One result can satisfy several answers, so nDCG rises when
   results get longer and can reach 1.0 while an answer is missing: read recall beside it, above all when
   chunk sizes or merging change.
4. **Decide on held-out evidence.** A default changes only when the bundled set gets better and no held-out
   set gets significantly worse. A gain on the bundled set alone is tuning to it. No measurable difference
   means no change: keep the simpler form.
5. **Never fit the questions to the code.** Correct a golden question only when it is wrong whatever the
   retriever does, in a commit of its own, with the scores before and after.
6. **Mind the baseline.** [CONTRIBUTING.md](../../../../CONTRIBUTING.md#qa-gates) says when it moves and
   when it stays; a move goes in the commit that changes the scores.
7. **Mind what goes stale.** A tokenizer change is a migration ([schema-changes.md](schema-changes.md)); a
   chunker or parser change raises its version ([adding-a-parser.md](adding-a-parser.md)); a change to the
   embedded text raises `TEMPLATE_VERSION`, and users must then run `karazhan sync --reembed`.
8. **Check the latency.** `KARAZHAN_LATENCY=1 uv run pytest tests/test_latency.py -s --no-cov`.
9. **Report.** Under *Retrieval scores* in the pull request: a row per mode and set with nDCG at 10 and recall at 10
   before and after, the interval, and the variants tried that did not help. `README.md`
   (*Searching*) and `RELEASE_NOTES.md` say what a user will notice.
