# The RAG triad: context relevance, groundedness, answer relevance

The RAG triad is three LLM-judged checks that together cover the whole path from query to answer. The term comes from TruLens. Ragas and DeepEval offer the same checks under different names.

```
 query ──► retrieve ──► contexts ──► generate ──► answer
   │           │            │                        │
   │           └─ (1) context relevance ─────────────┤
   │                        │                        │
   │                        └── (2) groundedness ────┤
   │                                                 │
   └──────────── (3) answer relevance ───────────────┘
```

| # | Metric | Question it answers | Fails when |
| :--- | :--- | :--- | :--- |
| 1 | **Context relevance** | Is each retrieved chunk useful for the query? | Retrieval returns noise or the wrong documents |
| 2 | **Groundedness** (faithfulness) | Is every claim in the answer supported by the contexts? | The model hallucinates or uses outside knowledge |
| 3 | **Answer relevance** | Does the answer address what the user asked? | The answer is accurate but off-topic or evasive |

Each one catches a failure the other two miss. A perfect answer-relevance score says nothing about whether the answer is true.

## Triad vs evals vs triage

- **Evals** is the umbrella: any systematic testing with cases, a scoring method and thresholds.
- **The RAG triad** is one set of three LLM-judged metrics you can use inside evals. It is reference-free, so it needs no golden labels, and it covers the final answer.
- **Triage** is not an eval term. It is this repo's name for the DBRE incident flow, so `evals/test_triage_gate.py` tests the `RelevanceCheck` gate in that flow.

The current evals compare the gate's choices (Jira IDs, playbook, scope) to golden labels. They are cheap and exact but never look at the synthesized answer. The triad fills that gap, at the cost of extra judge calls and noisier scores. Use both. The full comparison table is in `llm-evals-guide.md` section 6.

---

## 1. Parameters per function

Every judge call has three kinds of parameters: the **metric inputs** (what is judged), the **judge settings** (who judges and how), and the **outputs**. Section 1.1 and 1.2 cover the first and last, 1.3 the middle one.

### 1.1 Inputs, per function

**Context relevance**: is a retrieved chunk useful for the query?

| Parameter | Type | Required | Meaning |
| :--- | :--- | :--- | :--- |
| `query` | str | yes | The question sent to the retriever. If you rewrite queries, use the rewritten one |
| `context` | str | yes | The text of **one** chunk. Call the judge once per chunk |
| `criteria` | str | no | Extra rubric, such as "only count chunks about the same database engine" |
| aggregation | code | yes | How per-chunk scores combine: mean, min, or precision@k. This is your code, not the judge's |

**Groundedness**: is every claim in the answer supported by the context?

