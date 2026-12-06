"""Fast unit tests: no LLM, embedding or database calls (the LLM and the search are faked)."""
import os
from datetime import date

os.environ.setdefault("GEMINI_API_KEY", "unused-in-unit-tests")  # the Gemini client is created at import time

from vectordb_rag_troubleshooting import (  # noqa: E402
    MAX_HISTORY_MESSAGES,
    IncidentSession,
    RelevanceCheck,
    detect_engine_family,
    filter_by_engine,
    staleness_warnings,
)

TICKET = {
    "title": "Aurora MySQL High CPU & InnoDB Lock Wait Contention",
    "content": "Investigate InnoDB row lock waits using performance_schema.data_lock_waits.",
    "category": "aurora-mysql",
    "metadata": {"jira_ref": "DBRE-104", "engine": "Aurora MySQL 8.0", "status": "Resolved", "last_updated": "2026-06-12"},
    "score": 0.42,
}
PLAYBOOK = {
    "title": "Performance Tuning & Query Contention Standard",
    "content": "For high CPU, slow queries, lock waits: capture active sessions.",
    "category": "Performance Tuning",
    "metadata": {"standard_id": "STD-PERF-02", "owner": "Core DBRE", "confluence_url": "https://internal.corp"},
    "score": 0.77,
}


class FakeLLM:
    def __init__(self):
        self.calls = []

    def __call__(self, prompt, history, **kwargs):
        self.calls.append({"prompt": prompt, "history": list(history)})
        return f"reply {len(self.calls)}"


def make_session(**overrides):
    llm = FakeLLM()
    args = dict(symptom="ERROR 1205 lock wait timeout", matched_standard=PLAYBOOK, verified_jiras=[TICKET],
                engine="mysql", ask=llm)
    args.update(overrides)
    return IncidentSession(**args), llm


def test_start_sends_symptom_only_and_keeps_history():
    session, llm = make_session()
    assert session.start() == "reply 1"
    assert "ERROR 1205" in llm.calls[0]["prompt"]
    assert "DBRE-104" not in llm.calls[0]["prompt"]  # Section 2 never sees internal records
    assert llm.calls[0]["history"] == []
    assert [m["role"] for m in session.history] == ["user", "assistant"]


def test_follow_up_question_carries_the_conversation():
    session, llm = make_session()
    session.start()
    action, output = session.handle("What if the blocking query is a batch job?")
    assert (action, output) == ("continue", "reply 2")
    assert len(llm.calls[1]["history"]) == 2


def test_compare_sends_the_record_verbatim():
    session, llm = make_session()
    session.start()
    action, output = session.handle("/compare dbre-104")
    assert action == "continue" and output == "reply 2"
    assert "DBRE-104" in llm.calls[1]["prompt"] and TICKET["content"] in llm.calls[1]["prompt"]


def test_compare_unknown_id_makes_no_llm_call():
    session, llm = make_session()
    action, output = session.handle("/compare DBRE-999")
    assert "not one of this incident's references" in output and "DBRE-104" in output
    assert llm.calls == []


def test_sources_reprints_section_1():
    session, _ = make_session()
    _, output = session.handle("/sources")
    assert "SECTION 1" in output and "DBRE-104" in output and "STD-PERF-02" in output


def test_search_replaces_references():
    other = {**TICKET, "metadata": {**TICKET["metadata"], "jira_ref": "DBRE-118"}, "title": "Replica lag"}

    def fake_search(text, **kwargs):
        return [other], [], RelevanceCheck(is_valid_db_issue=True, relevant_standard_id=None, relevant_jira_ids=["DBRE-118"])

    session, _ = make_session(search=fake_search)
    _, output = session.handle("/search Aurora MySQL replica lag")
    assert "DBRE-118" in output
    assert [r["metadata"]["jira_ref"] for r in session.verified_jiras] == ["DBRE-118"]
    assert session.matched_standard is None


def test_off_topic_search_keeps_references():
    def fake_search(text, **kwargs):
        return [], [], RelevanceCheck(is_valid_db_issue=False, relevant_standard_id=None, relevant_jira_ids=[])

    session, _ = make_session(search=fake_search)
    _, output = session.handle("/search pizza recipe")
    assert "off-topic" in output
    assert session.verified_jiras == [TICKET]


def test_summary_lists_references():
    session, llm = make_session()
    session.start()
    session.handle("/summary")
    assert "DBRE-104" in llm.calls[-1]["prompt"] and "STD-PERF-02" in llm.calls[-1]["prompt"]


def test_new_exit_and_unknown_commands():
    session, llm = make_session()
    assert session.handle("/new") == ("new", None)
    assert session.handle("exit") == ("exit", None)
    assert session.handle("") == ("continue", None)
    action, output = session.handle("/frobnicate")
    assert action == "continue" and "Unknown command" in output
    assert llm.calls == []


def test_history_is_trimmed_but_keeps_the_first_exchange():
    session, llm = make_session()
    session.start()
    for i in range(MAX_HISTORY_MESSAGES):
        session.handle(f"question {i}")
    sent = llm.calls[-1]["history"]
    assert len(sent) == MAX_HISTORY_MESSAGES
    assert "ERROR 1205" in sent[0]["content"]  # the original symptom is never dropped


def test_engine_detection_and_filter():
    assert detect_engine_family("MySQL ERROR 1146 (42S02): Table doesn't exist") == "mysql"
    assert detect_engine_family("pg_wal is filling the disk") == "postgres"
    assert detect_engine_family("migrating from MySQL to PostgreSQL") is None  # two engines: no filter
    assert detect_engine_family("SSL certificate verify failed on Aurora endpoint") is None
    pg = {"metadata": {"engine": "PostgreSQL 16/17"}}
    multi = {"metadata": {"engine": "Multi-Engine"}}
    assert filter_by_engine([TICKET, pg, multi], "mysql") == [TICKET, multi]
    assert filter_by_engine([TICKET, pg], None) == [TICKET, pg]


def test_staleness_warnings():
    today = date(2026, 12, 5)
    assert staleness_warnings({"status": "Open", "last_updated": "2026-10-21"}, today) == [
        "ticket still open, so the fix may not be confirmed"
    ]
    assert staleness_warnings({"last_updated": "2023-04-02"}, today) == ["last updated 3 years ago (2023-04-02)"]
    assert staleness_warnings({"last_updated": "2026-01-01"}, today) == []
