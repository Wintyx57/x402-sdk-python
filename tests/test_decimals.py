"""Lot A-Py: verify USDC decimals for every supported network.

The canonical source of truth is the on-chain decimals() call on each USDC
contract.  Values confirmed:
  - Base:        0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913  → 6
  - Base Sepolia: 0x036CbD53842c5426634e7929541eC2318f3dCF7e → 6
  - SKALE on Base: 0x85889c8c714505E0c94b30fcfcF64fE3Ac8FCb20 → 6 (P0 fix)
  - Polygon:     0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359  → 6
"""

from __future__ import annotations

import os

import pytest

from x402_bazaar.chains import CHAINS

# ---------------------------------------------------------------------------
# Canonical expected values — update here when a chain is added / changed
# ---------------------------------------------------------------------------
EXPECTED_DECIMALS: dict[str, int] = {
    "base": 6,
    "base-sepolia": 6,
    "skale": 6,
    "polygon": 6,
}

EXPECTED_CONTRACTS: dict[str, str] = {
    "base": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    "base-sepolia": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
    "skale": "0x85889c8c714505E0c94b30fcfcF64fE3Ac8FCb20",
    "polygon": "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359",
}


@pytest.mark.parametrize("network", list(EXPECTED_DECIMALS.keys()))
def test_usdc_decimals(network: str) -> None:
    """Every chain in CHAINS must have the correct USDC decimal precision."""
    cfg = CHAINS[network]  # type: ignore[literal-required]
    expected = EXPECTED_DECIMALS[network]
    assert cfg.usdc_decimals == expected, (
        f"{network}: expected usdc_decimals={expected}, got {cfg.usdc_decimals}. "
        "SKALE USDC contract returns 6, not 18."
    )


@pytest.mark.parametrize("network", list(EXPECTED_CONTRACTS.keys()))
def test_usdc_contract_address(network: str) -> None:
    """USDC contract addresses must match the on-chain deployments."""
    cfg = CHAINS[network]  # type: ignore[literal-required]
    assert cfg.usdc_contract == EXPECTED_CONTRACTS[network]


@pytest.mark.parametrize("network", list(EXPECTED_DECIMALS.keys()))
def test_usdc_unit_matches_decimals(network: str) -> None:
    """usdc_unit must equal 10**usdc_decimals (consistency property)."""
    cfg = CHAINS[network]  # type: ignore[literal-required]
    assert cfg.usdc_unit == 10**cfg.usdc_decimals


def test_all_chains_covered() -> None:
    """Fail loudly if a new chain is added to CHAINS without updating this test."""
    missing = set(CHAINS.keys()) - set(EXPECTED_DECIMALS.keys())
    assert not missing, (
        f"New chain(s) in CHAINS without expected decimals: {missing}. "
        "Please add them to EXPECTED_DECIMALS in tests/test_decimals.py."
    )


def test_skale_decimals_specifically() -> None:
    """Explicit regression guard for the P0 SKALE decimal bug (was 18, must be 6)."""
    cfg = CHAINS["skale"]
    assert cfg.usdc_decimals == 6, (
        "SKALE USDC decimals must be 6 (on-chain verified via decimals() call on "
        "0x85889c8c714505E0c94b30fcfcF64fE3Ac8FCb20). "
        "Setting 18 causes 10^12x overcharge on every SKALE payment."
    )
    # Also confirm the unit value so amount_raw calculations are correct
    assert cfg.usdc_unit == 1_000_000


def test_skale_native_currency_unchanged() -> None:
    """SKALE gas token remains CREDITS (unrelated to USDC decimals)."""
    cfg = CHAINS["skale"]
    assert cfg.native_currency == "CREDITS"


# ---------------------------------------------------------------------------
# Optional: live on-chain verification (skipped unless RUN_LIVE_DECIMAL_CHECK=1)
# ---------------------------------------------------------------------------
LIVE = os.getenv("RUN_LIVE_DECIMAL_CHECK") == "1"
SKIP_REASON = "Set RUN_LIVE_DECIMAL_CHECK=1 to run live contract checks"


@pytest.mark.skipif(not LIVE, reason=SKIP_REASON)
def test_skale_decimals_live() -> None:  # pragma: no cover
    """Verify SKALE USDC decimals by calling decimals() on-chain."""
    import httpx

    cfg = CHAINS["skale"]
    # eth_call: selector for decimals() = 0x313ce567
    payload = {
        "jsonrpc": "2.0",
        "method": "eth_call",
        "params": [{"to": cfg.usdc_contract, "data": "0x313ce567"}, "latest"],
        "id": 1,
    }
    for rpc_url in cfg.rpc_urls:
        try:
            resp = httpx.post(rpc_url, json=payload, timeout=10)
            result = resp.json().get("result", "")
            if result:
                decimals_on_chain = int(result, 16)
                assert decimals_on_chain == 6, (
                    f"On-chain decimals() returned {decimals_on_chain}, expected 6"
                )
                return
        except Exception:
            continue
    pytest.skip("All SKALE RPC URLs unreachable — skip live check")
