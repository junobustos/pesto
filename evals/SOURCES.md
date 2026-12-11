# Sources for the memory cases

Each line is a public complaint or benchmark the cases are built from.
The case files cite the URL they come from. Fictional notes only; nothing
here is a person's private data.

- https://www.reddit.com/r/AI_Agents/comments/1v8nlf3/why_decay_is_the_wrong_model_for_agent_memory/ — Facts do not fade like chat; write-time supersession also misfires silently and updates the wrong neighbor.
- https://www.reddit.com/r/AIMemory/comments/1wg4blf/what_should_a_memory_system_preserve_when_a_fact/ — Mem0's old update path dropped details a later question still needed; the previous value has to stay queryable.
- https://www.reddit.com/r/AI_Agents/comments/1r8rj1e/remembering_wrong_is_worse_than_forgetting_wrong/ — Wrong user, wrong time, and wrong source are worse failures than a miss.
- https://www.reddit.com/r/AIMemory/comments/1wdkt44/when_records_conflict_what_combination_of/ — Authority, time, provenance, and supersession should pick the current answer or abstain; a proposal is not a decision.
- https://www.reddit.com/r/Rag/comments/1onzihj/how_does_mem0_work/ — A direct contradiction can be rewritten, but an uncontradicted stale fact stays at the same rank months later.
- https://github.com/mem0ai/mem0/issues/4904 — Mem0 v2 stored both sides of "my name is Alice" then "my name is Bob" and never emitted UPDATE.
- https://github.com/mem0ai/mem0/issues/3441 — With local Ollama, `add(infer=True)` returned no memories because the model did not emit valid JSON.
- https://github.com/mem0ai/mem0/issues/2758 — Ollama integration stored nothing until JSON parsing was loosened for small local models.
- https://docs.mem0.ai/migration/oss-v2-to-v3 — Mem0 v3 keeps the old fact beside the new one and expects ranking to surface the current one.
- https://arxiv.org/abs/2410.10813 — LongMemEval: extraction, multi-session reasoning, knowledge updates, temporal questions, and abstention.
- https://arxiv.org/abs/2402.17753 — LoCoMo: long dialogue recall. Temporal questions and adversarial questions lag; updates are not the focus.
- https://www.reddit.com/r/AI_Agents/comments/1t69u4m/sharing_all_memory_between_agents_is_a_trap/ — One shared pool makes agents contaminate each other; private notes and public facts need different scopes.
- https://www.reddit.com/r/AI_Agents/comments/1tly23u/should_worker_agents_write_memory_directly_a/ — Workers write guesses, duplicates, and private context straight into shared memory.
- https://arxiv.org/abs/2606.29279 — "Manufactured Confidence": consolidation rewrites hedges, hearsay, and sarcasm into flat facts later steps obey.
- https://arxiv.org/abs/2606.24535 — Multi-agent memory fails by leakage, stale propagation, contradictions that both survive, and provenance collapse, including write races.
- https://arxiv.org/abs/2504.19413 — Mem0 paper: extract facts and ADD/UPDATE/DELETE them in a vector store.
- https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f — LLM wiki: the model maintains interlinked markdown and search retrieves those pages instead of a memory system.
- https://aaif.io/blog/karpathys-llm-wiki-as-agent-memory — That wiki pattern is already used as agent memory: compiled pages, not a fresh retrieval over raw notes.
