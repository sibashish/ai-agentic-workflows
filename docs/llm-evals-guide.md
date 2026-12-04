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
- **Pin everything that affects results.** Record the model actually used, the prompt version, and the backend. In this repo the Gemini fallback chain means a run can silently switch to `gemini-3.5-flash-lite`; check `gemini_telemetry.log` before trusting a baseline.
- **Don't overfit to the golden set.** If you tune the prompt until every case passes, the eval stops measuring generalization. Keep a held-out set you look at rarely.
- **Grow the dataset from failures.** Every production bug or user complaint becomes a new case. That's how the suite gets better over time.
- **Measure both sides of every filter.** A gate that rejects almost everything scores perfectly on precision and on wrong-document leaks. Pair every "did it let bad things through?" metric with a "did it keep the good things?" metric. This repo learned it the hard way: Claude scored 100% standard precision while attaching only half the correct playbooks, until `standard_recall` was added. Effort level didn't change that (50–58% at `low`/`medium`/`high`); a clearer gate prompt and corrected labels did.
- **Group your cases.** Per-group metrics (in-domain, cross-engine, off-topic) show *where* the system fails, not just that it does.
- **Cost and time.** This repo's 25 cases make ~50 LLM calls and take about 7 minutes. Keep a small, fast suite for every PR and a large one for nightly or pre-release runs.
- **Thresholds are decisions.** Set them from the baseline and the business risk. A wrong-engine runbook shown to an on-call DBA is worse than a missing one, so `forbidden_jira_rate` is strict.
- **Never loosen a threshold to get green.** A failing eval is a finding. Fix the system, or fix a wrong label in the golden set, and say which one you did.
- **Gate CI on cheap evals, monitor expensive ones.** Running LLM evals on every PR needs API keys as CI secrets and costs money; skip them by default (this repo uses `RUN_EVALS=1`).

---

## 9. How this repo does it

| Piece | Location |
| :--- | :--- |
| System under test | `retrieve_and_gate()` in `vectordb_rag_troubleshooting.py` |
| Golden set (25 cases, 5 groups) | `evals/triage_golden.json` |
| Runner, scorers, thresholds | `evals/test_triage_gate.py` |
| Results | `evals/results/latest-<target>.json` (Gemini), `latest-<target>-claude.json` (Claude) |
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

**Results (2026-12-03, docker backend, 25 cases), before and after one gate-prompt change:**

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

**Next steps:**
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
RUN_EVALS=1 pytest -s                                  # docker + Gemini, all 25 cases (~1–7 min, depends on Gemini fallbacks)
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

Both wrappers silently fall back to other models on errors (Gemini to smaller models, Claude from Haiku to Sonnet), and a different model gives different answers. Check right after the run. A run makes one gate call per case, so the last 25 successful calls are this run:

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

**Where the baseline is.** Each provider has one results file, and the version committed in git is the baseline:

| Provider | Results file (overwritten by every run) | Baseline |
| :--- | :--- | :--- |
| Gemini | `evals/results/latest-<target>.json` | The committed version of that file (`git show HEAD:<file>`), also visible on GitHub |
| Claude | `evals/results/latest-<target>-claude.json` | Same |

The README and section 9 of this guide summarize the current baselines. To see how a baseline changed over time:

```bash
git log --oneline -- evals/results/                                   # commits that changed a baseline
git show <commit>:evals/results/latest-docker.json | python3 -m json.tool | head -30   # an older baseline's metrics
```

**Compare this run with the baseline.** Set `F` to the file you just produced, then run the snippet. It prints the metrics side by side and every case whose decision changed (`FLIP`):

```bash
F=evals/results/latest-docker.json        # or latest-docker-claude.json
python3 - "$F" <<'EOF'
import json, subprocess, sys
f = sys.argv[1]
base = json.loads(subprocess.run(["git", "show", f"HEAD:{f}"], capture_output=True, text=True, check=True).stdout)
new = json.load(open(f))
print(f"{'metric':<24}{'baseline':>10}{'this run':>10}")
for k, v in new["metrics"].items():
    b = base["metrics"].get(k)
    print(f"{k:<24}{b if b is None else f'{b:.1%}':>10}{v:>10.1%}{'   <- changed' if b != v else ''}")
old = {r["id"]: r for r in base["rows"]}
for r in new["rows"]:
    o = old.get(r["id"], {})
    keys = ("got_valid", "shown_jira", "attached_standard")
    if any(o.get(k) != r[k] for k in keys):
        print(f"FLIP {r['id']:<12} baseline: {[o.get(k) for k in keys]}  this run: {[r[k] for k in keys]}")
EOF
```

Example output for a Gemini run with no code changes:

```
standard_precision           91.7%     84.6%   <- changed
standard_attach_rate         63.2%     68.4%   <- changed
FLIP bench-q1     baseline: [True, ['DBRE-142'], None]  this run: [True, ['DBRE-142'], 'STD-SEC-05']
```

What to look for:

- **Did you change anything?** If not (same code, prompt and labels), every difference is **run-to-run variance**: the LLM's own randomness plus a different fallback-model mix (Step 6). One flipped case moves most metrics by 4–8 points with 25 cases, as in the example above.
- **If you did change something,** look at the `FLIP` lines first. They should be the cases your change was meant to affect. Flips elsewhere are side effects or noise.
- **Trust a change only if it repeats.** Run 2–3 times; a real improvement holds in every run, while noise comes and goes.
- `git diff "$F"` shows the full per-case difference if you need more detail.

**Keep or discard the run:**

```bash
git restore "$F"                                                       # discard: the baseline stays as committed
git add "$F" && git commit -m "Update docker eval baseline"            # keep: this run becomes the new baseline
```

Make a run the new baseline only when it reflects an intended change (new prompt, labels, model or code). Otherwise restore it, so the baseline keeps meaning "the last deliberate state".

### Step 8: Clean up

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
| Connection refused on 5432 | Docker container not running; do Step 2 |
| `ExpiredToken` / Secrets Manager errors (Aurora) | Run `awsrefresh` again |
| Run is very slow (>15 s per case) | Primary Gemini models are failing and falling back; check Step 6 |
