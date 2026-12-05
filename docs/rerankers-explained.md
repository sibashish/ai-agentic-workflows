# Rerankers: what they are and how this repo uses one

> **Status:** implemented (2026-12-04), off by default. With `RERANKER=bge`, a local cross-encoder (`BAAI/bge-reranker-v2-m3`) reorders Jira runbook candidates before the `RelevanceCheck` gate. Playbooks are deliberately **not** reranked: both models tested ranked them worse than vector search (section 5). The older LLM reranker (`hybrid_rerank`) still exists as a search mode.

## 1. What is a reranker?

Vector search is fast but coarse. It turns the query and every document into numbers separately and compares them (cosine similarity). Because the query and the document never "see" each other, it can rank an unrelated document highly: in this repo's benchmark, an off-topic pizza query scored **0.6767** against a real playbook, and a wrong-engine ticket outranked the correct one by only **0.0084** (see `docs/benchmark-results-2026-12-03.md`).

A **reranker** is a second, slower, more careful scoring step. It takes the short list the first search returned and re-scores each item by reading the query and the item *together*, then reorders the list (and can drop the weakest items).

```
Stage 1: retrieve    "find ~10 plausible candidates fast"                (vector / hybrid search over everything)
Stage 2: rerank      "score each candidate against the query carefully"  (small model, ~10 items)
```

