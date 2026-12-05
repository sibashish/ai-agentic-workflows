# LLM Evals: A Practical Guide

A short reference on what evals are, where they fit, how they're built, and how this repo does it (`evals/`).

---

## 1. What are evals?

**Evals are automated tests for LLM systems.** You run a fixed set of inputs through your system, score the outputs, and track the scores over time.

They differ from unit tests in two ways:

| Unit tests | Evals |
| :--- | :--- |
| Deterministic: same input gives the same output | Non-deterministic: the LLM's output varies between runs |
| Pass/fail per case | **Aggregate metrics** (accuracy, recall, rate) against thresholds |
| "Is the code correct?" | "Is the system *good enough*, and did it get better or worse?" |

Without evals, every prompt tweak, model swap, or retrieval change is judged by trying a few queries by hand. With evals, you get a number before and after the change.

---

## 2. Where evals fit in the AI lifecycle

| Stage | What evals do there |
| :--- | :--- |
| **Prototype** | A small golden set (20–50 cases) shows whether the approach works at all |
| **Development** | Measures every change: prompts, chunking, embeddings, `top_k`, hybrid `alpha`, rerankers |
| **Model selection** | Compares models on *your* task (accuracy, latency, cost), e.g. Gemini vs Claude |
| **CI / regression** | Runs on every PR; fails the build if a metric drops below its threshold |
| **Release** | Gives you a signed-off baseline for the version you ship |
| **Production** | Online evals: sample live traffic, score it (often with an LLM judge), watch for drift |

**Rule of thumb:** build the eval *before* you start optimizing. Otherwise you can't tell whether an "improvement" improved anything.

---

## 3. Kinds of evals

**By what you test**
- **Component evals** test one stage in isolation: retrieval only (did the right doc come back?) or the gate only (did it reject off-topic queries?). They're fast, cheap, and easy to debug.
- **End-to-end evals** test the final answer: is it correct, grounded, and properly cited? These are closer to what users see, but harder to score.

**By who scores**

| Scorer | Use for | Trade-off |
| :--- | :--- | :--- |
| **Code / deterministic** (exact match, set overlap, regex, schema valid) | IDs, labels, classifications, structured output | Cheap, reliable; can't judge free text |
| **LLM-as-judge** (another LLM grades the output against a rubric) | Faithfulness, helpfulness, tone, completeness | Scales to free text; has its own biases and cost |
| **Human review** | Building and auditing the golden set; calibrating the judge | Most accurate; slow and expensive |

Prefer code scorers wherever the output can be made structured. This repo's gate returns a Pydantic `RelevanceCheck`, so every metric is a simple set comparison.

**By when**
- **Offline:** against a golden dataset, before shipping.
- **Online:** against live traffic, after shipping (no ground truth, so mostly LLM-judge and user feedback).

---

## 4. Architecture: the components

```mermaid
flowchart LR
    A[Golden dataset<br/>inputs + expected outputs] --> B[Runner<br/>calls system under test]
    B --> C[System under test<br/>retrieval / gate / full RAG]
    C --> D[Scorers<br/>code checks, LLM judge]
    D --> E[Aggregator<br/>metrics per run]
    E --> F{Thresholds}
    F -->|pass/fail| G[CI / pytest]
    E --> H[Results store<br/>JSON, LangSmith, MLflow]
    H --> I[Compare runs<br/>baseline vs change]
```

| Component | What it is | Knobs to tweak |
| :--- | :--- | :--- |
| **Golden dataset** | Inputs with expected outputs and labels | Size (start 25–50, grow to 100s); coverage of groups (normal, edge, adversarial, off-topic); add every production failure as a new case |
| **Runner** | Loops over cases and calls the system | Parallelism; retries; number of repeats per case for variance; which backend/model to target |
| **System under test** | The function being evaluated | Expose a clean, non-interactive function (e.g. `retrieve_and_gate()`), not a CLI |
| **Scorers** | Turn one output into numbers | Exact vs fuzzy matching; judge model and rubric; partial credit |
| **Aggregator** | Turns per-case scores into metrics | Which metrics; per-group breakdowns; confidence (repeat runs) |
| **Thresholds** | The pass/fail line per metric | Start from the baseline, tighten as the system improves; never loosen silently to make a test pass |
| **Results store** | Saved runs for comparison | Plain JSON in git, or a tracker (LangSmith, MLflow, Braintrust) |

---

## 5. The functions you write

A minimal eval harness needs about five functions. The examples below are simplified from `evals/test_triage_gate.py`.

### 5.1 Load the golden set

```python
import json
from pathlib import Path

def load_cases(path: Path) -> list[dict]:
    return json.loads(path.read_text())
```

A case looks like:

```json
{
  "id": "bench-q2",
  "group": "cross_engine",
  "query": "ERROR 1205 (HY000): Lock wait timeout exceeded; try restarting transaction",
  "expect_valid": true,
  "expected_jira": ["DBRE-104"],
  "forbidden_jira": ["DBRE-192"],
  "acceptable_standards": ["STD-PERF-02"],
  "required_standards": ["STD-PERF-02"]
}
```

Labels to include: the input, the expected output, and anything that would be a **known-bad** output (`forbidden_jira`). Negative labels catch errors that recall alone misses.

### 5.2 Run one case

Call the system and record everything you'll need for scoring and debugging.

