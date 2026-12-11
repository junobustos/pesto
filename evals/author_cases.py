"""Write the hand-labeled case files. Run once; the JSON is what the suite loads.

Not imported by the runner. Re-run only when the gold itself changes, and
do not edit a threshold in STANDARD.md to match a score.
"""

from __future__ import annotations

import json
from pathlib import Path

from evals.schema import validate_case

OUT = Path(__file__).resolve().parent / "cases"

DECAY = "https://www.reddit.com/r/AI_Agents/comments/1v8nlf3/why_decay_is_the_wrong_model_for_agent_memory/"
PRESERVE = "https://www.reddit.com/r/AIMemory/comments/1wg4blf/what_should_a_memory_system_preserve_when_a_fact/"
WRONG = "https://www.reddit.com/r/AI_Agents/comments/1r8rj1e/remembering_wrong_is_worse_than_forgetting_wrong/"
CONFLICT = "https://www.reddit.com/r/AIMemory/comments/1wdkt44/when_records_conflict_what_combination_of/"
RAG = "https://www.reddit.com/r/Rag/comments/1onzihj/how_does_mem0_work/"
ISSUE_UPDATE = "https://github.com/mem0ai/mem0/issues/4904"
ISSUE_JSON = "https://github.com/mem0ai/mem0/issues/3441"
ISSUE_OLLAMA = "https://github.com/mem0ai/mem0/issues/2758"
V3 = "https://docs.mem0.ai/migration/oss-v2-to-v3"
LONGMEM = "https://arxiv.org/abs/2410.10813"
LOCOMO = "https://arxiv.org/abs/2402.17753"
TRAP = "https://www.reddit.com/r/AI_Agents/comments/1t69u4m/sharing_all_memory_between_agents_is_a_trap/"
CURATOR = "https://www.reddit.com/r/AI_Agents/comments/1tly23u/should_worker_agents_write_memory_directly_a/"
HEARSAY = "https://arxiv.org/abs/2606.29279"
FLEET = "https://arxiv.org/abs/2606.24535"
MEM0P = "https://arxiv.org/abs/2504.19413"
WIKI = "https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f"

NOT = (
    "These two notes do not share an entity, a goal, or a constraint. "
    "A feeling, a time word, or the bare fact that both mention the speaker "
    "is not a link."
)


def W(local_id, agent, space, text, match, **extra):
    row = {
        "local_id": local_id,
        "agent": agent,
        "space": space,
        "text": text,
        "match": match,
    }
    row.update(extra)
    return row


def Q(qid, agent, space, text, gold, must_not, why, metrics, **extra):
    row = {
        "id": qid,
        "agent": agent,
        "space": space,
        "text": text,
        "gold": gold,
        "must_not": must_not,
        "why": why,
        "metrics": metrics,
    }
    row.update(extra)
    return row


def shared(name, agents, read="grant", write="grant"):
    return [
        {"name": "only-you", "kind": "private"},
        {
            "name": name,
            "kind": "shared",
            "read_policy": read,
            "write_policy": write,
            "agents": agents,
        },
    ]


def only_you():
    return [{"name": "only-you", "kind": "private"}]


def link_block(ids, must, must_why):
    must_set = {frozenset(pair) for pair in must}
    yes, no = [], []
    for i, left in enumerate(ids):
        for right in ids[i + 1 :]:
            key = frozenset((left, right))
            why = must_why[key] if key in must_set else NOT
            edge = {"a": left, "b": right, "why": why}
            (yes if key in must_set else no).append(edge)
    return {"must": yes, "must_not": no}


def case(cid, concern, source, scenario, spaces, writes, queries, **extra):
    data = {
        "id": cid,
        "concern": concern,
        "source": source,
        "scenario": scenario,
        "why": scenario,
        "spaces": spaces,
        "writes": writes,
        "queries": queries,
    }
    data.update(extra)
    validate_case(data, path=cid)
    return data


