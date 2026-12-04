"""Polymarket and Kalshi provider contracts (offline): recorded answers, no canary wiring."""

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
    validate_contract_file,
    validate_rows,
)

SKILL_IDS = [
    s["id"]
    for s in yaml.safe_load((REPO_ROOT / "skills-index.yaml").read_text(encoding="utf-8"))["skills"]
]
PROVIDERS = {"polymarket": "public-search", "kalshi": "events"}


@pytest.mark.parametrize("provider,endpoint", sorted(PROVIDERS.items()))
def test_contract_exists_validates_and_is_owned_by_exposure_coach(provider, endpoint):
    contracts = load_provider_contracts(REPO_ROOT, provider)
    assert sorted(contracts) == [endpoint]
    contract = contracts[endpoint]
    assert contract.owners == ["exposure-coach"]
    assert validate_contract_file(contract, SKILL_IDS) == []
    assert validate_rows(contract, contract.fixture).ok


@pytest.mark.parametrize("provider,endpoint", sorted(PROVIDERS.items()))
def test_fixture_is_small_and_carries_no_credentials(provider, endpoint):
    folder = REPO_ROOT / "config" / "provider-contracts" / provider / "fixtures"
    files = list(folder.glob("*.json"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert len(text.encode("utf-8")) < 50_000
    assert not re.search(r"bearer\s|authorization|api[_-]?key", text, re.IGNORECASE)
    json.loads(text)


def test_kalshi_renamed_price_field_is_fatal():
    contract = load_provider_contracts(REPO_ROOT, "kalshi")["events"]
    answer = copy.deepcopy(contract.fixture[0])
    market = answer["events"][0]["markets"][0]
    market["yes_bid"] = market.pop("yes_bid_dollars")  # the dollars -> cents drift
    codes = [a.code for a in validate_rows(contract, [answer]).fatal_anomalies]
    assert "missing_required_field:events[].markets[].yes_bid_dollars" in codes


def test_polymarket_outcome_prices_turning_into_a_list_is_fatal():
    contract = load_provider_contracts(REPO_ROOT, "polymarket")["public-search"]
    answer = copy.deepcopy(contract.fixture[0])
    market = answer["events"][0]["markets"][0]
    market["outcomePrices"] = json.loads(market["outcomePrices"])
    codes = [a.code for a in validate_rows(contract, [answer]).fatal_anomalies]
    assert "wrong_type:events[].markets[].outcomePrices:list" in codes


def test_check_command_loads_both_providers():
    assert check_provider_contracts.main(["check"]) == 0
    loaded = check_provider_contracts._load_every_provider()
    assert "public-search" in loaded and "events" in loaded


def test_no_canary_probes_polymarket_or_kalshi():
    assert set(check_provider_contracts.PROVIDERS) == {"fmp", "tauric"}
    for workflow in (REPO_ROOT / ".github" / "workflows").glob("*canary*.yml"):
        text = workflow.read_text(encoding="utf-8").lower()
        assert "polymarket" not in text and "kalshi" not in text, workflow.name
    from scripts.provider_contracts import load_contracts

    assert not {"events", "public-search"} & set(load_contracts(REPO_ROOT))
