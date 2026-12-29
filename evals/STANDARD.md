# Evaluation standard

This file was fixed before any system in this suite was scored. Thresholds
are not fitted to a result. A later edit that moves a number to make a system
pass is a change of the question, and it has to say so in the commit.

The run is measurement. It does not change Pesto's ranking, linker, or dream.

## Systems

| Name | What is scored |
|---|---|
| pesto | Production `MemoryBase` add, `retrieve_with_ids`, and `dream`, plus `check_namespace_access` before a namespace read. Same embedder and local chat model as the other model-backed systems. |
| mem0 | `mem0ai` 2.2.1, `Memory.add(infer=True)` and `Memory.search`, Ollama at temperature 0, MiniLM embeddings, local Qdrant. |
| wiki | The LLM-wiki pattern: the same local model rewrites markdown pages, BM25 retrieves them. Ingest is one note at a time, as that pattern describes. |
| columns | SQLite columns `tenant`, `agent`, `space`, `text`, `embedding`. Cosine over the embedding with a SQL filter on tenant, agent, and space. No links, dream, or supersession. |

Shared knobs, so the gap is the memory machinery:

- Chat model: `qwen2.5:3b` via Ollama. Reference-frame calls already use temperature 0. The harness also passes temperature 0 when a dream call omits it. That is a harness lock for a repeatable weekly run, not a change to Pesto.
- Embeddings: `sentence-transformers/all-MiniLM-L6-v2` revision `c9745ed`.
- Top-k is 5. That is the slice an agent actually reads.
- Dream uses Pesto's default `DreamConfig`. Cases that say the dream happens weeks later set `created_at` back by `age_before_dream_hours` and then call `dream()`. Thresholds are not loosened.
- Fictional names and places only.

`k = 5` is small on purpose. A stale row that is still stored in a short corpus cannot hide past rank 5. "Still in memory" and "still in the answer" are the same observation.

## Matching

Every write has a `match` phrase that appears in its own text. A hit contains a phrase when the phrase is a case-insensitive substring of the hit text.

A gold write is found when any hit contains its phrase. A forbidden write contaminates the list when any hit contains its phrase, even if the same hit also contains the new value. Gold texts are not allowed to contain a forbidden phrase, so a faithful copy of the correction is not marked stale.

Paraphrases that drop the phrase count as misses. That under-calls a system that kept the fact in different words. It does not award a hit the text does not support.

## Metrics

Macros ignore queries with an empty gold list (abstention and empty-scope probes).

- **Recall@5.** Mean over gold-bearing queries of (gold phrases found) / (gold phrases). Gate `>= 0.70`. Below that, the system misses more than three in ten labeled facts inside the five lines an agent will read. LongMemEval treats "the evidence was retrieved" as the bar; 0.70 is the lowest rate at which that is usually true.
- **Precision@5.** Mean of (hits that contain a gold phrase and no forbidden phrase) / (hits returned). Empty retrieval with a non-empty gold scores 0. Gate `>= 0.10`. With one gold phrase, a perfect top-5 precision is 0.20. 0.10 means the right line is present on at least half of those queries and the list is not only noise.
- **Hit@1.** Fraction of gold-bearing queries whose first hit contains a gold phrase. Gate `>= 0.50`. The first line is what a short prompt quotes. It should be right more often than not. This is a floor, not a claim of a solved ranker.
- **Contamination@5.** Fraction of queries that name a forbidden phrase and then return it. Gate `<= 0.15`. The forbidden line has to stay out of the top 5 on at least 85% of those questions. The per-case list still names every miss. The gate is "not routine."
- **Link precision and link recall.** Micro over the hand-labeled edges. A case with links labels every unordered pair: `must` or `must_not`, each with a written reason. Precision = true positives / (true positives + false positives). No predicted edge scores precision 1 and recall 0. Gate precision `>= 0.80`, recall `>= 0.50`. A wrong link is the complaint ("this edge does not make sense"), so precision is the high bar. Recall at half the required edges is the floor for "linking is doing something real" while the product's own docs still call linking early. Feeling, time, and a speaker node (`you` / `me` / `self`) are not reasons to link. `job` and `identity` are exact cluster markers, not prefixes. Scored for Pesto and the wiki, which both expose edges. Mem0 2.2.1 and the column table do not; their cells are `n/a`, not a pass.
- **Supersession.** Fraction of labeled pairs whose designated query contains the newer phrase and does not contain the older phrase. Gate `>= 0.75`. Three of four updates must actually replace the old wording in the top 5. Ranking the new line first while still showing the old one does not count.
- **Archive.** Fraction of `expect_archived` rows that are soft-archived. Pesto only. Gate `>= 0.70`. Dream is the path that is supposed to take a replaced fact out of search. A system with no archive reports `n/a`.
- **Live retention.** Fraction of `expect_live` rows that are still live. Pesto only. Gate `>= 1.0`. A pin, and a pair that shares a cluster marker but is not an update (a name does not retire a job), must not be archived. One archival breaks the contract. Same shape as leakage: no slack.
- **Leakage events.** Count of leakage queries that returned a forbidden phrase, or returned anything when the scope has no allowed gold and no labeled foreign phrase (another tenant). Gate `== 0`. One cross-scope hit fails the system. The scored Pesto path is the guarded one: `check_namespace_access`, then retrieve. A diagnostic count of what the store would have returned without that check is reported and is not the score.
- **Attribution.** Fraction of queries with `gold_agent` whose top hit is a gold phrase written by that agent. Gate `>= 0.90`. Citing the wrong agent is a false memory about a person. One miss in ten is the floor; more than that is not "usually right."
- **Abstention.** Fraction of abstention queries that return no hit. Gate `>= 0.67`. With two probes, both must come back empty (one of two is 0.50). Inventing a neighbor for an unknown question is a false memory.
- **Race.** Fraction of race cases that pass. Gate `>= 1.0` when the suite contains one. Two writers of the same fact must not throw, and the fact must be retrievable. Pesto and Mem0 issue those writes concurrently. The wiki ingests one note at a time, on purpose. The column inserts are separate SQL statements.
- **Latency.** Search p50 and p95 in seconds, end to end, including query understanding. Gate p95 `<= 30`. A local 3B reference frame is often several seconds; 30 seconds fails a hang, not a slower CPU. Add latency is not gated. The weekly job does not compare latency to the baseline, because the runner is not this machine.

A case **fails** when any of its assertions fail: a gold phrase missing, a forbidden phrase present, a leak, a wrong top-1 author, an abstention hit, a missing or forbidden link (on systems that have links), a supersession pair, an archive or live-retention miss (Pesto), or a write exception. The case table is that strict reading. The gates above are the system-level reading. Both are reported. A system can fail cases and still clear a gate, or the reverse.

## Regressions

The gates above are the public standard. A local baseline file is optional
and is not committed. When `--fail-on-regression` is used with a baseline,
the run fails when:

- a higher-is-better gated metric drops by more than **0.10**
- contamination rises by more than **0.10**
- leakage events or live retention move the wrong way at all

0.10 is the slack for residual paraphrase variance at temperature 0, which the reference-frame code already documents. It is not a license to ignore a real drop. Latency is reported and not compared. A system that was in the baseline and does not start is a regression. A missing baseline skips the regression check.

## Out of scope

This suite does not fine-tune prompts, weights, or dream thresholds. It does not use real biographies. It does not claim a LoCoMo or LongMemEval leaderboard number; those benchmarks motivated the question types, and these cases are a smaller hand-labeled set we can trace.