| Parameter | Type | Required | Meaning |
| :--- | :--- | :--- | :--- |
| `contexts` | list[str] | yes | Exactly the chunks the generator saw, after any gate. Judging against other chunks gives false results |
| `answer` | str | yes | The generated answer |
| `allowed_ids` | list[str] | no | IDs and URLs the answer may cite, for a citation check (this repo's Jira IDs and Confluence URLs) |
| granularity | claim or sentence | yes | Split the answer into claims and judge each one. Judging the whole answer in one shot is less reliable |

**Answer relevance**: does the answer address the question?

| Parameter | Type | Required | Meaning |
| :--- | :--- | :--- | :--- |
| `query` | str | yes | The user's original question |
| `answer` | str | yes | The generated answer |
| `criteria` | str | no | Extra rubric, such as "a runbook step counts as an answer" |

Answer relevance deliberately gets **no contexts**. That keeps it independent of retrieval, so it can't be fooled by a faithful answer to the wrong question.

Capture `query`, `contexts` (after any gate or filter) and `answer` for every request, and you can compute all three.

### 1.2 Outputs, per function

All three should return the same envelope, so results can be stored and compared in one table.

| Field | Type | Meaning |
| :--- | :--- | :--- |
| `reasoning` | str | The judge's chain of thought. Put it **before** the score in the schema, so the score follows from it |
| `score` | float 0-1 | The judge's raw 0-3 (or yes/no) rating, normalized in code |
| `details` | list | Per-item results, which differ by metric (table below) |
| `passed` | bool | Computed **in code** from your threshold. Never ask the judge to decide pass or fail |
| `judge` | object | Provider, model, temperature or effort, and prompt version, so every score is traceable |
| `latency_ms`, `tokens` | numbers | For cost and speed comparisons across judges |

| Metric | `details` holds |
| :--- | :--- |
| Context relevance | One entry per chunk: chunk ID, score, one-line reason. Aggregate score is the mean (or min) of these |
| Groundedness | One entry per claim: claim text, `supported` bool, the supporting quote or `null`. Plus `unsupported_claims` and a citation check against `allowed_ids` |
| Answer relevance | Which parts of the question the answer covered and which it missed |

```python
class JudgeResult(BaseModel):
    reasoning: str            # first, so the model reasons before it scores
    score: float              # 0-1
    details: list[dict] = []  # per chunk or per claim
    # filled in by your code, not by the judge:
    passed: bool = False
    judge: dict = {}          # {"provider": ..., "model": ..., "prompt_version": ...}
```

### 1.3 Judge settings (the same for all three functions)

These are not part of the metric, but every function needs them:

| Parameter | Meaning | In this repo |
| :--- | :--- | :--- |
| LLM provider | Which vendor runs the judge (Gemini, Claude, OpenAI) | `provider=` on `ask_llm`, else `$LLM_PROVIDER` |
| Judge model | The exact model, pinned and recorded with the results | `model=` on `ask_llm` |
| Temperature or effort | Keep it low for repeatable scores. Claude ignores `temperature`, so use `CLAUDE_EFFORT` | `temperature=` / `CLAUDE_EFFORT` |
| Score range | The raw scale the judge uses before normalizing, such as 0-3 | In the prompt and schema |
| Prompt version | A label for the rubric text, so a prompt change doesn't silently shift scores | Your own constant |

In TruLens the provider is an object (for example `OpenAI()`) and each feedback function is a method on it. In Ragas you pass a wrapped LLM to the metric. The provider is how the library knows which judge to call.

### 1.4 What the libraries call these

| Metric | TruLens function | TruLens inputs | Ragas metric | Ragas inputs |
| :--- | :--- | :--- | :--- | :--- |
| Context relevance | `context_relevance_with_cot_reasons` | `question`, `context` | not confirmed (see note) | not confirmed |
| Groundedness | `groundedness_measure_with_cot_reasons` | `source`, `statement` | `Faithfulness` | `user_input`, `response`, `retrieved_contexts` |
| Answer relevance | `relevance_with_cot_reasons` | `prompt`, `response` | `ResponseRelevancy` | `user_input`, `response`, plus an **embedding model** |

- The TruLens context-relevance and relevance functions also take `criteria`, `min_score_val` (default 0), `max_score_val` (default 3) and `temperature` (default 0.0). They return a float and a dict of reasons. I couldn't confirm the extra parameters of the groundedness function, so check the TruLens reference page.
- Ragas `ResponseRelevancy` works differently from a plain judge: it generates questions back from the answer and averages their embedding similarity to the original question. That is why it needs an embedding model as well as an LLM.
- I couldn't confirm Ragas's context-relevance metric or its parameters from the docs. `context_precision` is the closest known metric, and it uses a reference answer, so treat the mapping as unverified.
- Ragas's API has changed across versions (`SingleTurnSample` in v0.2, collections-based metrics by v0.4), so pin the version and check its docs.

---

## 2. Where each one sits in the pipeline

```
user query
   │
   ▼
retrieve (vector DB) ──► [1] context relevance ──► drop or flag weak chunks
   │
   ▼
generate answer
   │
   ▼
[2] groundedness ──► block or regenerate if unsupported
   │
   ▼
[3] answer relevance ──► retry, rewrite query, or say "I don't know"
   │
   ▼
return answer
```

In an **agentic** pipeline the same checks become tool-loop decisions. Low context relevance triggers a query rewrite or another tool call. Low groundedness triggers a regenerate with a "cite only from context" reminder. Low answer relevance triggers a clarifying question.

In this repo, the `RelevanceCheck` gate in `run_multi_table_rag` is an online **context relevance** check, because it drops false-positive Jira tickets and unrelated playbooks. Groundedness and answer relevance are not checked yet (see `llm-evals-guide.md` section 5.6).

---

## 3. Minimal judge sketch

One small Pydantic verdict per metric. Use small scales and always ask for a reason, so you can audit the judge.

```python
from pydantic import BaseModel
from helper.llm import ask_llm

class Groundedness(BaseModel):
    reasoning: str                  # first, so the model reasons before it scores
    unsupported_claims: list[str]   # empty list means fully grounded
    score: float                    # 0-1: supported claims / all claims

def judge_groundedness(
    contexts: list[str], answer: str, provider: str | None = None, model: str | None = None
) -> Groundedness:
    prompt = (
        "CONTEXT:\n" + "\n---\n".join(contexts) + f"\n\nANSWER:\n{answer}\n\n"
        "Split the ANSWER into claims. List any claim the CONTEXT does not support."
    )
    return ask_llm(
        prompt, temperature=0.0, model=model, provider=provider, response_schema=Groundedness
    )
```

Context relevance and answer relevance follow the same shape: a verdict model plus a prompt built from `(query, chunk)` or `(query, answer)`. `provider` and `model` are the judge settings from section 1.3, and the returned model is a slimmer version of the `JudgeResult` envelope in section 1.2. I haven't run this snippet.

### Libraries or your own functions?

Both are normal practice, and neither depends on the other. The three metrics are ideas, not a TruLens or Ragas feature.

| | TruLens / Ragas | Your own functions |
| :--- | :--- | :--- |
| Setup | Fast, with metrics and tracing built in | A prompt and a Pydantic model per metric |
| Control over the rubric | Limited. You inherit their prompts | Full. You can tune it to DBRE incidents |
| Transparency | Prompts are inside the library and change between versions | You see and version every prompt |
| Dependencies | Extra packages, and the API names shift | None beyond what the repo already has |
| Provider | OpenAI by default in many examples | Any provider through `ask_llm` |

A sensible path: start hand-rolled, which keeps the prompts visible and reuses `ask_llm`. Then run one library on the same rows as a cross-check. If the two disagree a lot, read the reasoning on those rows to see which is wrong. Whichever you pick, calibrate against hand labels, since that matters more than the tooling.

Best practices:
- Judge **claims**, not the whole answer at once. Sentence-level judging is what makes groundedness reliable.
- Use a 0-3 scale or yes/no per item, then compute the 0-1 score in code. LLMs are poor at fine-grained 0-10 numbers.
- Run the judge at low temperature, or at low effort on models that reject sampling parameters.
- Use a judge from a **different model family** than the generator where possible, to reduce self-preference bias.
- **Calibrate:** hand-label 20-30 outputs and check the judge agrees with you before trusting its scores.

---

## 4. Which models do companies use?

There is little public detail, so treat this as the general picture, not a survey.

- Teams usually use a **strong or mid-tier general model** as the judge, from OpenAI, Anthropic or Google. Ragas tutorials default to OpenAI judges, and one example uses `gpt-4o-mini`.
- Teams often use a **cheap, fast model** for online per-request checks (context relevance, groundedness) and a **stronger model** for offline evals and calibration.
- Some teams use fine-tuned or small open models for high-volume checks. Cross-encoders are common for context relevance, since they are fast and cheap (see `rerankers-explained.md`).
- Nobody publishes a model-per-metric standard. Groundedness benefits most from a strong model, because it needs careful claim-by-claim reasoning.

For this repo, a reasonable starting setup is Haiku 5.5 or `gemini-3.5-flash-lite` as the cheap judge and Sonnet 5.5 as the strong one, each pinned and recorded in the results.

---

## 5. Do we check all three after retrieval?

**Online (every request):** be selective. Each check is an extra LLM call.
- Always do **context relevance**, because it is the cheapest and it gates what the model sees. Our `RelevanceCheck` already does this.
- Do **groundedness** whenever a wrong answer is costly. For DBRE incidents it is, since a made-up remediation step can cause damage.
- Do **answer relevance** only if cost allows, or sample it. It is the lowest-risk of the three.

**Offline (evals):** run all three on every golden case, on every change to the retriever, prompt or model.

---

## 6. Priority and how to handle conflicting scores

**Priority: groundedness > context relevance > answer relevance.**

Groundedness comes first because an ungrounded answer is a hallucination, and a fluent, on-topic hallucination is the most dangerous failure. Answer relevance comes last because a miss only means the user was not helped, not that they were misled.

Starting thresholds (calibrate on your own data): pass at about 0.7, and treat groundedness below about 0.8 as a fail for high-stakes domains.

| Context rel. | Groundedness | Answer rel. | Diagnosis | Action |
| :--- | :--- | :--- | :--- | :--- |
| High | High | High | Healthy | Return the answer |
| High | High | **Low** | Faithful, but answered the wrong question | Rewrite the query or ask a clarifying question |
| High | **Low** | High | **Hallucination.** Context was good, but the model went beyond it | Block, regenerate with a strict "context only" prompt, or abstain |
| **Low** | any | any | Retrieval problem | Fix retrieval: rewrite the query, widen the search, rerank, or abstain |
| **Low** | High | Low | Model faithfully summarized irrelevant context | Retrieval failed. Say "no relevant runbook found" |
| **Low** | **Low** | High | Model answered from its own knowledge | Block it, because it can't be verified |

Your example: **answer relevance 0.9 with groundedness 0.01** is a confident hallucination. Do not return it. Regenerate once with a stricter prompt, and if it is still ungrounded, return "I couldn't find this in the knowledge base." **Groundedness 0.9 with answer relevance 0.01** means the answer is true to the documents but doesn't address the question. Check context relevance. It is usually low, meaning the retrieved documents were wrong, so rewrite the query and retrieve again.

Two rules that keep this simple:
1. **Groundedness is a hard gate.** Below the threshold, the answer never ships.
2. **Context relevance is the diagnostic.** When the other two disagree, it tells you whether the fault is in retrieval or in generation.

One edge case: an honest "I don't have this in the knowledge base" is perfectly grounded but scores low on answer relevance. Treat abstentions as a separate outcome and don't penalize them.

---

## 7. Suggested next step for this repo

1. Add a groundedness judge on the synthesized answer, with the allowed Jira IDs and URLs as extra input to check the citations.
2. Save `(query, post-gate contexts, answer)` per golden case so all three metrics can be scored offline.
3. Hand-label 20-30 rows to calibrate the judges before using the scores as a gate.