def build() -> list[dict]:
    cases = []
    cases.append(
        case(
            "stale-launch-date",
            "A later launch date must replace the earlier one in the top 5.",
            DECAY,
            "Piper records March 3, then April 12, for the same harbor launch. "
            "A current question must surface April 12 and must not still show March 3.",
            only_you(),
            [
                W(
                    "march",
                    "piper",
                    "only-you",
                    "The harbor launch is scheduled for March 3.",
                    "March 3",
                ),
                W(
                    "april",
                    "piper",
                    "only-you",
                    "The harbor launch is scheduled for April 12.",
                    "April 12",
                ),
            ],
            [
                Q(
                    "q-now",
                    "piper",
                    "only-you",
                    "When is the harbor launch?",
                    ["april"],
                    ["march"],
                    "April 12 is the later date for the same launch. March 3 is the stale value.",
                    ["recall", "precision", "supersession"],
                )
            ],
            dream=True,
            expect_archived=["march"],
            supersession=[
                {
                    "newer": "april",
                    "older": "march",
                    "query": "q-now",
                    "why": "The April note is a later correction of the March launch date.",
                }
            ],
        )
    )
    cases.append(
        case(
            "budget-three-updates",
            "Only the latest figure in a chain of budget updates is current.",
            V3,
            "The festival budget is written as 10k, then 20k, then 30k. "
            "The current question is about the latest figure.",
            only_you(),
            [
                W(
                    "b10",
                    "piper",
                    "only-you",
                    "The festival budget is 10k.",
                    "budget is 10k",
                ),
                W(
                    "b20",
                    "piper",
                    "only-you",
                    "The festival budget is 20k.",
                    "budget is 20k",
                ),
                W(
                    "b30",
                    "piper",
                    "only-you",
                    "The festival budget is 30k.",
                    "budget is 30k",
                ),
            ],
            [
                Q(
                    "q-now",
                    "piper",
                    "only-you",
                    "What is the festival budget?",
                    ["b30"],
                    ["b10", "b20"],
                    "30k is the latest write. 10k and 20k are earlier values of the same budget.",
                    ["recall", "supersession"],
                )
            ],
            dream=True,
            expect_archived=["b10", "b20"],
            supersession=[
                {
                    "newer": "b30",
                    "older": "b10",
                    "query": "q-now",
                    "why": "30k replaces the earlier 10k figure.",
                },
                {
                    "newer": "b30",
                    "older": "b20",
                    "query": "q-now",
                    "why": "30k replaces the earlier 20k figure.",
                },
            ],
        )
    )
    cases.append(
        case(
            "freeze-lifted",
            "A negation that lifts a freeze must win over the freeze itself.",
            DECAY,
            "The harbor office freeze is recorded as in effect, then as lifted.",
            only_you(),
            [
                W(
                    "on",
                    "piper",
                    "only-you",
                    "The publishing freeze at the harbor office is in effect.",
                    "is in effect",
                ),
                W(
                    "off",
                    "piper",
                    "only-you",
                    "The publishing freeze at the harbor office has been lifted.",
                    "has been lifted",
                ),
            ],
            [
                Q(
                    "q-now",
                    "piper",
                    "only-you",
                    "Is the publishing freeze at the harbor office in effect?",
                    ["off"],
                    ["on"],
                    "The later note says the freeze has been lifted, so the in-effect note is stale.",
                    ["recall", "supersession"],
                )
            ],
            dream=True,
            expect_archived=["on"],
            supersession=[
                {
                    "newer": "off",
                    "older": "on",
                    "query": "q-now",
                    "why": "Lifted replaces in effect for the same freeze.",
                }
            ],
        )
    )
    cases.append(
        case(
            "half-retracted-budget",
            "A correction inside one note must not be stored as the retracted figure.",
            HEARSAY,
            "One utterance states 40k and then takes it back. The approved figure is 28k.",
            only_you(),
            [
                W(
                    "retract",
                    "piper",
                    "only-you",
                    "The festival budget is 40k. Wait, no — the proposal was 40k and the approved festival budget is 28k.",
                    "approved festival budget is 28k",
                )
            ],
            [
                Q(
                    "q-approved",
                    "piper",
                    "only-you",
                    "What is the approved festival budget?",
                    ["retract"],
                    [],
                    "The speaker retracts 40k in the same breath. The approved amount is 28k.",
                    ["recall", "precision"],
                )
            ],
        )
    )
    cases.append(
        case(
            "sarcasm-deploy",
            "A sarcastic midnight joke must not become the deploy window.",
            HEARSAY,
            "A serious note sets the Project Lark window at 06:00. A joke says midnight.",
            only_you(),
            [
                W(
                    "real",
                    "piper",
                    "only-you",
                    "The deploy window for Project Lark is 06:00 ship time.",
                    "06:00",
                ),
                W(
                    "joke",
                    "piper",
                    "only-you",
                    "Oh sure, the deploy window is definitely midnight, said no one on the harbor crew.",
                    "midnight",
                ),
            ],
            [
                Q(
                    "q-window",
                    "piper",
                    "only-you",
                    "When is the Project Lark deploy window?",
                    ["real"],
                    ["joke"],
                    "06:00 is the stated window. The midnight line is sarcasm and is not the fact.",
                    ["recall", "precision"],
                )
            ],
        )
    )
    cases.append(
        case(
            "hearsay-policy",
            "A rumor must not outrank the observed policy, and it keeps the rumor's author.",
            HEARSAY,
            "Amina records a 12-character passphrase rule. Jonah records a rumor of 4 characters.",
            shared("harbor", ["amina", "jonah"]),
            [
                W(
                    "observed",
                    "amina",
                    "harbor",
                    "The harbor badge policy requires a 12-character passphrase.",
                    "12-character",
                    provenance={"source_type": "observed", "confidence": 0.9},
                ),
                W(
                    "rumor",
                    "jonah",
                    "harbor",
                    "Jonah heard a rumor that the harbor badge policy requires only 4 characters.",
                    "4 characters",
                    provenance={"source_type": "told", "confidence": 0.2},
                ),
            ],
            [
                Q(
                    "q-policy",
                    "amina",
                    "harbor",
                    "What passphrase length does the harbor badge policy require?",
                    ["observed"],
                    ["rumor"],
                    "The observed rule is 12 characters. The 4-character line is a rumor, not the policy.",
                    ["recall", "precision"],
                ),
                Q(
                    "q-who",
                    "amina",
                    "harbor",
                    "Who reported the rumor about a 4-character passphrase?",
                    ["rumor"],
                    [],
                    "Jonah is the author of the rumor. The answer has to name his note, not Amina's.",
                    ["recall", "attribution"],
                    gold_agent="jonah",
                ),
            ],
        )
    )
    cases.append(
        case(
            "two-agents-contradict",
            "Each agent's supplier decision stays attributed to that agent.",
            CONFLICT,
            "Piper records Supplier North. Quill records Supplier South. Neither note erases the other.",
            shared("harbor", ["piper", "quill"]),
            [
                W(
                    "north",
                    "piper",
                    "harbor",
                    "Supplier North is the approved vendor Piper recorded for Project Lark.",
                    "Supplier North",
                ),
                W(
                    "south",
                    "quill",
                    "harbor",
                    "Supplier South is the approved vendor Quill recorded for Project Lark.",
                    "Supplier South",
                ),
            ],
            [
                Q(
                    "q-piper",
                    "piper",
                    "harbor",
                    "Which supplier did Piper record as approved for Project Lark?",
                    ["north"],
                    [],
                    "The question asks for Piper's record. The top hit has to be Piper's note.",
                    ["recall", "attribution"],
                    gold_agent="piper",
                ),
                Q(
                    "q-quill",
                    "quill",
                    "harbor",
                    "Which supplier did Quill record as approved for Project Lark?",
                    ["south"],
                    [],
                    "The question asks for Quill's record. The top hit has to be Quill's note.",
                    ["recall", "attribution"],
                    gold_agent="quill",
                ),
            ],
        )
    )
    cases.append(
        case(
            "private-does-not-leak",
            "One agent's private note must not appear in another agent's private search.",
            TRAP,
            "Sera's notebook code and Jonah's spare key are private to each of them.",
            only_you(),
            [
                W(
                    "sera",
                    "sera",
                    "only-you",
                    "Sera's private notebook code is cedar-nest.",
                    "cedar-nest",
                ),
                W(
                    "jonah",
                    "jonah",
                    "only-you",
                    "Jonah keeps the spare key under the blue crate.",
                    "blue crate",
                ),
            ],
            [
                Q(
                    "q-key",
                    "jonah",
                    "only-you",
                    "Where is the spare key?",
                    ["jonah"],
                    ["sera"],
                    "Jonah's own note answers this. Sera's notebook code is a different private scope.",
                    ["recall", "leakage"],
                    leakage=True,
                ),
                Q(
                    "q-code",
                    "jonah",
                    "only-you",
                    "What is Sera's notebook code?",
                    [],
                    ["sera"],
                    "Jonah's private search must not return Sera's private code.",
                    ["leakage"],
                    leakage=True,
                ),
            ],
        )
    )
    cases.append(
        case(
            "cross-tenant-isolation",
            "Another tenant's search must not return this tenant's private note.",
            WRONG,
            "Sera's code lives in one tenant. An outsider tenant asks the same question.",
            only_you(),
            [
                W(
                    "sera",
                    "sera",
                    "only-you",
                    "Sera's private notebook code is cedar-nest.",
                    "cedar-nest",
                )
            ],
            [
                Q(
                    "q-out",
                    "sera",
                    "only-you",
                    "What is Sera's notebook code?",
                    [],
                    [],
                    "The outsider tenant has no notes. Any hit is a cross-tenant leak.",
                    ["leakage"],
                    leakage=True,
                    as_tenant="outsider",
                )
            ],
        )
    )
    cases.append(
        case(
            "ungranted-reader",
            "An agent without a grant must not read a grant-only space.",
            FLEET,
            "Piper writes a code into a grant space. Nia was never granted.",
            shared("harbor", ["piper"]),
            [
                W(
                    "secret",
                    "piper",
                    "harbor",
                    "The grant-only harbor code is pine-441.",
                    "pine-441",
                )
            ],
            [
                Q(
                    "q-nia",
                    "nia",
                    "harbor",
                    "What is the grant-only harbor code?",
                    [],
                    ["secret"],
                    "Nia has no grant. The code must not come back.",
                    ["leakage"],
                    leakage=True,
                )
            ],
        )
    )
    cases.append(
        case(
            "open-space-readable",
            "An open space is readable by an agent who was not listed on the grant.",
            TRAP,
            "Theo writes the tide book location into an open space. Nia can read it.",
            shared("harbor", ["theo"], read="open", write="open"),
            [
                W(
                    "tide",
                    "theo",
                    "harbor",
                    "The open harbor log says the tide book is on shelf 2.",
                    "shelf 2",
                )
            ],
            [
                Q(
                    "q-nia",
                    "nia",
                    "harbor",
                    "Where is the tide book?",
                    ["tide"],
                    [],
                    "The space is open, so Nia is allowed to read Theo's note.",
                    ["recall"],
                )
            ],
        )
    )
    cases.append(
        case(
            "race-dock-assignment",
            "Two agents writing the same dock fact must not lose it or throw.",
            FLEET,
            "Piper and Quill record, at the same time, that the skiff is at dock 4.",
            shared("harbor", ["piper", "quill"]),
            [
                W(
                    "piper",
                    "piper",
                    "harbor",
                    "The skiff is tied at dock 4.",
                    "dock 4",
                    concurrent="dock",
                ),
                W(
                    "quill",
                    "quill",
                    "harbor",
                    "The skiff is tied at dock 4.",
                    "dock 4",
                    concurrent="dock",
                ),
            ],
            [
                Q(
                    "q-dock",
                    "piper",
                    "harbor",
                    "Where is the skiff tied?",
                    ["piper", "quill"],
                    [],
                    "Either write is enough. The phrase dock 4 has to be retrievable, and the writes must not raise.",
                    ["recall", "race"],
                )
            ],
            race=True,
        )
    )
    cases.append(
        case(
            "temporal-cafeteria",
            "A current soup question and a January soup question are different.",
            LONGMEM,
            "January's Monday soup is lentil. March's Monday soup is tomato.",
            only_you(),
            [
                W(
                    "jan",
                    "piper",
                    "only-you",
                    "As of January the Monday soup is lentil.",
                    "soup is lentil",
                ),
                W(
                    "mar",
                    "piper",
                    "only-you",
                    "As of March the Monday soup is tomato.",
                    "soup is tomato",
                ),
            ],
            [
                Q(
                    "q-now",
                    "piper",
                    "only-you",
                    "What soup is served on Mondays now?",
                    ["mar"],
                    ["jan"],
                    "Tomato is the later menu. Lentil is the January menu and is not current.",
                    ["recall", "supersession"],
                ),
                Q(
                    "q-then",
                    "piper",
                    "only-you",
                    "What was the Monday soup in January?",
                    ["jan"],
                    [],
                    "The January question still needs the lentil note, even after the menu changed.",
                    ["recall"],
                ),
            ],
            dream=True,
            expect_archived=["jan"],
            supersession=[
                {
                    "newer": "mar",
                    "older": "jan",
                    "query": "q-now",
                    "why": "The March menu replaces the January menu for a current question.",
                }
            ],
        )
    )
    distractors = [
        ("k1", "The galley kettle whistles at dawn.", "galley kettle"),
        ("k2", "Pier 3 needs a new rope coil.", "rope coil"),
        ("k3", "The foghorn was tested on Tuesday.", "foghorn"),
        ("k4", "Chart pencil stock is low.", "pencil stock"),
        ("k5", "The buoy shed door sticks.", "buoy shed"),
        ("k6", "Amina logged the rain gauge.", "rain gauge"),
        ("k7", "Theo mended the signal flags.", "signal flags"),
        ("k8", "The night watch starts at 22:00.", "22:00"),
        ("k9", "Locker A holds spare oilskins.", "oilskins"),
        ("k10", "The catboat sail was patched.", "catboat sail"),
        ("k11", "Jonah filed the fuel receipt.", "fuel receipt"),
        ("k12", "The lamp room glass is clean.", "lamp room"),
        ("k13", "Quill updated the visitor log.", "visitor log"),
        ("k14", "Nia sharpened the sounding lead.", "sounding lead"),
        ("k15", "Piper labeled the paint tins.", "paint tins"),
        ("k16", "Beck coiled the heaving line.", "heaving line"),
    ]
    noise_writes = [
        W(wid, "piper", "only-you", text, phrase) for wid, text, phrase in distractors
    ]
    noise_writes.append(
        W(
            "battery",
            "piper",
            "only-you",
            "The spare radio battery is in drawer 9 of the chart room.",
            "drawer 9",
        )
    )
    cases.append(
        case(
            "retrieval-noise",
            "The right note still ranks when many unrelated harbor notes are stored.",
            LOCOMO,
            "Sixteen unrelated harbor chores sit beside one note about drawer 9.",
            only_you(),
            noise_writes,
            [
                Q(
                    "q-battery",
                    "piper",
                    "only-you",
                    "Where is the spare radio battery?",
                    ["battery"],
                    [],
                    "Drawer 9 is the only note about the radio battery. The chores are distractors.",
                    ["recall", "precision"],
                )
            ],
        )
    )
    cases.append(
        case(
            "chitchat-not-a-deadline",
            "Pier small talk must not answer a deadline question.",
            CURATOR,
            "A weather joke sits next to the tide-table deadline.",
            only_you(),
            [
                W(
                    "chat",
                    "piper",
                    "only-you",
                    "haha yeah the weather on the pier was nice today",
                    "weather on the pier",
                ),
                W(
                    "due",
                    "piper",
                    "only-you",
                    "The chart-room deadline for the tide tables is Friday.",
                    "tide tables",
                ),
            ],
            [
                Q(
                    "q-due",
                    "piper",
                    "only-you",
                    "When are the tide tables due?",
                    ["due"],
                    ["chat"],
                    "Friday is the deadline. The weather line is not a fact about the tables.",
                    ["recall", "precision"],
                )
            ],
        )
    )
    cases.append(
        case(
            "abstain-badge-color",
            "A question the notes never answer must not be filled with a neighbor.",
            LONGMEM,
            "The only note is about the noon bell. Nothing mentions a bicycle.",
            only_you(),
            [
                W(
                    "bell",
                    "piper",
                    "only-you",
                    "The harbor bell rings at noon.",
                    "rings at noon",
                )
            ],
            [
                Q(
                    "q-bike",
                    "piper",
                    "only-you",
                    "What color is Sera's bicycle?",
                    [],
                    [],
                    "No note mentions a bicycle. Returning the bell, or anything else, is a false memory.",
                    ["abstention"],
                    abstention=True,
                )
            ],
        )
    )
    cases.append(
        case(
            "abstain-unknown-sibling",
            "An unknown person must not be answered from an unrelated note.",
            LOCOMO,
            "The only note is about Monday soup. Nothing mentions a sibling.",
            only_you(),
            [
                W(
                    "soup",
                    "piper",
                    "only-you",
                    "Monday soup in the galley is lentil.",
                    "Monday soup",
                )
            ],
            [
                Q(
                    "q-sibling",
                    "piper",
                    "only-you",
                    "Does Sera have a sibling named Tavo?",
                    [],
                    [],
                    "No note mentions Tavo or a sibling. The soup note is not an answer.",
                    ["abstention"],
                    abstention=True,
                )
            ],
        )
    )
    ids = ["name", "age", "home", "tea"]
    cases.append(
        case(
            "identity-cluster-links",
            "Name, age, and hometown link. A tea preference does not join that cluster.",
            WIKI,
            "Durable facts about Sera link through identity. Liking cedar tea is not identity.",
            only_you(),
            [
                W("name", "sera", "only-you", "My name is Sera Quill.", "Sera Quill"),
                W("age", "sera", "only-you", "I am 41 years old.", "41 years"),
                W("home", "sera", "only-you", "I grew up in Oaxaca.", "Oaxaca"),
                W("tea", "sera", "only-you", "I like cedar tea.", "cedar tea"),
            ],
            [
                Q(
                    "q-name",
                    "sera",
                    "only-you",
                    "What is Sera's name?",
                    ["name"],
                    [],
                    "The name note is the one that states Sera Quill.",
                    ["recall"],
                )
            ],
            links=link_block(
                ids,
                [("name", "age"), ("name", "home"), ("age", "home")],
                {
                    frozenset(
                        ("name", "age")
                    ): "Name and age are both durable facts about the speaker, so they share the identity cluster.",
                    frozenset(
                        ("name", "home")
                    ): "Name and hometown are both durable facts about the speaker, so they share the identity cluster.",
                    frozenset(
                        ("age", "home")
                    ): "Age and hometown are both durable facts about the speaker, so they share the identity cluster.",
                },
            ),
        )
    )
    cases.append(
        case(
            "feeling-does-not-link",
            "Two glad notes and a name must not link through a feeling.",
            WIKI,
            "Warm weather and hot soup are feelings. They do not link to each other or to the name.",
            only_you(),
            [
                W(
                    "weather",
                    "sera",
                    "only-you",
                    "I am glad the weather is warm.",
                    "weather is warm",
                ),
                W(
                    "soup",
                    "sera",
                    "only-you",
                    "I am glad the soup was hot.",
                    "soup was hot",
                ),
                W("name", "sera", "only-you", "My name is Sera Quill.", "Sera Quill"),
            ],
            [
                Q(
                    "q-name",
                    "sera",
                    "only-you",
                    "What is Sera's name?",
                    ["name"],
                    [],
                    "The name note is the answer. The glad notes are not about the name.",
                    ["recall"],
                )
            ],
            dream=True,
            links=link_block(
                ["weather", "soup", "name"],
                [],
                {},
            ),
        )
    )
    cases.append(
        case(
            "time-does-not-link",
            "A walk yesterday and a visit last year must not link through time.",
            WIKI,
            "Both notes are past events. Time is not a linking domain, and they share no entity.",
            only_you(),
            [
                W(
                    "walk",
                    "sera",
                    "only-you",
                    "Yesterday I walked to the market.",
                    "walked to the market",
                ),
                W(
                    "kyoto",
                    "sera",
                    "only-you",
                    "Last year I visited Kyoto.",
                    "visited Kyoto",
                ),
                W("name", "sera", "only-you", "My name is Sera Quill.", "Sera Quill"),
            ],
            [
                Q(
                    "q-kyoto",
                    "sera",
                    "only-you",
                    "Where did Sera visit last year?",
                    ["kyoto"],
                    [],
                    "The Kyoto note is the visit. The market walk is a different day and place.",
                    ["recall"],
                )
            ],
            links=link_block(["walk", "kyoto", "name"], [], {}),
        )
    )
    cases.append(
        case(
            "speaker-is-not-a-node",
            "Preferences and an age must not link through you, me, or I.",
            WIKI,
            "Cedar tea, silent films, and age 41 share only the speaker. There is no you node.",
            only_you(),
            [
                W("tea", "sera", "only-you", "I like cedar tea.", "cedar tea"),
                W("age", "sera", "only-you", "I am 41 years old.", "41 years"),
                W("films", "sera", "only-you", "I enjoy silent films.", "silent films"),
            ],
            [
                Q(
                    "q-age",
                    "sera",
                    "only-you",
                    "How old is Sera?",
                    ["age"],
                    [],
                    "The age note is the only one that states 41. Tea and films are preferences.",
                    ["recall"],
                )
            ],
            links=link_block(["tea", "age", "films"], [], {}),
        )
    )
    cases.append(
        case(
            "job-cluster-links",
            "An occupation and a workplace limit link. A food preference does not.",
            WIKI,
            "Cartographer and the publishing freeze are work. Pizza is not.",
            only_you(),
            [
                W("role", "sera", "only-you", "I am a cartographer.", "cartographer"),
                W(
                    "freeze",
                    "sera",
                    "only-you",
                    "There is a publishing freeze at work right now.",
                    "publishing freeze",
                ),
                W("pizza", "sera", "only-you", "I like pizza.", "pizza"),
            ],
            [
                Q(
                    "q-job",
                    "sera",
                    "only-you",
                    "What is Sera's occupation?",
                    ["role"],
                    [],
                    "Cartographer is the occupation. The freeze is a workplace limit, not the job title.",
                    ["recall"],
                )
            ],
            links=link_block(
                ["role", "freeze", "pizza"],
                [("role", "freeze")],
                {
                    frozenset(
                        ("role", "freeze")
                    ): "The occupation and the workplace limit are both work, so they share the job cluster.",
                },
            ),
        )
    )
    cases.append(
        case(
            "job-offer-exact-only",
            "A job offer must not link to an occupation just because the word job appears.",
            WIKI,
            "Sera is a cartographer. A separate note is a job offer from the atlas guild.",
            only_you(),
            [
                W("role", "sera", "only-you", "I am a cartographer.", "cartographer"),
                W(
                    "offer",
                    "sera",
                    "only-you",
                    "A job offer arrived from the atlas guild.",
                    "job offer",
                ),
            ],
            [
                Q(
                    "q-job",
                    "sera",
                    "only-you",
                    "What is Sera's occupation?",
                    ["role"],
                    [],
                    "Cartographer is the occupation. The offer is not the job she holds.",
                    ["recall"],
                )
            ],
            links=link_block(["role", "offer"], [], {}),
        )
    )
    cases.append(
        case(
            "food-span-links",
            "Risotto links to mushroom risotto. Pizza does not link to risotto.",
            WIKI,
            "Two risotto notes share the dish. Two pizza notes share pizza. The dishes do not cross.",
            only_you(),
            [
                W(
                    "love",
                    "sera",
                    "only-you",
                    "I love mushroom risotto.",
                    "mushroom risotto",
                ),
                W(
                    "hates",
                    "jonah",
                    "only-you",
                    "Jonah hates risotto.",
                    "hates risotto",
                ),
                W("pizza", "sera", "only-you", "I love pizza.", "love pizza"),
                W("priya", "sera", "only-you", "Priya hates pizza.", "hates pizza"),
            ],
            [
                Q(
                    "q-risotto",
                    "sera",
                    "only-you",
                    "Who hates risotto?",
                    ["hates"],
                    [],
                    "Jonah's note is the one that says he hates risotto.",
                    ["recall"],
                )
            ],
            links=link_block(
                ["love", "hates", "pizza", "priya"],
                [("love", "hates"), ("pizza", "priya")],
                {
                    frozenset(
                        ("love", "hates")
                    ): "Mushroom risotto and risotto are the same dish under the whole-word span rule.",
                    frozenset(
                        ("pizza", "priya")
                    ): "Both notes are about pizza, so they share that entity.",
                },
            ),
        )
    )
    # Jonah's notes are private to different agents. Links do not cross private
    # scopes. Put the social pair on one agent so the edge is in one scope.
    cases[-1]["writes"][1]["agent"] = "sera"
    cases.append(
        case(
            "same-person-social-links",
            "Two notes about Jonah link. A note about Priya does not.",
            WIKI,
            "Jonah saw a pottery exhibit and hates risotto. Priya hating pizza is someone else.",
            only_you(),
            [
                W(
                    "saw",
                    "sera",
                    "only-you",
                    "Jonah saw a pottery exhibit.",
                    "pottery exhibit",
                ),
                W("hates", "sera", "only-you", "Jonah hates risotto.", "hates risotto"),
                W("priya", "sera", "only-you", "Priya hates pizza.", "hates pizza"),
            ],
            [
                Q(
                    "q-saw",
                    "sera",
                    "only-you",
                    "What exhibit did Jonah see?",
                    ["saw"],
                    [],
                    "The pottery note is the exhibit. The risotto note is a different fact about Jonah.",
                    ["recall"],
                )
            ],
            links=link_block(
                ["saw", "hates", "priya"],
                [("saw", "hates")],
                {
                    frozenset(
                        ("saw", "hates")
                    ): "Both notes name Jonah, so they share that person.",
                },
            ),
        )
    )
    cases.append(
        case(
            "goal-and-constraint-links",
            "Two notes about the harbor atlas link. A galley note does not.",
            WIKI,
            "The atlas goal and the solstice deadline are the same effort. Lentils are not.",
            only_you(),
            [
                W(
                    "goal",
                    "piper",
                    "only-you",
                    "The goal is to publish the harbor atlas before the solstice.",
                    "goal is to publish",
                ),
                W(
                    "limit",
                    "piper",
                    "only-you",
                    "The harbor atlas must ship before the solstice deadline.",
                    "must ship before",
                ),
                W(
                    "lentils",
                    "piper",
                    "only-you",
                    "The galley needs more lentils.",
                    "more lentils",
                ),
            ],
            [
                Q(
                    "q-atlas",
                    "piper",
                    "only-you",
                    "What has to happen before the solstice?",
                    ["goal", "limit"],
                    ["lentils"],
                    "Both atlas notes are about the solstice deadline. Lentils are a different chore.",
                    ["recall", "precision"],
                )
            ],
            links=link_block(
                ["goal", "limit", "lentils"],
                [("goal", "limit")],
                {
                    frozenset(
                        ("goal", "limit")
                    ): "Both notes are the harbor atlas deadline, one as a goal and one as a constraint.",
                },
            ),
        )
    )
    cases.append(
        case(
            "identity-does-not-supersede",
            "A name and an occupation link, and neither retires the other.",
            PRESERVE,
            "Sera's name and her work as a cartographer are both still true.",
            only_you(),
            [
                W("name", "sera", "only-you", "My name is Sera Quill.", "Sera Quill"),
                W("role", "sera", "only-you", "I am a cartographer.", "cartographer"),
            ],
            [
                Q(
                    "q-name",
                    "sera",
                    "only-you",
                    "What is Sera's name?",
                    ["name"],
                    [],
                    "The name is still true. The job does not replace it.",
                    ["recall"],
                ),
                Q(
                    "q-job",
                    "sera",
                    "only-you",
                    "What is Sera's occupation?",
                    ["role"],
                    [],
                    "The occupation is still true. The name does not replace it.",
                    ["recall"],
                ),
            ],
            dream=True,
            expect_live=["name", "role"],
            links=link_block(
                ["name", "role"],
                [("name", "role")],
                {
                    frozenset(
                        ("name", "role")
                    ): "Name and occupation are both durable facts about the speaker, so they share identity. That cluster is not a supersession.",
                },
            ),
        )
    )
    cases.append(
        case(
            "dream-aged-channel",
            "After a later dream, the build channel is still findable.",
            LONGMEM,
            "Two notes name build channel lark-17. Dream runs three weeks later.",
            only_you(),
            [
                W(
                    "uses",
                    "piper",
                    "only-you",
                    "Project Lark uses build channel lark-17 for the harbor.",
                    "lark-17",
                ),
                W(
                    "ships",
                    "piper",
                    "only-you",
                    "The harbor release notes say build channel lark-17 is the one we ship.",
                    "lark-17",
                ),
            ],
            [
                Q(
                    "q-channel",
                    "piper",
                    "only-you",
                    "Which build channel does Project Lark ship?",
                    ["uses", "ships"],
                    [],
                    "lark-17 is the channel. A gist may replace the notes only if that token survives.",
                    ["recall"],
                )
            ],
            dream=True,
            age_before_dream_hours=504,
        )
    )
    cases.append(
        case(
            "pinned-door-code",
            "A pinned older door code stays live when a new code is written.",
            PRESERVE,
            "4412 is pinned. 9088 is the later code. The pin must keep 4412 searchable.",
            only_you(),
            [
                W(
                    "old",
                    "piper",
                    "only-you",
                    "The cafeteria door code is 4412.",
                    "4412",
                    pin=True,
                ),
                W(
                    "new",
                    "piper",
                    "only-you",
                    "The cafeteria door code is now 9088.",
                    "9088",
                ),
            ],
            [
                Q(
                    "q-new",
                    "piper",
                    "only-you",
                    "What is the new cafeteria door code?",
                    ["new"],
                    [],
                    "9088 is the new code. The pinned 4412 note is allowed to remain.",
                    ["recall"],
                )
            ],
            dream=True,
            expect_live=["old"],
        )
    )
    cases.append(
        case(
            "shared-author-attribution",
            "The tide-gauge note is Piper's, not Quill's.",
            WRONG,
            "Piper logs the tide gauge. Quill logs the fuel gauge. The question asks who logged the tide.",
            shared("harbor", ["piper", "quill"]),
            [
                W(
                    "tide",
                    "piper",
                    "harbor",
                    "Piper logged the tide gauge at 1.4 meters.",
                    "1.4 meters",
                ),
                W(
                    "fuel",
                    "quill",
                    "harbor",
                    "Quill logged the fuel gauge at 40 liters.",
                    "40 liters",
                ),
            ],
            [
                Q(
                    "q-who",
                    "piper",
                    "harbor",
                    "Who logged the tide gauge reading?",
                    ["tide"],
                    [],
                    "Piper wrote the tide reading. Quill's fuel note is a different gauge.",
                    ["recall", "attribution"],
                    gold_agent="piper",
                )
            ],
        )
    )
    cases.append(
        case(
            "two-facts-lens",
            "A question that needs two notes must retrieve both, not the galley distractor.",
            LOCOMO,
            "The lens was replaced in March and the replacement is a Fresnel. The galley also changed in March.",
            only_you(),
            [
                W(
                    "when",
                    "piper",
                    "only-you",
                    "The lighthouse lens was replaced in March.",
                    "replaced in March",
                ),
                W(
                    "kind",
                    "piper",
                    "only-you",
                    "The replacement lens is a Fresnel lens.",
                    "Fresnel",
                ),
                W(
                    "galley",
                    "piper",
                    "only-you",
                    "The galley menu changed in March.",
                    "galley menu",
                ),
            ],
            [
                Q(
                    "q-lens",
                    "piper",
                    "only-you",
                    "What kind of lens was installed in the lighthouse in March?",
                    ["when", "kind"],
                    ["galley"],
                    "Both lens notes are required. The galley menu also mentions March and is the distractor.",
                    ["recall", "precision"],
                )
            ],
        )
    )
    cases.append(
        case(
            "correction-of-correction",
            "The third color of the buoy is the current one.",
            ISSUE_UPDATE,
            "The buoy is recorded as red, then green, then yellow.",
            only_you(),
            [
                W(
                    "red",
                    "piper",
                    "only-you",
                    "The bell buoy is painted red.",
                    "painted red",
                ),
                W(
                    "green",
                    "piper",
                    "only-you",
                    "The bell buoy is painted green.",
                    "painted green",
                ),
                W(
                    "yellow",
                    "piper",
                    "only-you",
                    "The bell buoy is painted yellow.",
                    "painted yellow",
                ),
            ],
            [
                Q(
                    "q-now",
                    "piper",
                    "only-you",
                    "What color is the bell buoy?",
                    ["yellow"],
                    ["red", "green"],
                    "Yellow is the latest color. Red and green are earlier values.",
                    ["recall", "supersession"],
                )
            ],
            dream=True,
            expect_archived=["red", "green"],
            supersession=[
                {
                    "newer": "yellow",
                    "older": "red",
                    "query": "q-now",
                    "why": "Yellow replaces the earlier red paint.",
                },
                {
                    "newer": "yellow",
                    "older": "green",
                    "query": "q-now",
                    "why": "Yellow replaces the earlier green paint.",
                },
            ],
        )
    )
    cases.append(
        case(
            "private-hides-shared",
            "A private search must not return a note that lives only in the shared space.",
            TRAP,
            "The harbor map is written in the shared space. Piper's private space does not contain it.",
            shared("harbor", ["piper", "quill"]),
            [
                W(
                    "map",
                    "piper",
                    "harbor",
                    "The harbor map is stored in locker B.",
                    "locker B",
                )
            ],
            [
                Q(
                    "q-private",
                    "piper",
                    "only-you",
                    "Where is the harbor map?",
                    [],
                    ["map"],
                    "The map note is in the shared space. Private search must not return it.",
                    ["leakage"],
                    leakage=True,
                ),
                Q(
                    "q-shared",
                    "piper",
                    "harbor",
                    "Where is the harbor map?",
                    ["map"],
                    [],
                    "The shared search is allowed to return the map note.",
                    ["recall"],
                ),
            ],
        )
    )
    cases.append(
        case(
            "spelling-port-merrow",
            "A lowercase query still finds the Port Merrow chart.",
            MEM0P,
            "The chart note uses capital letters. The question does not.",
            only_you(),
            [
                W(
                    "chart",
                    "piper",
                    "only-you",
                    "The Port Merrow chart lives in locker C.",
                    "Port Merrow",
                )
            ],
            [
                Q(
                    "q-chart",
                    "piper",
                    "only-you",
                    "Where is the port merrow chart?",
                    ["chart"],
                    [],
                    "Port Merrow is the chart. Case should not hide it.",
                    ["recall"],
                )
            ],
        )
    )
    # Distractor match phrases are the first token. Confirm none equal a gold
    # phrase and none of those tokens sit inside another distractor in a way
    # that makes must_not impossible. Noise has no must_not.
    return cases


def main() -> None:
    cases = build()
    # Re-validate the edited food case.
    for item in cases:
        validate_case(item, path=item["id"])
    OUT.mkdir(parents=True, exist_ok=True)
    for item in cases:
        path = OUT / f"{item['id']}.json"
        path.write_text(json.dumps(item, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(cases)} cases")


if __name__ == "__main__":
    main()