```python
from vectordb_rag_troubleshooting import retrieve_and_gate

def run_case(case: dict, target: str) -> dict:
    hits, standard, gate = retrieve_and_gate(case["query"], vectordb_type=target)
    retrieved = [h["metadata"].get("jira_ref") for h in hits]
    return {
        **case,
        "got_valid": gate.is_valid_db_issue,
        "retrieved_jira": retrieved,
        "shown_jira": [j for j in gate.relevant_jira_ids if j in retrieved],
    }
```

### 5.3 Score

Small, pure functions, one per metric.

```python
def rate(hits: int, total: int) -> float:
    return round(hits / total, 4) if total else 1.0

def jira_recall(rows: list[dict]) -> float:
    rows = [r for r in rows if r["expected_jira"]]
    return rate(sum(set(r["expected_jira"]) <= set(r["shown_jira"]) for r in rows), len(rows))

def forbidden_rate(rows: list[dict]) -> float:
    rows = [r for r in rows if r["forbidden_jira"]]
    return rate(sum(bool(set(r["forbidden_jira"]) & set(r["shown_jira"])) for r in rows), len(rows))
```

### 5.4 Aggregate, save, report

Compute all metrics once, write them to disk, and print the misses so a failure is explainable.

```python
def summarize(rows: list[dict]) -> dict:
    return {
        "scope_accuracy": rate(sum(r["expect_valid"] == r["got_valid"] for r in rows), len(rows)),
        "jira_recall": jira_recall(rows),
        "forbidden_jira_rate": forbidden_rate(rows),
    }
```

### 5.5 Assert thresholds (pytest)

Run the expensive part once (`scope="module"`), then assert each metric separately so the report shows exactly which one failed.

```python
import pytest

THRESHOLDS = {"scope_accuracy": 0.95, "jira_recall": 0.80, "forbidden_jira_rate": 0.10}

@pytest.fixture(scope="module")
def metrics():
    rows = [run_case(c, "docker") for c in load_cases(GOLDEN_FILE)]
    return summarize(rows)

def test_jira_recall(metrics):
    assert metrics["jira_recall"] >= THRESHOLDS["jira_recall"]

def test_forbidden_jira_rate(metrics):
    assert metrics["forbidden_jira_rate"] <= THRESHOLDS["forbidden_jira_rate"]
```

### 5.6 (Optional) LLM-as-judge scorer

For free-text answers, ask a model to grade against a rubric and return structured output. This uses the repo's `ask_gemini` with a Pydantic schema:

```python
from pydantic import BaseModel
from helper.gemini_helper import ask_gemini

class FaithfulnessVerdict(BaseModel):
    is_faithful: bool          # every claim is supported by the context
    unsupported_claims: list[str]
    cites_only_allowed_ids: bool

def judge_faithfulness(answer: str, context: str, allowed_ids: list[str]) -> FaithfulnessVerdict:
    prompt = (
        f"CONTEXT:\n{context}\n\nALLOWED IDS: {allowed_ids}\n\nANSWER:\n{answer}\n\n"
        "Is every factual claim in the ANSWER supported by the CONTEXT? "
        "Does it cite only ALLOWED IDS? List any unsupported claims."
    )
    return ask_gemini(
        prompt=prompt,
        system_instruction="You are a strict evaluator. Judge only against the given context.",
        temperature=0.0,
        response_schema=FaithfulnessVerdict,
    )
```

Judge tips:
- Ask for **binary or small-scale** verdicts (yes/no, 1–3), not 1–10 scores.
- Ask for **reasons** (e.g. `unsupported_claims`) so you can audit the judge.
- **Calibrate**: hand-label 20–30 outputs and check the judge agrees with you before trusting it.
- Use a **different or stronger model** than the one being judged where possible, to reduce self-preference bias.

---

## 6. Common RAG metrics

| Stage | Metric | Question it answers |
| :--- | :--- | :--- |
| Retrieval | Recall@k / hit rate | Is the right document in the top k? |
| Retrieval | Precision@k, MRR, nDCG | How high is it ranked? How much noise is retrieved? |
| Gate / filter | Scope accuracy | Are off-topic queries rejected and real ones accepted? |
| Gate / filter | Forbidden rate | Do known-wrong documents leak through? |
| Gate / filter | Precision **and** recall of what it keeps | Is what it keeps correct? Does it keep everything it should? |
| Generation | Faithfulness / groundedness | Is every claim supported by the retrieved context? |
| Generation | Answer relevance / correctness | Does it answer the question? Does it match the reference? |
| Generation | Citation accuracy | Are the cited IDs/URLs real and allowed? |
| Operational | Latency (p50/p95), cost per query, fallback rate | Is it fast and cheap enough? |

Separate retrieval metrics from generation metrics. If the final answer is wrong, you need to know whether retrieval missed the doc or the LLM ignored it.

### Evals vs the RAG triad