This is called **two-stage retrieval**. Stage 1 is built for recall (don't miss the right answer). Stage 2 is built for precision (put the right answer first).

## 2. Types of rerankers

| Type | How it scores | Speed | Typical examples | In this repo |
| :--- | :--- | :--- | :--- | :--- |
| **Cross-encoder** | One small transformer reads `[query, document]` together and outputs one relevance score | Fast for ~10–50 items | `bge-reranker-base`, `bge-reranker-v2-m3`, `ms-marco-MiniLM` cross-encoders | **Yes**: `RERANKER=bge`, Jira runbooks only |
| **LLM reranker** | Ask a general LLM to order the candidates (listwise), or to score each one (pointwise), or to compare pairs | Slow, costs tokens, can vary between runs | Gemini or Claude with a ranking prompt | **Yes**: `hybrid_rerank` search mode (listwise, Gemini) |
| **Late interaction** | Embeds query and document into many token vectors, then matches tokens (MaxSim) | Middle: needs stored token vectors | ColBERT, ColBERTv2 | No |
| **Hosted rerank API** | A vendor runs a cross-encoder for you behind an API | Network round trip, per-call cost | Cohere Rerank, Voyage rerank, Pinecone's hosted rerank models | No |
| **Learning-to-rank** | A model over hand-made features (BM25 score, recency, click data) | Very fast | LambdaMART, XGBoost rankers | No (needs click/label data) |
| **Rank fusion (not a model)** | Merges rankings from several searches with a formula | Instant | Reciprocal Rank Fusion (RRF) | Related: the `hybrid` mode blends dense and keyword scores with `alpha` |

**Bi-encoder vs cross-encoder.** The embedding model (`gemini-embedding-001`) is a bi-encoder: query and document are encoded separately, so document vectors can be stored ahead of time. A cross-encoder reads them together, which is more accurate but means it must run once per (query, document) pair at query time, so it can only be used on a short list. bge's *embedding* models (`bge-m3`, `bge-large`) are bi-encoders; the `bge-reranker-*` models are cross-encoders. They are different models that share a brand name.

## 3. The LLM reranker that already existed

`search_records()` in `vectordb_rag_troubleshooting.py` accepts a `hybrid_rerank` mode. On the PostgreSQL backends it fetches `top_k * 3` hybrid candidates, then asks Gemini to order them through a Pydantic schema (`helper/vector_database_helper_gemini.py`):

```python
class RerankedList(BaseModel):
    ordered_ids: list[int]

# ... inside search_vector_objects(), after the hybrid query ...
if search_type == "hybrid_rerank" and len(results) > 1:
    candidates_text = "\n".join(
        f"ID={r['id']} | Title: {r['title']} | Desc: {r['content']} | Meta: {r['metadata']}"
        for r in results
    )
    reranked: RerankedList = ask_gemini(
        prompt=rerank_prompt,
        system_instruction="You are a precise search relevance reranker. Return IDs ordered best-first.",
        temperature=0.0,
        response_schema=RerankedList,
    )
    id_map = {r["id"]: r for r in results}
    ordered = [id_map[i] for i in reranked.ordered_ids if i in id_map]
    remaining = [r for r in results if r["id"] not in set(reranked.ordered_ids)]
    results = (ordered + remaining)[:top_k]
```

It is invoked as a search mode (`search_records(..., search_type="hybrid_rerank", ...)`), but the RAG flow (`retrieve_and_gate()`) never used it.

## 4. Why a cross-encoder, and where it sits

| | LLM reranker (`hybrid_rerank`) | Cross-encoder (`RERANKER=bge`) |
| :--- | :--- | :--- |
| Cost per query | One LLM call (tokens) | Free, runs locally |
| Rate limits | Counts against Gemini's free tier (15 requests/minute on `flash-lite`) | None |
| Repeatability | Varies between runs; even `temperature=0.0` gates moved 2–3 cases | Deterministic: same input, same score |
| Output | An ordering only | A 0–1 relevance score per item |
| Latency (measured) | One LLM round trip, ~1–8 s | ~0.35–0.55 s per query in the eval (v2-m3, Apple GPU), after a one-off ~2.4 s load and ~5 s first-call warm-up |
| Setup | Nothing | `sentence-transformers` + PyTorch + a one-time ~2 GB model download (section 8) |

The evals showed that the LLM-driven steps are the unstable ones, so a deterministic, free scoring step before the gate is attractive, and it leaves the LLM for what only it can do: the typed decisions in the gate.

```mermaid
flowchart LR
    Q[User symptom] --> R1[search_records: runbooks<br/>hybrid, over-fetch 9]
    Q --> S1[search_records: playbooks<br/>dense, top 3]
    R1 --> X[Cross-encoder rerank<br/>keep top 3]
    X --> G[RelevanceCheck gate<br/>LLM decides]
    S1 --> G
    G --> A[Answer cites only gate-approved IDs]
```

The reranker does not replace the gate. It answers "which candidates look most relevant?"; the gate answers "is this a database question at all, and do these candidates actually solve it?".

## 5. Results

All numbers below are on the 31-case golden set (`evals/triage_golden.json`), Docker backend. They measure **retrieval only** (what the gate is shown, in what order), so they involve no LLM and have no run-to-run variance.

| Metric | Vector search | + bge-reranker-base | + bge-reranker-v2-m3 |
| :--- | ---: | ---: | ---: |
| Expected ticket in the top 3 (`retrieval_recall`) | 100% | 100% | 100% |
| Expected ticket ranked first (`jira_top1_rate`, 14 cases) | 92.9% | 92.9% | **100%** |
| Wrong-engine ticket ranked first (`forbidden_top1_rate`, 6 trap cases; lower is better) | 50.0% | 50.0% | **16.7%** |
| Acceptable playbook ranked first (`standard_top1_rate`, 18 cases) | **83.3%** | 66.7% | 72.2% |

**Tickets: v2-m3 helps.** It fixes the benchmark's 0.0084 case (`bench-q2`, MySQL `ERROR 1205`: the PostgreSQL deadlock ticket `DBRE-192` no longer outranks the MySQL lock-wait ticket `DBRE-104`) and a similar MySQL deadlock trap (`xeng-1213`). One trap remains: MySQL `ERROR 1146` still ranks the PostgreSQL "relation does not exist" ticket (`DBRE-184`) first. The base model changed no ticket that mattered.

**Playbooks: both models make it worse, so playbooks are not reranked.** The playbook texts are generic lists ("For high CPU, slow queries, lock waits or replica lag: …"), unlike the question–passage pairs these models are trained on; both models score almost every playbook near zero and their ordering between them is unreliable. v2-m3 pulled several queries toward the connection playbook (`STD-CONN-01`), including both TLS-certificate questions and the held-out backup question.

**Scores separate relevant from irrelevant tickets.** Top runbook score per case group:

| Group | Should a ticket be used? | bge-reranker-base | bge-reranker-v2-m3 |
| :--- | :--- | :--- | :--- |
| In-domain (13–14 cases) | Yes | 0.59–0.999, one outlier at 0.015 (`para-142`) | median 0.963, min 0.026 |
| Cross-engine (only wrong-engine tickets exist) | No | ≤ 0.061 | 0.020–0.353 |
| No runbook (MongoDB, Redis, Kubernetes, held-out) | No | ≤ 0.004 | ≤ 0.012 |
| Off-topic (pizza, weather, …) | No | 0.000 | 0.000 |

Vector similarity gave the pizza query 0.6767; the cross-encoder gives it 0.000. A score cut-off could therefore drop irrelevant tickets before the gate, but the range above was read off the same 31 cases, so any threshold must be validated on new held-out cases first. It is not implemented.

**End-to-end gate eval (one run per side, 2026-12-04).** The reranked runs are compared with the committed non-reranked baselines (`latest-docker*.json` vs `latest-docker*-bge.json`):

| Gate metric | Claude Haiku 5.5 | + reranker | Gemini flash-lite | + reranker |
| :--- | ---: | ---: | ---: | ---: |
| Scope accuracy (≥ 95%) | 96.8% | 100% | **93.5% ❌** | **93.5% ❌** |
| Jira recall (≥ 80%) | 100% | 100% | 100% | 100% |
| Wrong-engine ticket shown (≤ 10%) | 0% | 0% | 0% | 0% |
| Standard precision (≥ 80%) | 92.9% | 100% | 81.8% | 81.0% |
| Standard recall (≥ 70%) | 100% | 100% | 100% | 100% |
| Tests passed | 6 / 6 | 6 / 6 | 5 / 6 | 5 / 6 |

Gate decisions barely move. Claude fixed two cases (`norun-k8s`, `hold-cassandra`) and changed one, which is within the 2–3 cases Claude moves between identical runs, so it can't be credited to the reranker. Gemini kept the same failures (it rejects the Kubernetes and Elasticsearch questions and over-attaches the performance playbook); its one flip was a playbook, which the reranker doesn't touch. The reason: the gate already saw the right ticket in its top 3 every time and already discarded wrong-engine tickets (`forbidden_jira_rate` was 0% before). The reranker corrects the order the gate is shown, which the gate had been compensating for.

**So what does it buy?** A correctly ordered candidate list (the first ticket is the right one in 14/14 cases, and a wrong-engine ticket leads in 1/6 traps instead of 3/6), a deterministic relevance score that a cheaper or smaller gate model could lean on, and a possible pre-gate filter once a score cut-off is validated. It is not a fix for the gate's own failures.

## 6. Implementation

| Where | What |
| :--- | :--- |
| `helper/reranker_helper.py` | `reranker_enabled()`, `reranker_label()` (model@revision for results), `_load_model()` (lazy import, one load per process), `_hit_text()`, `rerank_hits(query, hits, top_k)` |
| `vectordb_rag_troubleshooting.py` | `retrieve_and_gate()` over-fetches `RERANK_FETCH_K` runbooks and reranks them to 3; `--reranker off|bge` CLI flag |
| `evals/test_triage_gate.py` | `*-bge.json` results files, `reranker` field, `top_rerank_jira` per case, three ranking metrics (`jira_top1_rate`, `forbidden_top1_rate`, `standard_top1_rate`) |
| `evals/compare_baseline.py` | `--baseline <file>`; reranked runs compare against the committed non-reranked baseline automatically |
| `requirements-reranker.txt` | Optional dependency (`sentence-transformers`, which pulls in PyTorch) |

No backend changes were needed: the reranker works on the hits `search_records()` already returns and keeps the shared hit shape `{id, title, category, content, metadata, score}`, adding only `rerank_score`. Docker, Aurora and Pinecone all work unchanged.

The core of `helper/reranker_helper.py`:

```python
DEFAULT_RERANKER_MODEL = "BAAI/bge-reranker-v2-m3"
DEFAULT_RERANKER_REVISION = "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"   # pinned Hub commit

def _hit_text(hit: dict) -> str:
    """The engine is included because it separates MySQL from PostgreSQL fixes."""
    engine = hit.get("metadata", {}).get("engine")
    title = f"{hit['title']} ({engine})" if engine else hit["title"]
    return f"{title}. {hit['content']}"

def rerank_hits(query: str, hits: list[dict], top_k: int) -> list[dict]:
    scores = _load_model().predict([(query, _hit_text(h)) for h in hits], show_progress_bar=False)
    for hit, score in zip(hits, scores):
        hit["rerank_score"] = round(float(score), 4)
    return sorted(hits, key=lambda h: h["rerank_score"], reverse=True)[:top_k]
```

And the change in `retrieve_and_gate()`:

```python
rerank = reranker_enabled()

runbook_hits = search_records(
    query_text=symptom, search_type="hybrid",
    top_k=RERANK_FETCH_K if rerank else 3,
    table_name=RUNBOOKS_TABLE, vectordb_type=vectordb_type,
)
standard_hits = search_records(          # playbooks keep vector order
    query_text=symptom, search_type="dense", top_k=3,
    table_name=STANDARDS_TABLE, vectordb_type=vectordb_type,
)

if rerank:
    runbook_hits = rerank_hits(symptom, runbook_hits, top_k=3)
```

## 7. How it is invoked

```bash
pip install -r requirements-reranker.txt                          # once; adds PyTorch (~40 packages)

python vectordb_rag_troubleshooting.py --reranker bge             # interactive RAG with reranking
RUN_EVALS=1 RERANKER=bge pytest -s                                # writes latest-docker-bge.json
RUN_EVALS=1 RERANKER=bge LLM_PROVIDER=claude pytest -s            # writes latest-docker-claude-bge.json
python evals/compare_baseline.py evals/results/latest-docker-claude-bge.json \
    --baseline evals/results/latest-docker-claude.json            # reranked vs not, standalone
```

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `RERANKER` | `off` | `bge` enables the cross-encoder |
| `RERANKER_MODEL` | `BAAI/bge-reranker-v2-m3` | Any Hugging Face cross-encoder |
| `RERANKER_REVISION` | pinned commit for the default model | Hub commit to load; unset for other models |
| `RERANK_FETCH_K` | `9` | Runbook candidates fetched before reranking to 3 |
| `HF_HUB_OFFLINE` | unset | `1` stops the Hub check on every load once the model is cached |

## 8. Model weights and Hugging Face

Gemini and Claude run on the provider's servers and are reached with an API key. A cross-encoder runs on the local machine, so two separate things have to be present: the **code** that executes the model, and the model's **weights** (the trained parameters, stored as files).

**Hugging Face Hub** is the main hosting platform for open models. Each model has a repository holding its weights (typically `safetensors` files), tokenizer and config. BAAI publishes the `bge-reranker-*` models there. Three Python libraries are involved:

| Library | Role |
| :--- | :--- |
| `sentence-transformers` | The `CrossEncoder` class the helper calls; the only one the repo imports directly |
| `transformers` | Defines the model architectures and runs them on PyTorch |
| `huggingface_hub` | Downloads files from the Hub and manages the local cache |

**Installation and first run**

1. `pip install -r requirements-reranker.txt` installs the code and its dependencies, including PyTorch. It does **not** install any model. On Python 3.15 / Apple Silicon it resolved to prebuilt `cp315` wheels (`torch 2.15.0`) and changed none of the packages already installed.
2. The first model load downloads the weights from the Hub, once.
3. Files are cached under `~/.cache/huggingface/` (relocate with `HF_HOME`). Later runs load from disk.

**Measured on an Apple Silicon MacBook Air (PyTorch on the `mps` GPU):**

| | bge-reranker-base | bge-reranker-v2-m3 (default) |
| :--- | ---: | ---: |
| Weights (`model.safetensors`) | 1.0 GB | 2.1 GB |
| Load, cached | 4.1 s | 5.4 s |
| Score 9 pairs, warm | ~16 ms (short test pairs) | ~255 ms standalone; 0.34–0.54 s per query inside the eval |
| First query after load | | ~5 s (one-off warm-up) |

**Properties that matter for this repo**

- **Authentication:** none. The bge rerankers are public models, so no Hugging Face account or token is needed. Without a token the library prints a warning about unauthenticated requests; it is harmless.
- **Offline use:** after the first download the model runs with no network access, but by default the library still contacts the Hub on each load. `HF_HUB_OFFLINE=1` stops that, which is useful on a demo machine or in CI. A fresh machine or an empty CI cache must download the weights again, so warm the cache beforehand.
- **Cost and limits:** inference is local, so there are no API calls, quotas or per-query charges.
- **Reproducibility:** the weights are part of the system under test, like the Gemini model. The default model is pinned to a Hub commit (`RERANKER_REVISION`) and recorded in eval results as `reranker` (e.g. `BAAI/bge-reranker-v2-m3@953dc6f`), so a model update cannot silently change a baseline.
- **Safety:** the model is loaded without `trust_remote_code=True` (the bge rerankers do not need it); that flag executes code from the model repository.
- **Repo impact:** the cache lives outside the repository. The dependency is optional and lazily imported, so the default install and the demo work without it.

**Smoke test** (scores one relevant and one irrelevant pair; the relevant pair should score clearly higher):

```bash
python -c "
from sentence_transformers import CrossEncoder
m = CrossEncoder('BAAI/bge-reranker-v2-m3', revision='953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e')
print(m.predict([
    ('lock wait timeout on MySQL', 'Investigate InnoDB row lock waits using performance_schema.data_lock_waits'),
    ('lock wait timeout on MySQL', 'Best pizza recipe in New York'),
]))
"
```

## 9. Other techniques for keeping answers accurate

A reranker is one tool among several. They fix different failures:

| Technique | What it fixes | Cost | In this repo |
| :--- | :--- | :--- | :--- |
| **Hybrid search** (vector + keyword) | Misses when meaning or exact terms matter alone | Low | Yes (`hybrid`, `alpha` blend) |
| **Reranker** (cross-encoder or LLM) | Right item retrieved but ranked too low | Low (cross-encoder) to medium (LLM) | Yes: cross-encoder for runbooks (`RERANKER=bge`); LLM mode `hybrid_rerank` |
| **Score threshold** | Obvious junk | Free | No. Cosine similarity can't do it (pizza 0.6767 vs real matches 0.77–0.82); cross-encoder scores look usable but need held-out validation |
| **Relevance gate** (LLM + typed output) | Off-topic queries, loosely related tickets and playbooks, wrong playbook | One LLM call | **Yes** (`RelevanceCheck`), the core guardrail |
| **Metadata filter** (e.g. `engine=mysql`) | Wrong-engine results that look textually similar | Free, needs clean metadata | Roadmap; would also fix the remaining `ERROR 1146` trap |
| **Citations restricted to retrieved IDs** | The model inventing tickets or links | Free | Yes: the answer cites only gate-approved IDs and URLs |
| **Query rewriting / multi-query / HyDE** | Vague or differently worded questions | One extra LLM call | No |
| **Faithfulness check** (LLM-as-judge on the final answer) | Answers that go beyond the retrieved text | One extra LLM call | Planned (`llm-evals-guide.md`, section 5.6) |
| **Golden-set evals with baselines** | You can't tell if any change helped | Free to run, costs labelling effort | Yes (31 cases, held-out set, ranking metrics) |
| **Fine-tuned embeddings** | Domain jargon the general model handles poorly | High (needs labelled pairs) | No |

**How they stack.** Retrieval gets the right items into the pool (hybrid search, metadata filters), reranking orders the pool, the gate decides what is allowed in, citation limits keep the answer grounded, and evals tell you whether any of it worked.

## 10. Next steps

1. Repeat the gate eval 2–3 times per side to separate the reranker's effect from run-to-run variance.
2. Test a cross-encoder score cut-off for tickets on **new** held-out cases before using it.
3. Add the engine metadata filter for the remaining wrong-engine trap.
4. Revisit playbook reranking only if the playbook texts are rewritten as question-style passages, or with a different model.
