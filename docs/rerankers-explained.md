# Rerankers: what they are and how one would fit this repo

> **Status:** this repo has an LLM reranker today (`hybrid_rerank`). A cross-encoder reranker (for example `bge-reranker`) is a **proposed** addition; the code in sections 5 and 6 marked *proposed* does not exist yet. Section 4 explains why it is worth testing and what it will not fix, and section 7 covers where the model comes from and how it is installed.

## 1. What is a reranker?

Vector search is fast but coarse. It turns the query and every document into numbers separately and compares them (cosine similarity). Because the query and the document never "see" each other, it can rank an unrelated document highly: in this repo's benchmark, an off-topic pizza query scored **0.6767** against a real playbook, and a wrong-engine ticket outranked the correct one by only **0.0084** (see `docs/benchmark-results-2026-12-03.md`).

A **reranker** is a second, slower, more careful scoring step. It takes the short list the first search returned and re-scores each item by reading the query and the item *together*, then reorders the list (and can drop the weakest items).

```
Stage 1: retrieve    "find ~10 plausible candidates fast"     (vector / hybrid search over everything)
Stage 2: rerank      "score each candidate against the query carefully"  (small model, ~10 items)
```

This is called **two-stage retrieval**. Stage 1 is built for recall (don't miss the right answer). Stage 2 is built for precision (put the right answer first).

## 2. Types of rerankers

| Type | How it scores | Speed | Typical examples | In this repo |
| :--- | :--- | :--- | :--- | :--- |
| **Cross-encoder** | One small transformer reads `[query, document]` together and outputs one relevance score | Fast for ~10–50 items | `bge-reranker-base`, `bge-reranker-v2-m3`, `ms-marco-MiniLM` cross-encoders | Proposed |
| **LLM reranker** | Ask a general LLM to order the candidates (listwise), or to score each one (pointwise), or to compare pairs | Slow, costs tokens, can vary between runs | Gemini or Claude with a ranking prompt | **Yes**: `hybrid_rerank` (listwise, Gemini) |
| **Late interaction** | Embeds query and document into many token vectors, then matches tokens (MaxSim) | Middle: needs stored token vectors | ColBERT, ColBERTv2 | No |
| **Hosted rerank API** | A vendor runs a cross-encoder for you behind an API | Network round trip, per-call cost | Cohere Rerank, Voyage rerank, Pinecone's hosted rerank models | No |
| **Learning-to-rank** | A model over hand-made features (BM25 score, recency, click data) | Very fast | LambdaMART, XGBoost rankers | No (needs click/label data) |
| **Rank fusion (not a model)** | Merges rankings from several searches with a formula | Instant | Reciprocal Rank Fusion (RRF) | Related: our `hybrid` mode blends dense and keyword scores with `alpha` |

**Bi-encoder vs cross-encoder, the key difference.** Your embedding model (`gemini-embedding-001`) is a bi-encoder: query and document are encoded separately, so document vectors can be stored ahead of time. A cross-encoder reads them together, which is more accurate but means it must run once per (query, document) pair at query time, so it can only be used on a short list. bge's *embedding* models (`bge-m3`, `bge-large`) are bi-encoders; the `bge-reranker-*` models are cross-encoders. They are different models that share a brand name.

## 3. What our code does today

`search_records()` in `vectordb_rag_troubleshooting.py` already accepts a `hybrid_rerank` mode. On the PostgreSQL backends it fetches `top_k * 3` hybrid candidates, then asks Gemini to order them through a Pydantic schema (`helper/vector_database_helper_gemini.py`):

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

Invoked like any other search mode:

```python
hits = search_records(query_text=symptom, search_type="hybrid_rerank", top_k=3,
                      table_name=RUNBOOKS_TABLE, vectordb_type=vectordb_type)
```

The RAG flow itself (`retrieve_and_gate()`) does **not** use it: it calls `search_records` with `hybrid` for tickets and `dense` for playbooks, then goes straight to the gate. So today the reranker exists but isn't on the hot path.

## 4. Why a cross-encoder here, and what it will and won't fix

**Why a cross-encoder rather than the LLM reranker we already have:**

| | LLM reranker (today) | Cross-encoder (proposed) |
| :--- | :--- | :--- |
| Cost per query | One LLM call (tokens) | Free, runs locally |
| Rate limits | Counts against Gemini's free tier (15 requests/minute on `flash-lite`) | None |
| Repeatability | Varies between runs; we saw even `temperature=0.0` gates move 2–3 cases | Deterministic: same input, same score |
| Output | An ordering only | A numeric score per item, usable for cut-offs |
| Setup | Nothing | `sentence-transformers` + PyTorch + a one-time model download (section 7) |

Our evals already showed that the LLM-driven steps are the unstable ones, so adding a deterministic, free scoring step before the gate is attractive. A cross-encoder also keeps the LLM for what only it can do: the typed decisions in the gate.

**Where it sits.** After the vector database returns results and **before** the gate:

```mermaid
flowchart LR
    Q[User symptom] --> S[search_records<br/>over-fetch, e.g. 9 candidates]
    S --> R[Cross-encoder rerank<br/>keep top 3]
    R --> G[RelevanceCheck gate<br/>LLM decides]
    G --> A[Answer cites only gate-approved IDs]
```

It does not replace the gate. The reranker answers "which candidates look most relevant?"; the gate answers "is this a database question at all, and do these candidates actually solve it?".

**What it will probably NOT fix** (be honest about this before building it):
- Our evals show `retrieval_recall` at **100%** on every backend: the right ticket is always already in the top 3. The failures we saw come from the **gate**: rejecting valid Kubernetes and Elasticsearch questions, and attaching the MySQL/PostgreSQL performance playbook to MongoDB, Redis and Cassandra questions. A reranker doesn't change those.
- With only 10 runbooks and 5 playbooks, "retrieve 9, keep 3" examines almost the whole table, so there is little for a reranker to find that top-3 vector search missed. It pays off as the corpus grows.
- A wrong-engine ticket (the PostgreSQL deadlock `DBRE-192` against the MySQL lock-wait `DBRE-104`) may still score well, because the two are textually similar. The structural fix for that is an **engine metadata filter**, which is already on the roadmap.

**What it might genuinely help with:** ordering near-ties (the 0.0084 gap), giving the gate cleaner candidates, and a score that could support a "nothing here is relevant" cut-off. That last use needs care: cross-encoder scores are raw logits that must be calibrated on your own data before they mean anything as a threshold.

## 5. Functions to create (proposed)

| # | Where | Function | Job |
| :--- | :--- | :--- | :--- |
| 1 | new `helper/reranker_helper.py` | `_load_model()` | Load the cross-encoder once, cache it (loading takes seconds) |
| 2 | same file | `rerank_hits(query, hits, top_k)` | Score `(query, hit_text)` pairs, attach `rerank_score`, sort, keep `top_k` |
| 3 | `vectordb_rag_troubleshooting.py` | change in `retrieve_and_gate()` | When enabled, over-fetch, call `rerank_hits`, then continue as today |
| 4 | `evals/test_triage_gate.py` | record `reranker` in the results, plus a "expected ticket ranked first" metric | So runs with and without it are comparable, like `llm_model` |
| 5 | `requirements.txt`, `CLAUDE.md`, README | dependency, env var, docs | Keep docs in sync |

No backend changes are needed: the reranker works on the hits that `search_records()` already returns, and it keeps the shared hit shape `{id, title, category, content, metadata, score}` (it only adds a `rerank_score` key). So Docker, Aurora and Pinecone all work unchanged.

### Proposed code: `helper/reranker_helper.py`

```python
import logging
import os

logger = logging.getLogger("reranker_helper")

DEFAULT_RERANKER_MODEL = "BAAI/bge-reranker-base"   # bge-reranker-v2-m3 is the larger, multilingual option

_model = None


def reranker_enabled() -> bool:
    return os.getenv("RERANKER", "off").lower() == "bge"


def _load_model():
    """Loads the cross-encoder on first use; the import is lazy so the dependency is optional."""
    global _model
    if _model is None:
        from sentence_transformers import CrossEncoder
        _model = CrossEncoder(os.getenv("RERANKER_MODEL", DEFAULT_RERANKER_MODEL))
    return _model


def rerank_hits(query: str, hits: list[dict], top_k: int) -> list[dict]:
    """Reorders hits by cross-encoder relevance and keeps the best top_k (adds 'rerank_score')."""
    if len(hits) <= 1:
        return hits[:top_k]
    pairs = [(query, f"{h['title']}. {h['content']}") for h in hits]
    scores = _load_model().predict(pairs)
    for hit, score in zip(hits, scores):
        hit["rerank_score"] = float(score)
    ranked = sorted(hits, key=lambda h: h["rerank_score"], reverse=True)
    logger.info(f"rerank | in={len(hits)} | out={min(top_k, len(ranked))} | query='{query[:35]}...'")
    return ranked[:top_k]
```

### Proposed change: `retrieve_and_gate()`

Today (`vectordb_rag_troubleshooting.py`):

```python
runbook_hits = search_records(
    query_text=symptom, search_type="hybrid", top_k=3,
    table_name=RUNBOOKS_TABLE, vectordb_type=vectordb_type,
)
standard_hits = search_records(
    query_text=symptom, search_type="dense", top_k=3,
    table_name=STANDARDS_TABLE, vectordb_type=vectordb_type,
)
```

With the reranker (over-fetch, then keep the same 3 the gate expects):

```python
from helper.reranker_helper import reranker_enabled, rerank_hits

fetch_k = 9 if reranker_enabled() else 3
runbook_hits = search_records(
    query_text=symptom, search_type="hybrid", top_k=fetch_k,
    table_name=RUNBOOKS_TABLE, vectordb_type=vectordb_type,
)
standard_hits = search_records(
    query_text=symptom, search_type="dense", top_k=fetch_k,
    table_name=STANDARDS_TABLE, vectordb_type=vectordb_type,
)
if reranker_enabled():
    runbook_hits = rerank_hits(symptom, runbook_hits, top_k=3)
    standard_hits = rerank_hits(symptom, standard_hits, top_k=3)
# ...the gate prompt is built from runbook_hits / standard_hits exactly as before...
```

Roughly 40 lines for the helper and 8 for the change, plus the eval additions.

## 6. How it is invoked (proposed)

Off by default, so nothing changes for anyone who doesn't install the dependency:

```bash
pip install sentence-transformers            # pulls in PyTorch; ~1-2 GB model downloads on first use

RERANKER=bge python vectordb_rag_troubleshooting.py --db-target docker
RUN_EVALS=1 RERANKER=bge pytest -s           # same 31 cases, with the reranker
RUN_EVALS=1 pytest -s                        # baseline, without it
```

**Install compatibility.** The virtual environment runs Python 3.15. A dry run on 2026-12-04 (`pip install --dry-run --only-binary=:all: sentence-transformers`) resolved to prebuilt `cp315` arm64 wheels for `torch 2.15.0`, `numpy`, `scipy` and `scikit-learn`, adding about 40 new packages and changing none of the packages already installed. That proves the dependencies resolve, not that the model loads: the first real check is the smoke test in section 7.

**How to judge whether it helped.** Because a cross-encoder is deterministic, the reranker itself adds no run-to-run noise; only the downstream gate does. Compare the two runs on: (1) a new "expected ticket ranked first" rate, (2) `forbidden_jira_rate`, (3) the gate metrics, and (4) the held-out `hold-*` cases. Repeat the gate runs 2–3 times per side, as with any gate change.

## 7. Model weights and Hugging Face

Gemini and Claude run on the provider's servers and are reached with an API key. A cross-encoder runs on the local machine, so two separate things have to be present: the **code** that executes the model, and the model's **weights** (the trained parameters, stored as files).

**Hugging Face Hub** is the main hosting platform for open models. Each model has a repository holding its weights (typically `safetensors` files), tokenizer and config. BAAI publishes the `bge-reranker-*` models there, for example `BAAI/bge-reranker-base`. Three Python libraries are involved:

| Library | Role |
| :--- | :--- |
| `sentence-transformers` | The `CrossEncoder` class the helper calls; the only one the repo imports directly |
| `transformers` | Defines the model architectures and runs them on PyTorch |
| `huggingface_hub` | Downloads files from the Hub and manages the local cache |

**Installation and first run**

1. `pip install sentence-transformers` installs the code and its dependencies, including PyTorch. It does **not** install any model.
2. The first `CrossEncoder("BAAI/bge-reranker-base")` call downloads the weights from the Hub. This is a one-time download, estimated at 1–2 GB (not measured here; `bge-reranker-v2-m3` is larger).
3. Files are cached under `~/.cache/huggingface/` (relocate with `HF_HOME`). Later runs load from disk.

**Properties that matter for this repo**

- **Authentication:** none. The bge rerankers are public models, so no Hugging Face account or token is needed.
- **Offline use:** after the first download the model runs with no network access. `HF_HUB_OFFLINE=1` enforces that, which is useful on a demo machine or in CI. A fresh machine or an empty CI cache must download the weights again, so warm the cache beforehand.
- **Cost and limits:** inference is local, so there are no API calls, quotas or per-query charges. This is the practical difference from the Gemini-based reranker, which counts against the free tier's 15 requests per minute.
- **Resources:** the larger v2-m3 model (about 568M parameters) needs a few GB of RAM; `bge-reranker-base` is smaller and sufficient for a corpus of this size. Scoring about nine pairs per query should be fast once the model is loaded, but latency has not been measured here.
- **Reproducibility:** the weights are part of the system under test, in the same way the Gemini model is. Pin the model name and the Hub `revision` (a commit hash), and record both in the eval results next to `llm_model`, so a later model update cannot silently change a baseline.
- **Safety:** load the model without `trust_remote_code=True` (the bge rerankers do not need it); that flag executes code from the model repository.
- **Repo impact:** the cache lives outside the repository, so nothing needs adding to `.gitignore`. The dependency should stay optional and lazily imported (as in section 5), so installs and the existing demo work without it.

**Smoke test before touching the repo code** (downloads the model, then scores one relevant and one irrelevant pair; the relevant pair should score clearly higher):

```bash
python -c "
from sentence_transformers import CrossEncoder
m = CrossEncoder('BAAI/bge-reranker-base')
print(m.predict([
    ('lock wait timeout on MySQL', 'Investigate InnoDB row lock waits using performance_schema.data_lock_waits'),
    ('lock wait timeout on MySQL', 'Best pizza recipe in New York'),
]))
"
```

## 8. Other techniques for keeping answers accurate

A reranker is one tool among several. They fix different failures:

| Technique | What it fixes | Cost | In this repo |
| :--- | :--- | :--- | :--- |
| **Hybrid search** (vector + keyword) | Misses when meaning or exact terms matter alone | Low | Yes (`hybrid`, `alpha` blend) |
| **Reranker** (cross-encoder or LLM) | Right item retrieved but ranked too low | Low (cross-encoder) to medium (LLM) | LLM version exists; cross-encoder proposed |
| **Score threshold** | Obvious junk | Free | No, and it can't work alone: pizza scored 0.6767, and real matches 0.77–0.82 |
| **Relevance gate** (LLM + typed output) | Off-topic queries, loosely related tickets and playbooks, wrong playbook | One LLM call | **Yes** (`RelevanceCheck`), the core guardrail |
| **Metadata filter** (e.g. `engine=mysql`) | Wrong-engine results that look textually similar | Free, needs clean metadata | Roadmap |
| **Citations restricted to retrieved IDs** | The model inventing tickets or links | Free | Yes: the answer cites only gate-approved IDs and URLs |
| **Query rewriting / multi-query / HyDE** | Vague or differently worded questions | One extra LLM call | No |
| **Faithfulness check** (LLM-as-judge on the final answer) | Answers that go beyond the retrieved text | One extra LLM call | Planned (`llm-evals-guide.md`, section 5.6) |
| **Golden-set evals with baselines** | You can't tell if any change helped | Free to run, costs labelling effort | Yes (31 cases, held-out set) |
| **Fine-tuned embeddings** | Domain jargon the general model handles poorly | High (needs labelled pairs) | No |

**How they stack.** Retrieval gets the right items into the pool (hybrid search, metadata filters), reranking orders the pool, the gate decides what is allowed in, citation limits keep the answer grounded, and evals tell you whether any of it worked. Skipping the evals is the most expensive shortcut: without them, a change like the technology-aware playbook rule looks like an improvement on the case it was written for and a regression on the cases it wasn't.

## 9. Suggested order of work

1. Run the smoke test in section 7 (dependency resolution has already been checked).
2. Build `reranker_helper.py` and the `retrieve_and_gate()` change behind `RERANKER=bge`.
3. Add the `reranker` and model-revision fields and the "expected ticket ranked first" metric to the eval, and regenerate the baselines on the same 31 cases.
4. Run with and without it, 2–3 gate runs each, and record the result in `docs/llm-evals-guide.md` whether it helps or not.
5. Decide on the engine metadata filter, which is the likelier fix for wrong-engine tickets.
