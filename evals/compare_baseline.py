"""
Terminal comparison of an eval run against its committed baseline.

The baseline is the version of the results file committed in git (HEAD, or --against <rev>).
Prints each metric as two bars (baseline vs this run) with the change and threshold status,
then every case whose gate decision flipped, marked fixed / regressed / changed.

Runs automatically at the end of `RUN_EVALS=1 pytest -s`, or on its own:
    python evals/compare_baseline.py                                   # evals/results/latest-docker.json
    python evals/compare_baseline.py evals/results/latest-docker-claude.json
    python evals/compare_baseline.py evals/results/latest-docker.json --against HEAD~2
    python evals/compare_baseline.py evals/results/latest-docker-claude-norerank.json --baseline evals/results/latest-docker-claude.json
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

LOWER_IS_BETTER = {"forbidden_jira_rate", "forbidden_top1_rate"}
LABEL_FIELDS = ("expect_valid", "expected_jira", "forbidden_jira", "acceptable_standards", "required_standards")
DECISION_FIELDS = ("got_valid", "shown_jira", "attached_standard")
BAR_WIDTH = 20
EIGHTHS = " ▏▎▍▌▋▊▉"

_COLOR = sys.stdout.isatty() and not os.getenv("NO_COLOR")


def _paint(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


def green(text: str) -> str:
    return _paint(text, "32")


def red(text: str) -> str:
    return _paint(text, "31")


def dim(text: str) -> str:
    return _paint(text, "2")


def bar(value: float) -> str:
    """Fixed-width bar for a 0..1 value, with 1/8-character resolution."""
    eighths = round(max(0.0, min(1.0, value)) * BAR_WIDTH * 8)
    full, part = divmod(eighths, 8)
    return ("█" * full + (EIGHTHS[part] if part else "")).ljust(BAR_WIDTH)


def load_baseline(results_path: Path, rev: str) -> tuple[dict | None, str]:
    """Returns (baseline run, description) from git, or (None, reason) if there is none."""
    try:
        repo_root = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
        ).stdout.strip()
        rel_path = results_path.resolve().relative_to(repo_root).as_posix()
        shown = subprocess.run(["git", "show", f"{rev}:{rel_path}"], capture_output=True, text=True)
        if shown.returncode != 0:
            return None, f"no committed baseline for {rel_path} at {rev}"
        commit = subprocess.run(
            ["git", "log", "-1", "--format=%h %cs", rev, "--", rel_path], capture_output=True, text=True
        ).stdout.strip()
        return json.loads(shown.stdout), f"{rev} ({commit})"
    except (OSError, subprocess.CalledProcessError, ValueError) as e:
        return None, f"baseline unavailable ({type(e).__name__})"


def is_miss(row: dict) -> bool:
    """Same per-case miss rule as the MISS lines in test_triage_gate.py."""
    required = row.get("required_standards", [])
    retrieved = row.get("retrieved_standards") or [row["retrieved_standard"]]
    return bool(
        row["expect_valid"] != row["got_valid"]
        or not set(row["expected_jira"]) <= set(row["shown_jira"])
        or set(row["forbidden_jira"]) & set(row["shown_jira"])
        or (row["attached_standard"] and row["attached_standard"] not in row["acceptable_standards"])
        or (row["got_valid"] and set(retrieved) & set(required) and row["attached_standard"] not in required)
    )


def describe_flip(old: dict, new: dict) -> str:
    parts = []
    if old["got_valid"] != new["got_valid"]:
        parts.append(f"in-scope {old['got_valid']} → {new['got_valid']}")
    if old["shown_jira"] != new["shown_jira"]:
        parts.append(f"tickets {old['shown_jira']} → {new['shown_jira']}")
    if old["attached_standard"] != new["attached_standard"]:
        parts.append(f"playbook {old['attached_standard']} → {new['attached_standard']}")
    return "; ".join(parts)


def print_comparison(results_path: Path, rev: str = "HEAD", baseline_path: Path | None = None) -> None:
    """baseline_path: a different results file whose committed version is the baseline (default: results_path)."""
    run = json.loads(results_path.read_text())
    baseline, source = load_baseline(baseline_path or results_path, rev)
    title = f"[{run.get('db_target', '?')} | {run.get('llm_provider', 'gemini')}]"

    print(f"\n=== Baseline comparison {title} — this run vs {source} ===")
    if baseline is not None and baseline.get("llm_model") != run.get("llm_model"):
        print(f"  Note: baseline model {baseline.get('llm_model', 'unrecorded')} vs this run {run.get('llm_model', 'unrecorded')}; differences may be the model, not your change.")
    if baseline is not None and baseline.get("seed_fingerprint") != run.get("seed_fingerprint"):
        print(f"  Note: baseline seed data {baseline.get('seed_fingerprint', 'unrecorded')} vs this run {run.get('seed_fingerprint', 'unrecorded')}; retrieval ran over different records.")
    if baseline is not None and baseline.get("reranker", "off") != run.get("reranker", "off"):
        print(f"  Reranker: baseline {baseline.get('reranker', 'off')} vs this run {run.get('reranker', 'off')}")
    if baseline is None:
        print("  Nothing to compare yet. Commit this results file to make it the baseline.")
        return

    thresholds = run.get("thresholds", {})
    print(dim(f"  {'metric':<22} {'baseline':>8} {'':<{BAR_WIDTH}}  {'this run':>8} {'':<{BAR_WIDTH}}  {'change':>8}  threshold"))
    for name, value in run["metrics"].items():
        base_value = baseline.get("metrics", {}).get(name)
        lower_better = name in LOWER_IS_BETTER

        # Pad before coloring: ANSI codes would otherwise break column alignment
        if base_value is None:
            change = dim(f"{'new':>8}")
        elif abs(value - base_value) < 1e-9:
            change = dim(f"{'=':>8}")
        else:
            delta = (value - base_value) * 100
            better = (delta < 0) if lower_better else (delta > 0)
            arrow = "▲" if delta > 0 else "▼"
            change = (green if better else red)(f"{arrow}{abs(delta):5.1f}".rjust(8))

        limit = thresholds.get(name)
        if limit is None:
            status = dim("info")
        else:
            passed = value <= limit if lower_better else value >= limit
            sign = "≤" if lower_better else "≥"
            status = f"{sign}{limit:.0%} " + (green("PASS") if passed else red("FAIL"))

        base_text = "   —" if base_value is None else f"{base_value:8.1%}"
        base_bar = "" if base_value is None else bar(base_value)
        print(f"  {name:<22} {base_text:>8} {dim(base_bar.ljust(BAR_WIDTH))}  {value:8.1%} {bar(value)}  {change}  {status}")

    new_rows = {r["id"]: r for r in run["rows"]}
    flips = []
    for old in baseline.get("rows", []):
        new = new_rows.get(old["id"])
        if new is None or all(old.get(k) == new.get(k) for k in DECISION_FIELDS):
            continue
        # Judge both runs against today's labels, so a label change isn't counted as a gate change
        old_judged = {**old, **{k: new[k] for k in LABEL_FIELDS if k in new}}
        was_miss, now_miss = is_miss(old_judged), is_miss(new)
        if was_miss and not now_miss:
            verdict = green("fixed    ")
        elif now_miss and not was_miss:
            verdict = red("regressed")
        else:
            verdict = dim("changed  ")
        flips.append(f"  {verdict} {old['id']:<12} {describe_flip(old, new)}")

    print(f"\n  Case flips vs baseline: {len(flips)}")
    for line in flips:
        print(line)
    if flips and baseline.get("llm_provider", "gemini") == run.get("llm_provider", "gemini"):
        print(dim("  If nothing changed in code, prompt or labels, flips are run-to-run variance (see guide, Step 7)."))


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare an eval results file with its committed baseline.")
    parser.add_argument("results", nargs="?", default="evals/results/latest-docker.json", help="Results JSON from an eval run")
    parser.add_argument("--against", default="HEAD", help="Git revision holding the baseline (default: HEAD)")
    parser.add_argument("--baseline", type=Path, help="Compare against this results file's committed version instead")
    args = parser.parse_args()
    print_comparison(Path(args.results), rev=args.against, baseline_path=args.baseline)


if __name__ == "__main__":
    main()