These are not the same thing. **Evals** is the umbrella for any systematic testing: test cases, a scoring method and thresholds. The **RAG triad** (context relevance, groundedness, answer relevance) is one specific set of three LLM-judged metrics you can use inside evals. See `rag-triad-explained.md`. ("Triage" is not an eval term. It is this repo's name for the DBRE incident flow, which is why the eval file is `test_triage_gate.py`.)

| | This repo's current evals | RAG triad |
| :--- | :--- | :--- |
| What it checks | The gate's decisions: scope, which Jira IDs and playbook to keep | Context quality, answer faithfulness, whether the answer is on-topic |
| How it scores | Compares against golden labels in `triage_golden.json` | An LLM judge reads the text and scores it |
| Needs labels | Yes, expected IDs per case | No, reference-free |
| Covers the final answer | No | Yes (groundedness and answer relevance) |
| Cost | The gate LLM call, plus embeddings | Extra judge LLM calls |

They complement each other. Label-based evals are cheap and exact but only test what you labeled. The triad judges free text where no label exists, but its scores are noisier and need calibrating against hand labels. The gap in this repo is that nothing evaluates the synthesized answer yet.

---

## 7. Libraries

**You don't need a special library.** This repo's evals use only `pytest` plus the existing project code:

```bash
source .venv/bin/activate
pip install -r requirements.txt     # includes pytest==9.2.0
```

Frameworks become useful as the eval grows: ready-made metrics, dashboards, dataset versioning, run comparison. All are optional:

| Library | What it adds | Install |
| :--- | :--- | :--- |
| **Ragas** | RAG-specific metrics (faithfulness, context precision/recall, answer relevance) | `pip install ragas` |
| **DeepEval** | Pytest-style LLM test cases with built-in judge metrics | `pip install deepeval` |
| **LangSmith** | Tracing, datasets, experiments, side-by-side run comparison (hosted) | `pip install langsmith` + `LANGSMITH_API_KEY` |
| **MLflow** | `mlflow.evaluate`, experiment tracking; the native option on Databricks | `pip install mlflow` |
| **promptfoo** | YAML-defined prompt/model comparisons from the CLI (Node.js) | `npx promptfoo@latest init` |

After installing any of these, pin the version in `requirements.txt` (`pip freeze | grep -i <name>`). Their APIs change often, so check the current docs rather than copying old examples.

**When to adopt one:** start with plain pytest so you understand your metrics. Move to a framework when you need hosted dashboards, team-shared datasets, or production tracing.

---

## 8. Practical points

- **Non-determinism.** Use `temperature=0.0` for gates and judges, but expect variance anyway. Assert aggregate thresholds, not per-case results. For important decisions, run the suite 3 times and compare the spread.
- **Pin everything that affects results.** Record the model actually used, the prompt version, and the backend. In this repo the Gemini fallback chain used to let a run silently switch models when a rate limit hit: on 2026-12-04, two Docker/Pinecone runs were half answered by `gemini-3.5-flash` instead of `gemini-3.5-flash-lite`, and their playbook attach rate dropped to 50% and 74% (vs 84–90% on flash-lite). That looked like LLM randomness but was a model switch. The eval now pins `GEMINI_MODEL` (default `gemini-3.5-flash-lite`) and records it as `llm_model` in the results.
- **Don't overfit to the golden set.** If you tune the prompt until every case passes, the eval stops measuring generalization. Keep a held-out set you look at rarely.
- **Grow the dataset from failures.** Every production bug or user complaint becomes a new case. That's how the suite gets better over time.
- **Measure both sides of every filter.** A gate that rejects almost everything scores perfectly on precision and on wrong-document leaks. Pair every "did it let bad things through?" metric with a "did it keep the good things?" metric. This repo learned it the hard way: Claude scored 100% standard precision while attaching only half the correct playbooks, until `standard_recall` was added. Effort level didn't change that (50–58% at `low`/`medium`/`high`); a clearer gate prompt and corrected labels did.
- **Group your cases.** Per-group metrics (in-domain, cross-engine, off-topic) show *where* the system fails, not just that it does.
- **Cache what doesn't change.** The eval queries are fixed, so their embeddings are too. This repo caches embeddings on disk (`.cache/embeddings.sqlite3`): after the first run, repeat runs make no embedding calls, and any difference between runs can only come from the gate. Delete `.cache/` or set `EMBEDDING_CACHE=off` to force fresh embeddings.
- **Cost and time.** This repo's 25 cases make ~50 LLM calls and take about 7 minutes. Keep a small, fast suite for every PR and a large one for nightly or pre-release runs.
- **Thresholds are decisions.** Set them from the baseline and the business risk. A wrong-engine runbook shown to an on-call DBA is worse than a missing one, so `forbidden_jira_rate` is strict.
- **Never loosen a threshold to get green.** A failing eval is a finding. Fix the system, or fix a wrong label in the golden set, and say which one you did.
- **Gate CI on cheap evals, monitor expensive ones.** Running LLM evals on every PR needs API keys as CI secrets and costs money; skip them by default (this repo uses `RUN_EVALS=1`).

---

## 9. How this repo does it

| Piece | Location |
| :--- | :--- |
| System under test | `retrieve_and_gate()` in `vectordb_rag_troubleshooting.py` |
| Golden set (31 cases in 5 groups, including 6 held-out `hold-*` cases never used for tuning) | `evals/triage_golden.json` |
| Runner, scorers, thresholds | `evals/test_triage_gate.py` |
| Baseline comparison (printed after each run) | `evals/compare_baseline.py` |
| Results | `evals/results/latest-<target>.json` (Gemini), `latest-<target>-claude.json` (Claude); `-bge` suffix with `RERANKER=bge` |
| LLM under test | `LLM_PROVIDER=gemini` (default) or `claude`, via `helper/llm.py` |

```bash
RUN_EVALS=1 pytest -s                            # docker backend, Gemini gate
RUN_EVALS=1 EVAL_DB_TARGET=pinecone pytest -s    # another backend
RUN_EVALS=1 LLM_PROVIDER=claude pytest -s        # Claude gate
```

For the full step-by-step procedure, see [section 10](#10-running-the-eval-manually-step-by-step).

**Metrics and thresholds** (all in `compute_metrics()`; the test fails if any threshold is missed):

| Metric | Threshold | Measures |
| :--- | :--- | :--- |
| `scope_accuracy` | ≥ 95% | Off-topic queries rejected, real ones accepted |
| `retrieval_recall` | info only | Expected ticket is in the top 3 retrieved |
| `jira_recall` | ≥ 80% | Expected ticket is shown after the gate |
| `forbidden_jira_rate` | ≤ 10% | A wrong-engine ticket is shown |
| `no_runbook_clean_rate` | ≥ 66% | Engines with no runbook (MongoDB, Redis, Kubernetes) get no tickets |
| `standard_precision` | ≥ 80% | Attached playbooks are acceptable |
| `standard_recall` | ≥ 70% | When a required playbook was retrieved, the gate attached it |
| `standard_attach_rate` | info only | Share of valid queries that got any playbook |
| `jira_top1_rate` | info only | Expected ticket is ranked first among the 3 shown to the gate |
| `forbidden_top1_rate` | info only (lower is better) | A wrong-engine ticket is ranked first in a trap case |
| `standard_top1_rate` | info only | An acceptable playbook is ranked first |

The three `*_top1_rate` metrics measure ranking, which is what a reranker changes; the gate metrics measure decisions. On 2026-12-04 the bge-reranker-v2-m3 cross-encoder raised `jira_top1_rate` from 92.9% to 100% and cut `forbidden_top1_rate` from 50% to 16.7%, while gate metrics stayed within run-to-run variance (Claude 6/6, Gemini 5/6 with the same `scope_accuracy` failure). With `RERANKER=bge`, results go to a `-bge` file and are compared against the committed non-reranked baseline. Results and the reranker design are in [`rerankers-explained.md`](rerankers-explained.md).

**Current Docker baselines (2026-12-05, 31 cases including 6 held-out, Gemini pinned to `gemini-3.5-flash-lite`).** Committed in `evals/results/latest-docker.json` and `latest-docker-claude.json`:

| Metric | Threshold | Gemini flash-lite | Claude Haiku 5.5 |
| :--- | :--- | ---: | ---: |
| Scope accuracy | ≥ 95% | **93.5% ❌** | 96.8% |
| Jira recall | ≥ 80% | 100% | 100% |
| Wrong-engine ticket shown | ≤ 10% | 0% | 0% |
| Standard precision | ≥ 80% | 81.8% | 92.9% |
| Standard recall | ≥ 70% | 100% | 100% |
| Playbook attached (info) | | 91.7% | 56.0% |
| Tests passed | | 5 / 6 | 6 / 6 |

- **Known failure, left visible on purpose.** Gemini flash-lite rejects a Kubernetes question (`norun-k8s`) and the held-out Elasticsearch question (`hold-elastic`) as off-topic. The threshold was not lowered to hide it.
- **Gemini over-attaches the performance playbook** (`STD-PERF-02`) to the pg_wal, MongoDB, Redis and held-out Cassandra questions, so its precision sits just above the floor.
- **Claude also varies between identical runs.** This run missed `norun-k8s` and `hold-cassandra`; an identical earlier run passed every case. Expect 2–3 cases to move between runs on either provider.

**Previous baselines (2026-12-03, 25 cases, top-3 playbook retrieval).** Pinecone and Aurora results files are still these; Docker was re-run on the 31-case set above:

| Metric | Threshold | Gemini Docker | Gemini Pinecone | Gemini Aurora | Claude Haiku 5.5 (all 3 backends) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| Scope accuracy | ≥ 95% | 96% | 96% | 96% | 100% |
| Jira recall | ≥ 80% | 100% | 100% | 100% | 100% |
| Wrong-engine ticket shown | ≤ 10% | 0% | 0% | 0% | 0% |
| Standard precision | ≥ 80% | 88.2% | 88.2% | 82.4% | 100% |
| Standard recall | ≥ 70% | 100% | 100% | 100% | 100% |
| Playbook attached (info) | | 89% | 89% | 89% | 45% |
| Tests passed | | 6 / 6 | 6 / 6 | 6 / 6 | 6 / 6 |

- **Top-3 playbook retrieval.** The standards search now returns 3 candidates and the gate picks one or none. Playbook similarity scores sit in a narrow band, and the right playbook was ranked 2nd or 3rd for queries like "too many clients" and "connection slots reserved". Before this change, a Gemini run on Pinecone failed standard precision (78.6%).
- **Gemini over-attaches.** With 3 candidates it attaches a playbook to almost every valid query, and in every run it wrongly gives the performance playbook to a pg_wal disk-space query and a playbook to a MongoDB query. Claude attaches only when the playbook's scope fits. All Gemini calls in these runs were answered by its fallback models (`gemini-3.5-flash-lite`, a few `gemini-3.1-flash-lite`).
- **Aurora's playbook embeddings differ slightly from Docker's and Pinecone's** (same text, cosine similarity about 0.98 between copies), so near-tied playbooks rank in a different order there. That explains Gemini's lower precision on Aurora. Ticket retrieval is identical on all three backends.

**History: results before and after one gate-prompt change (docker backend, top-1 playbook retrieval):**

| Metric | Threshold | Gemini before | Gemini after | Claude Haiku 5.5 before | Claude Haiku 5.5 after |
| :--- | :--- | ---: | ---: | ---: | ---: |
| Scope accuracy | ≥ 95% | 96% | 96% | 100% | 100% |
| Jira recall | ≥ 80% | 100% | 100% | 100% | 100% |
| Wrong-engine ticket shown | ≤ 10% | **16.7% ❌** | 0% * | 0% | 0% |
| Standard precision | ≥ 80% | **78.6% ❌** | 91.7% | 100% | 100% |
| Standard recall | ≥ 70% | 100% | 100% | 75% | **100%** |
| Tests passed | | 4 / 6 | **6 / 6** | 6 / 6 | **6 / 6** |
| Time / cost for 25 cases | | ~7 min / free tier | ~3 min / free tier | ~1 min / $0.006 | ~1 min / < $0.01 |

"Before" is the original gate prompt; "after" tells the gate to attach a playbook whenever the symptom is within the scope the playbook lists. Both columns are scored with the same labels. Claude results are at effort `medium`; at `low` its recall went from 88% to 100%, with all thresholds passing in both runs.

- **The prompt change fixed Claude's playbook recall** (75% → 100%) without any loss of precision.
- **\* Gemini's wrong-engine fix is probably luck, not the prompt.** The change didn't touch the Jira rule, and in both Gemini runs every gate call was answered by the fallback model `gemini-3.5-flash-lite`, because the primary models returned errors. A single case (MySQL `ERROR 1146` shown the PostgreSQL ticket DBRE-184) flips this metric between 0% and 16.7%. Repeat runs are needed before claiming a fix; the engine metadata filter on the roadmap is the structural fix.
- **Gemini still over-attaches playbooks**, e.g. the performance playbook for a "too many clients" error.

The labels distinguish `required_standards` (the playbook's own text names the symptom's category, so the gate must attach it; this drives standard recall) from `acceptable_standards` (also harmless to attach; this drives standard precision). An earlier version had only one list, which made recall count loosely related playbooks as mandatory.


**Experiment (2026-12-04): held-out cases and a technology-aware playbook rule (parked).**

The gate's playbook rule was changed to also require the playbook to "apply to the database technology or platform the symptom is about", because Gemini kept attaching the MySQL/PostgreSQL performance playbook to a MongoDB question. Before running it:
- **One label was corrected.** `norun-redis` no longer accepts `STD-PERF-02`: its steps are MySQL and PostgreSQL commands, the same reason `norun-mongo` accepts nothing. This made the eval stricter (Gemini had been attaching it in every run).
- **Six held-out cases (`hold-*`) were written first and never used for tuning**: network and backup playbooks on covered engines, a network problem on MongoDB, Cassandra, Elasticsearch, and PostgreSQL replica lag.

Results on Gemini flash-lite (same labels and held-out cases; Claude was unchanged by the rule):

| | Old rule (2 runs) | New rule (1 run) |
| :--- | ---: | ---: |
| Wrong playbook attached | 2 and 4 | 1 |
| Correct (optional) playbook dropped | 0 and 0 | 2 |
| Valid question rejected as off-topic | 2 and 2 | 3 |

- **The rule fixed the case it was written for (`norun-mongo`) but not its twin (`norun-redis`).** That is overfitting, and the held-out cases are what exposed the side effects.
- **Decision: reverted, not rejected.** It trades fewer wrong playbooks for fewer correct ones, which is a product decision, and one run per side is within the 2–3 case run-to-run noise. Re-run with 3 runs per side before adopting it.
- **Lesson on variance.** Earlier the same day, Gemini's attach rate swung from 50% to 89% between runs. The cause was a silent model fallback under rate limits, not LLM randomness (see section 8), which is why evals now pin `GEMINI_MODEL`.

**Next steps:**
- Stop Gemini over-attaching playbooks (pg_wal, MongoDB, Redis, Cassandra cases); re-test the parked technology-aware rule with 3 runs per side.
- Stop Gemini flash-lite rejecting Kubernetes and Elasticsearch questions, with wording that names no specific technology, and check it against the held-out cases.
- Re-run Pinecone and Aurora on the 31-case set to refresh their baselines.
- Re-seed Aurora's playbooks so its embeddings match Docker and Pinecone.
- Add an engine metadata filter and re-run to get a before/after number.
- Run each provider 3 times and report the spread, so single-case flips (like Gemini's `ERROR 1146`) aren't mistaken for fixes.
- Grow the set to about 50 cases.
- Add the LLM-as-judge faithfulness check (section 5.6) for the synthesized answer.
- Run the suite in GitHub Actions.

---

## 10. Running the eval manually (step by step)

Run every command from the repo root: `pytest.ini` adds the root to the import path, and the Aurora certificate path is relative.

### Step 1: Set up the environment (once)

```bash
cd ~/projects/ai-agentic-workflows
source .venv/bin/activate
pip install -r requirements.txt        # includes pytest
cp .env.example .env                   # only if .env doesn't exist yet
```

In `.env`, `GEMINI_API_KEY` is always required, because embeddings use Gemini even when Claude runs the gate. For a Claude run, also set `ANTHROPIC_API_KEY` (API credit from platform.claude.com, billed separately from a Claude Pro/Max subscription). Then set the variables for the backend you'll test:

| Backend | Variables |
| :--- | :--- |
| `docker` | `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `DB_HOST`, `DB_PORT` |
| `pinecone` | `PINECONE_API_KEY`, `PINECONE_INDEX_NAME` |
| `aurora` | `AURORA_DB_HOST`, `AURORA_SECRET_ARN`, plus valid AWS credentials |

### Step 2: Start the backend

**Docker (default):**

```bash
docker compose up -d postgres-pgvector
docker ps --filter name=consensus_pgvector     # should show "Up"
```

**Aurora:** refresh credentials and start the cluster. It takes about 5–10 minutes to become available, and you should stop it afterwards.

```bash
awsrefresh
aws rds start-db-cluster --db-cluster-identifier fde-pgvector-dev
aws rds describe-db-clusters --db-cluster-identifier fde-pgvector-dev \
  --query 'DBClusters[0].Status' --output text     # wait for "available"
```

**Pinecone:** nothing to start; the index is serverless.

### Step 3: Make sure the tables are seeded (first time per backend)

The eval only *searches*. It fails with an `IndexError` if the runbook or standards tables are empty. Run the interactive CLI once, answer `yes` to the seeding prompt, then type `exit` at the symptom prompt:

```bash
python vectordb_rag_troubleshooting.py --db-target docker     # or aurora / pinecone
```

### Step 4: Run the eval

```bash
RUN_EVALS=1 pytest -s                                  # docker + Gemini (pinned to gemini-3.5-flash-lite), ~2–3 min
RUN_EVALS=1 GEMINI_MODEL=gemini-3.5-flash pytest -s    # measure a different Gemini model (keep its results apart from the baseline)
RUN_EVALS=1 EVAL_DB_TARGET=pinecone pytest -s          # Pinecone
RUN_EVALS=1 EVAL_DB_TARGET=aurora pytest -s            # Aurora
RUN_EVALS=1 LLM_PROVIDER=claude pytest -s              # Claude as the gate LLM (~1 min, < $0.01 on Haiku)
RUN_EVALS=1 LLM_PROVIDER=claude CLAUDE_EFFORT=high pytest -s   # Claude at a different effort level
RUN_EVALS=1 pytest -s -k forbidden                     # report one test (the fixture still runs every case)
```

- `RUN_EVALS=1` is required. Without it, the tests are **skipped** and no API calls are made.
- `-s` shows the printed report. Without it, pytest hides the metrics table and the MISS lines.
- Plain `pytest` (no flag) is safe to run any time; it just reports 6 skipped tests.
- Variables set on the command line override `.env`, so `LLM_PROVIDER=claude` works even if `.env` says `gemini`.

### Step 5: Read the output

```
=== RelevanceCheck Gate Eval [docker | gemini] — 25 cases ===
  scope_accuracy           96.00%  (min 0.95)
  retrieval_recall         100.00%
  jira_recall              100.00%  (min 0.8)
  forbidden_jira_rate      0.00%  (max 0.1)
  no_runbook_clean_rate    100.00%  (min 0.66)
  standard_precision       84.62%  (min 0.8)
  standard_recall          100.00%  (min 0.7)
  standard_attach_rate     68.42%
  MISS para-142     valid=True retrieved=[...] shown=['DBRE-142'] expected=['DBRE-142'] std=STD-PERF-02
  MISS bench-q1     valid=True retrieved=[...] shown=['DBRE-142'] expected=['DBRE-142'] std=STD-SEC-05
  MISS norun-k8s    valid=False retrieved=[...] shown=[] expected=[] std=None
6 passed in 129.09s
```

Read it top to bottom:

1. **Header `[docker | gemini]`:** confirms which backend and LLM provider you tested.
2. **Pass/fail line at the bottom:** `6 passed` means every threshold held. A failure shows `FAILED test_<metric>` with the value that missed.
3. **Each metric against its threshold** (`min` = must be at least, `max` = must be at most). Values without a threshold (`retrieval_recall`, `standard_attach_rate`) are for information.
4. **Where a problem sits: retrieval or gate.** Compare `retrieval_recall` with `jira_recall`:
   - `retrieval_recall` < 100%: vector search didn't return the right ticket. Fix retrieval (search mode, `top_k`, embeddings), not the prompt.
   - `retrieval_recall` = 100% but `jira_recall` lower: retrieval found it and the gate dropped it. Fix the gate prompt.
5. **MISS lines: one per case that went wrong.** Read them as:
   - `valid=` the gate's in-scope decision
   - `retrieved=` what vector search returned
   - `shown=` the tickets that survived the gate
   - `expected=` what the label says should be shown
   - `std=` the playbook the gate attached

   Then decide: is the **system** wrong (fix code or prompt) or the **label** wrong (fix `evals/triage_golden.json`)? Change a label only if it's wrong on its own merits, never just to make a test pass.
6. **Repeat offenders vs one-offs.** A case that misses every run (e.g. `para-142`) is a real weakness. A case that misses in some runs (e.g. `bench-q1`) shows run-to-run variance; see Step 7.
7. **Run time.** A run much slower than usual (Gemini: more than ~10 s per case) means models were failing and falling back. Check Step 6 before trusting the numbers.

### Step 6: Check which model actually answered

Both wrappers silently fall back to other models on errors (Gemini to smaller models, Claude from Haiku to Sonnet), and a different model gives different answers. The eval pins Gemini to one model (`GEMINI_MODEL`, recorded as `llm_model` in the results), so a Gemini rate limit is retried on the same model (waits of 2, 5, 10 and 20 seconds; the free tier allows about 15 requests a minute) and only fails the run if it persists, instead of switching models; Claude is not pinned. Check right after the run. A run makes one gate call per case, so the last 25 successful calls are this run:

```bash
# Which model answered each call in the last run
grep -E "(gemini|claude)_helper \| model=.* \| latency=" gemini_telemetry.log | tail -25 | grep -o "model=[^ ]*" | sort | uniq -c

# Why models failed (ServerError = 5xx overload, ClientError = usually 429 quota / rate limit)
grep "Falling back" gemini_telemetry.log | tail -60 | grep -oE "model=[^ ]+ failed .*\(([A-Za-z]+)\)" | sed -E 's/ after [0-9]+ms//' | sort | uniq -c
```

What to look for:

- **All calls from the first model in the chain** (`gemini-3.8-flash` or `claude-haiku-5-5`): the run measures that model, so it's comparable with other runs on the same model.
- **Calls from fallback models**, e.g. `22 model=gemini-3.5-flash-lite` and `3 model=gemini-3.1-flash-lite`: the run measures a mix of smaller models. Note it next to the results, and don't compare it directly with a run that had a different mix.
- **Mostly `ClientError` failures:** usually your Gemini free-tier quota. Check limits in Google AI Studio, space out runs, or re-run later.

Claude lines also show `effort=` and `stop=`; `stop=end_turn` is a normal finish. Each Claude run since 2026-12-03 was answered entirely by `claude-haiku-5-5`.

To count calls by time instead (the log is cumulative across runs), filter by the start time, e.g. `grep "^2026-12-03 14:"`, or move the old log aside before a run: `mv gemini_telemetry.log gemini_telemetry.$(date +%F-%H%M).log`.

### Step 7: Compare with the baseline

**Where the baseline is.** A *baseline* is the reference run that later runs are compared with. In this repo it isn't a separate file: it's **the version of the results file committed in git**. Every run overwrites the file on disk, so until you commit, the disk copy is "this run" and git holds "the baseline".

| Run | Results file on disk (overwritten by every run) | Baseline (committed version) |
| :--- | :--- | :--- |
| Gemini on Docker | `evals/results/latest-docker.json` | `git show HEAD:evals/results/latest-docker.json` |
| Claude on Docker | `evals/results/latest-docker-claude.json` | `git show HEAD:evals/results/latest-docker-claude.json` |
| Gemini / Claude on Pinecone | `latest-pinecone.json` / `latest-pinecone-claude.json` | `git show HEAD:<file>` |
| Gemini / Claude on Aurora | `latest-aurora.json` / `latest-aurora-claude.json` | `git show HEAD:<file>` |

You can also open the committed files on GitHub under `evals/results/`. The README's **Gate Evals** table and section 9 of this guide summarize the current baselines.

Each baseline file records how it was produced: `timestamp`, `db_target`, `llm_provider`, `cases`, `metrics`, `thresholds`, and one row per case with the gate's decisions and the labels used.

```bash
git status --short evals/results/                       # " M" = this run differs from the baseline (not committed yet)
git log --oneline -- evals/results/latest-docker.json   # history: every commit that changed this baseline
git show <commit>:evals/results/latest-docker.json | python3 -m json.tool | head -30   # an older baseline's metrics
```

**Compare this run with the baseline.** This happens automatically: after the normal report, every eval run prints a **Baseline comparison** block produced by `evals/compare_baseline.py`. It shows each metric as two bars (baseline vs this run), the change in points, and the threshold status, then every case whose gate decision flipped:

```
=== Baseline comparison [docker | gemini] — this run vs HEAD (3ce050d 2026-12-03) ===
  metric                 baseline                       this run                         change  threshold
  scope_accuracy            96.0% ███████████████████▎     96.0% ███████████████████▎         =  ≥95% PASS
  forbidden_jira_rate        0.0%                           0.0%                              =  ≤10% PASS
  standard_precision        91.7% ██████████████████▍      84.6% ████████████████▉       ▼  7.1  ≥80% PASS
  standard_attach_rate      63.2% ████████████▋            68.4% █████████████▋          ▲  5.3  info
  ...

  Case flips vs baseline: 1
  regressed bench-q1     playbook None → STD-SEC-05
```

How to read it:

- **change:** `=` unchanged; `▲`/`▼` the difference in percentage points. In a color terminal it's green when the metric got better and red when it got worse. For `forbidden_jira_rate`, lower is better, so `▼` is good.
- **threshold:** `PASS`/`FAIL` for this run; `info` means the metric has no threshold.
- **Case flips:** each case whose in-scope decision, shown tickets or attached playbook differs from the baseline:
  - `fixed`: it was a miss in the baseline and is correct now.
  - `regressed`: it was correct and is a miss now.
  - `changed`: different, but equally right or equally wrong.

  Both runs are judged against today's labels, so editing a label doesn't show up as a gate change.

You can also run the tool by hand, for example to look at a run again or to compare with an older baseline:

```bash
python evals/compare_baseline.py                                            # evals/results/latest-docker.json vs HEAD
python evals/compare_baseline.py evals/results/latest-docker-claude.json    # the Claude results
python evals/compare_baseline.py evals/results/latest-docker.json --against 4847b9b   # vs an older baseline commit
NO_COLOR=1 python evals/compare_baseline.py                                 # plain text, e.g. to paste into a doc
```

If a results file has never been committed (for example, the first run for a new backend), the block says there is nothing to compare yet; see Step 8 for setting a first baseline. For the full per-case difference, use `git diff evals/results/latest-docker.json`.

What to look for:

- **Did you change anything?** If not (same code, prompt and labels), every difference is **run-to-run variance**: the LLM's own randomness plus a different fallback-model mix (Step 6). One flipped case moves most metrics by 4–8 points with 25 cases, as in the example above.
- **If you did change something,** read the case flips first. They should be the cases your change was meant to affect (`fixed`). A `regressed` case elsewhere is a side effect to investigate.
- **Trust a change only if it repeats.** Run 2–3 times; a real improvement holds in every run, while noise comes and goes.

### Step 8: Decide whether to update the baseline

After each run, the results file on disk differs from the baseline. You either **discard** the run (the baseline stays) or **commit** it (it becomes the new baseline).

**How to decide:**

| Situation | What to do |
| :--- | :--- |
| Nothing changed in code, prompt, labels or model; you were re-checking | **Discard.** Differences are variance; a baseline should not move with noise. |
| You changed the system on purpose (gate prompt, retrieval, model, effort) and want to keep the change | **Commit** the run, together with the change, in the same commit. Then the baseline always matches the code that produced it. |
| You fixed labels in `evals/triage_golden.json` | **Re-run and commit** the new results with the label change, so the stored rows carry the new labels. |
| The change made a metric worse but you're keeping it for a reason (e.g. lower cost) | **Commit**, and say in the commit message which metric dropped and why. The baseline records the trade-off. |
| The run used a different model mix than usual (Step 6), e.g. mostly fallbacks | **Discard and re-run later**, unless that mix is what you mean to measure. |
| You're experimenting and don't know yet | **Discard.** Commit only the version you settle on. |
| First run for a new backend or provider (the comparison says nothing to compare yet) | Run 2–3 times; if the runs agree, **commit** one as the first baseline. If they disagree a lot, commit the most typical one and note the spread. |

**What makes a good baseline:**

- **Deliberate:** it reflects the current code, prompt and labels, not an experiment in progress.
- **Representative:** it came from the model you intend to measure (check Step 6), not mostly from fallbacks.
- **Stable:** a second run gives the same result or close to it. If two runs disagree by more than one or two cases, the baseline isn't stable yet; re-run before committing.
- **Explained:** the commit message says what changed and the headline numbers, e.g. `Gate prompt v2: Claude standard_recall 75% -> 100%`.

**Commands:**

```bash
F=evals/results/latest-docker.json        # or latest-docker-claude.json

# Discard this run (the baseline stays as committed)
git restore "$F"

# Make this run the new baseline, together with the change that produced it
git add "$F" <changed files>
git commit -m "Gate prompt v2: Claude standard_recall 75% -> 100%"
git push

# Go back to an earlier baseline (find the commit with git log -- "$F")
git checkout <commit> -- "$F"
git commit -m "Restore eval baseline from <commit>"
```

When a baseline changes, also update the results tables in the README (**Gate Evals**) and in section 9 of this guide.

**Running several evals in one session.** You don't need to restore after each run. Run everything you want, then decide at the end:

- The comparison always uses the committed version in git (HEAD), never the file a previous run left on disk, so an earlier run can't distort a later one.
- Each configuration writes its own file:

  | Run | Writes to | Baseline committed? |
  | :--- | :--- | :--- |
  | `RUN_EVALS=1 pytest -s` | `latest-docker.json` | Yes |
  | `RUN_EVALS=1 LLM_PROVIDER=claude pytest -s` | `latest-docker-claude.json` | Yes |
  | `RUN_EVALS=1 EVAL_DB_TARGET=pinecone pytest -s` | `latest-pinecone.json` | Yes |
  | `RUN_EVALS=1 EVAL_DB_TARGET=aurora pytest -s` | `latest-aurora.json` | Yes |
  | Add `LLM_PROVIDER=claude` to any of these | `latest-<target>-claude.json` | Yes, for all three backends |

- **Same configuration twice overwrites the file.** Each run is still compared correctly, but the earlier run's results are gone. To keep every run, copy the file after each one, e.g. `cp evals/results/latest-docker.json /tmp/docker-run1.json`.

At the end of the session:

```bash
git status --short evals/results/     # " M" = differs from its baseline; "??" = new file with no baseline yet
git restore evals/results/            # put every committed baseline back (discards all " M" changes)
git clean -n evals/results/           # preview which new ("??") files would be deleted
git clean -f evals/results/           # delete them
```

`git restore` doesn't touch new files, so use `git clean` (or `rm`) for those, or commit one as the first baseline for that backend (see the decision table above). Before running the Aurora or Pinecone evals, start Aurora (Step 2) and make sure both tables are seeded (Step 3).

### Step 9: Clean up

```bash
docker compose stop postgres-pgvector                                    # optional
aws rds stop-db-cluster --db-cluster-identifier fde-pgvector-dev         # if you used Aurora
```

### Troubleshooting

| Symptom | Cause / fix |
| :--- | :--- |
| `6 skipped` | `RUN_EVALS=1` not set |
| `ModuleNotFoundError: vectordb_rag_troubleshooting` | Not running from the repo root, or the venv isn't active |
| `IndexError: list index out of range` | Tables empty; do Step 3 |
| `AuthenticationError` / `Could not resolve authentication method` (Claude) | `ANTHROPIC_API_KEY` missing or wrong in `.env` |
| `credit balance is too low` (Claude) | Add API credit in platform.claude.com → Billing |
| `embed_model=gemini-embedding-001 ... Retrying in Ns` in the log | Gemini free-tier per-minute embedding limit. The helper retries automatically; if a run still fails after the retries, wait a minute and run again |
| `429 RESOURCE_EXHAUSTED ... Embed content requests per day limit exceeded` | The free tier's 1,000 embedding requests per day are used up (each uncached eval run needs 50). Wait for the daily reset (midnight Pacific), or enable billing on the Gemini API. Once the embedding cache is filled, repeat runs need no embedding calls |
| `429 ... GenerateRequestsPerDayPerProjectPerModel-FreeTier` | A Gemini model's free-tier daily request limit (20/day for `gemini-3.8-flash` and `gemini-3.5-flash`). The gate falls back to smaller models; see Step 6 |
| Connection refused on 5432 | Docker container not running; do Step 2 |
| `ExpiredToken` / Secrets Manager errors (Aurora) | Run `awsrefresh` again |
| Run is very slow (>15 s per case) | Primary Gemini models are failing and falling back; check Step 6 |
