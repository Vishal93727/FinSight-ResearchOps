from finsight.agentic.evaluation import CASES, list_cases, run_suite


def test_nine_cases_are_defined_and_all_pass_on_fixtures():
    assert len(CASES) == 9 and len(list_cases()) == 9
    result = run_suite()
    failed = [c for c in result["cases"] if not c["passed"]]
    assert not failed, failed
    assert result["mode"] == "offline_fixture" and "LIVE" not in result["mode"]


def test_a_crashing_case_counts_as_failed(monkeypatch):
    def boom():
        raise RuntimeError("x")
    monkeypatch.setitem(CASES, "tool_allowlist_enforced", ("d", boom))
    res = run_suite(["tool_allowlist_enforced"])
    assert res["passed"] == 0 and res["cases"][0]["passed"] is False
