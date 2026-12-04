"""Tauric provider response contracts (offline): recorded LH answers, canary wiring."""

from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import check_provider_contracts  # noqa: E402
from scripts.provider_contracts import (  # noqa: E402
    load_provider_contracts,
    redact_url,
    validate_contract_file,
    validate_rows,
)

ENDPOINTS = ("analyst", "calendar", "history", "news-search", "quotes")
FIXTURE_DIR = REPO_ROOT / "config" / "provider-contracts" / "tauric" / "fixtures"
SKILL_IDS = [
    s["id"]
    for s in yaml.safe_load((REPO_ROOT / "skills-index.yaml").read_text(encoding="utf-8"))["skills"]
]


@pytest.fixture(scope="module")
def tauric():
    return load_provider_contracts(REPO_ROOT, "tauric")


def test_all_five_contracts_exist(tauric):
    assert sorted(tauric) == sorted(ENDPOINTS)


def test_fixture_answers_validate(tauric):
    for name in ENDPOINTS:
        contract = tauric[name]
        assert validate_contract_file(contract, SKILL_IDS) == [], name
        result = validate_rows(contract, contract.fixture)
        assert result.ok, (name, [a.code for a in result.fatal_anomalies])


def test_fixtures_are_small_and_carry_no_credentials():
    files = sorted(FIXTURE_DIR.glob("*.json"))
    assert len(files) == 5
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert len(text.encode("utf-8")) < 50_000, path.name
        assert not re.search(r"bearer\s|authorization|api[_-]?key", text, re.IGNORECASE), path.name
        json.loads(text)


def test_news_contract_queries_by_company_name_not_symbol(tauric):
    assert tauric["news-search"].query["q"] == "Labcorp"


def test_quotes_contract_is_a_post_with_a_body(tauric):
    assert tauric["quotes"].method == "POST"
    assert tauric["quotes"].body == {"instruments": ["security:LH"]}


def test_renamed_nested_field_is_a_fatal_anomaly(tauric):
    contract = tauric["history"]
    answer = copy.deepcopy(contract.fixture[0])
    answer["coverage"]["history_from_date"] = answer["coverage"].pop("history_from")
    result = validate_rows(contract, [answer])
    assert "missing_required_field:coverage.history_from" in [
        a.code for a in result.fatal_anomalies
    ]


def test_renamed_field_inside_list_rows_is_fatal(tauric):
    contract = tauric["quotes"]
    answer = copy.deepcopy(contract.fixture[0])
    answer["data"][0]["market_cap_usd"] = answer["data"][0].pop("market_cap")
    result = validate_rows(contract, [answer])
    assert "missing_required_field:data[].market_cap" in [a.code for a in result.fatal_anomalies]


def test_wrong_type_in_nested_field_is_fatal(tauric):
    contract = tauric["quotes"]
    answer = copy.deepcopy(contract.fixture[0])
    answer["data"][0]["price"] = "381.44"
    codes = [a.code for a in validate_rows(contract, [answer]).fatal_anomalies]
    assert "wrong_type:data[].price:str" in codes


def test_object_answer_is_accepted_as_a_single_row(tauric):
    contract = tauric["analyst"]
    assert validate_rows(contract, contract.fixture[0]).ok


def test_empty_object_answer_is_fatal(tauric):
    assert not validate_rows(tauric["analyst"], {}).ok


def test_bearer_token_is_redacted():
    assert "SECRET" not in redact_url("Authorization: Bearer SECRET123 failed")


# --- canary wiring -------------------------------------------------------------------


def _fake_fetch(contracts):
    calls = []

    def fetch(path, query, method="GET", body=None):
        calls.append((method, path, dict(query), body))
        for c in contracts.values():
            if c.endpoint_path == path:
                return 200, copy.deepcopy(c.fixture[0])
        raise AssertionError(path)

    return fetch, calls


def test_run_canary_posts_body_for_quotes_and_passes_on_fixtures(tauric):
    fetch, calls = _fake_fetch(tauric)
    results = check_provider_contracts.run_canary(tauric, fetch)
    assert all(r["ok"] for r in results.values()), results
    posts = [c for c in calls if c[0] == "POST"]
    assert posts == [("POST", "/v1/quotes", {}, {"instruments": ["security:LH"]})]


def test_canary_default_provider_never_probes_tauric(tmp_path, monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "FAKEKEY123")
    seen = []

    def fetch(path, query):
        seen.append(path)
        return 200, []

    monkeypatch.setattr(check_provider_contracts, "_build_requests_fetch", lambda key: fetch)
    check_provider_contracts.main(["canary", "--report", str(tmp_path / "r.json")])
    assert seen and all(p.startswith("/stable/") for p in seen)


def test_tauric_canary_requires_its_key(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("TAURIC_API_KEY", raising=False)
    rc = check_provider_contracts.main(
        ["canary", "--provider", "tauric", "--report", str(tmp_path / "r.json")]
    )
    assert rc == 1
    assert "TAURIC_API_KEY" in capsys.readouterr().err


def test_tauric_canary_writes_report_and_exits_zero_on_fixtures(tmp_path, monkeypatch, tauric):
    monkeypatch.setenv("TAURIC_API_KEY", "FAKEKEY123")
    fetch, _ = _fake_fetch(tauric)
    monkeypatch.setattr(check_provider_contracts, "_build_tauric_fetch", lambda key: fetch)
    report = tmp_path / "r.json"
    assert (
        check_provider_contracts.main(["canary", "--provider", "tauric", "--report", str(report)])
        == 0
    )
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["provider"] == "tauric"
    assert data["budget"] == {"max": 5, "used": 5}
    assert "FAKEKEY123" not in report.read_text(encoding="utf-8")


def test_tauric_summary_is_labelled(tmp_path):
    report = {"provider": "tauric", "ok": True, "budget": {"max": 5, "used": 5}, "contracts": {}}
    assert "Tauric contract canary" in check_provider_contracts.render_summary(report)


# --- workflow ------------------------------------------------------------------------

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "tauric-contract-canary.yml"


def test_tauric_workflow_skips_cleanly_without_the_secret():
    text = WORKFLOW.read_text(encoding="utf-8")
    config = yaml.load(text, Loader=yaml.BaseLoader)
    job = config["jobs"]["canary"]
    assert job["continue-on-error"] == "true"
    gate = next(s for s in job["steps"] if s.get("id") == "gate")
    assert "TAURIC_API_KEY" in gate["env"]
    assert "exit 1" not in gate["run"]  # absent secret must not fail the run
    run_step = next(s for s in job["steps"] if "canary --provider tauric" in s.get("run", ""))
    assert "steps.gate.outputs.run_canary == 'true'" in run_step["if"]
    for step in job["steps"]:
        if "uses" in step:
            assert re.search(r"@[0-9a-f]{40}", step["uses"]), step["uses"]
