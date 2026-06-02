"""Lot L-Py: tests for _payment_status handling.

Covers:
- ``_payment_status: 'not_charged'`` in a 200 response → PaymentNotChargedError
- ``_payment_status: 'refunded'``    in a 200 response → PaymentRefundedError
- Normal 200 without _payment_status → CallResult returned
- Budget is reversed on refunded, not reversed on not_charged
- Service is blacklisted on refunded, not blacklisted on not_charged
- Both sync and async code paths
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx

from x402_bazaar.exceptions import PaymentNotChargedError, PaymentRefundedError
from x402_bazaar.types import PaymentResult

_KEY = "0x" + "ab" * 32

_PAY_RESULT = PaymentResult(
    tx_hash="0x" + "ff" * 32,
    chain="base",
    amount=0.01,
)

_402_BODY = {
    "error": "Payment Required",
    "payment_details": {
        "amount": 0.01,
        "currency": "USDC",
        "recipient": "0x" + "dd" * 20,
        "networks": [{"network": "base", "chainId": 8453, "label": "Base"}],
    },
}


def _make_client() -> object:
    from x402_bazaar.client import X402Client

    with patch("x402_bazaar.client.load_or_create_wallet") as mock_wallet:
        mock_wallet.return_value = MagicMock(
            private_key=_KEY, address="0x" + "ab" * 20, is_new=False
        )
        client = X402Client(private_key=_KEY, chain="base")

    client._payment.pay_sync = MagicMock(return_value=_PAY_RESULT)
    client._payment.pay = AsyncMock(return_value=_PAY_RESULT)
    return client


# ---------------------------------------------------------------------------
# not_charged
# ---------------------------------------------------------------------------


@respx.mock
def test_not_charged_sync_raises() -> None:
    """Sync path: _payment_status='not_charged' → PaymentNotChargedError."""
    client = _make_client()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_402_BODY),
            httpx.Response(200, json={"data": "x", "_payment_status": "not_charged"}),
        ]
    )

    with pytest.raises(PaymentNotChargedError) as exc_info:
        client.call("test-svc")

    err = exc_info.value
    assert err.tx_hash == _PAY_RESULT.tx_hash
    assert err.amount == 0.01
    assert err.code == "PAYMENT_NOT_CHARGED"


@respx.mock
@pytest.mark.asyncio
async def test_not_charged_async_raises() -> None:
    """Async path: _payment_status='not_charged' → PaymentNotChargedError."""
    client = _make_client()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_402_BODY),
            httpx.Response(200, json={"data": "x", "_payment_status": "not_charged"}),
        ]
    )

    with pytest.raises(PaymentNotChargedError):
        await client.call_async("test-svc")


@respx.mock
def test_not_charged_does_not_blacklist(monkeypatch: pytest.MonkeyPatch) -> None:
    """not_charged must NOT blacklist the service (money may have been sent)."""
    client = _make_client()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_402_BODY),
            httpx.Response(200, json={"_payment_status": "not_charged"}),
        ]
    )

    with pytest.raises(PaymentNotChargedError):
        client.call("test-svc")

    assert "test-svc" not in client._blacklist


@respx.mock
def test_not_charged_budget_not_reversed() -> None:
    """not_charged: budget stays recorded (money left the wallet on-chain)."""
    client = _make_client()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_402_BODY),
            httpx.Response(200, json={"_payment_status": "not_charged"}),
        ]
    )

    with pytest.raises(PaymentNotChargedError):
        client.call("test-svc")

    # Budget.record() was called before the retry; .reverse() must NOT have been called
    status = client.get_budget_status()
    assert status.spent == pytest.approx(0.01)


# ---------------------------------------------------------------------------
# refunded
# ---------------------------------------------------------------------------


@respx.mock
def test_refunded_sync_raises() -> None:
    """Sync path: _payment_status='refunded' → PaymentRefundedError."""
    client = _make_client()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_402_BODY),
            httpx.Response(200, json={"data": "bad", "_payment_status": "refunded"}),
        ]
    )

    with pytest.raises(PaymentRefundedError) as exc_info:
        client.call("test-svc")

    err = exc_info.value
    assert err.tx_hash == _PAY_RESULT.tx_hash
    assert err.code == "PAYMENT_REFUNDED"


@respx.mock
@pytest.mark.asyncio
async def test_refunded_async_raises() -> None:
    """Async path: _payment_status='refunded' → PaymentRefundedError."""
    client = _make_client()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_402_BODY),
            httpx.Response(200, json={"data": "bad", "_payment_status": "refunded"}),
        ]
    )

    with pytest.raises(PaymentRefundedError):
        await client.call_async("test-svc")


@respx.mock
def test_refunded_blacklists_service() -> None:
    """Refunded responses must blacklist the service."""
    client = _make_client()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_402_BODY),
            httpx.Response(200, json={"_payment_status": "refunded"}),
        ]
    )

    with pytest.raises(PaymentRefundedError):
        client.call("test-svc")

    assert "test-svc" in client._blacklist
    assert client._blacklist["test-svc"] <= time.time()


@respx.mock
def test_refunded_budget_reversed() -> None:
    """Refunded: budget must be reversed (money came back on-chain)."""
    client = _make_client()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_402_BODY),
            httpx.Response(200, json={"_payment_status": "refunded"}),
        ]
    )

    with pytest.raises(PaymentRefundedError):
        client.call("test-svc")

    status = client.get_budget_status()
    # record(0.01) then reverse(0.01) → net 0
    assert status.spent == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Normal success (no _payment_status field)
# ---------------------------------------------------------------------------


@respx.mock
def test_normal_success_returns_call_result() -> None:
    """Absence of _payment_status → normal CallResult, no exception."""
    client = _make_client()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_402_BODY),
            httpx.Response(200, json={"data": "hello"}),
        ]
    )

    result = client.call("test-svc")
    assert result.status == "success"
    assert result.tx_hash == _PAY_RESULT.tx_hash
    assert result.payment_amount == 0.01


@respx.mock
@pytest.mark.asyncio
async def test_normal_success_async() -> None:
    """Async path normal success."""
    client = _make_client()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_402_BODY),
            httpx.Response(200, json={"data": "hello"}),
        ]
    )

    result = await client.call_async("test-svc")
    assert result.status == "success"


# ---------------------------------------------------------------------------
# Exception hierarchy
# ---------------------------------------------------------------------------


def test_not_charged_is_payment_error() -> None:
    from x402_bazaar.exceptions import PaymentError

    err = PaymentNotChargedError(tx_hash="0xabc", amount=0.01)
    assert isinstance(err, PaymentError)
    assert err.tx_hash == "0xabc"
    assert err.amount == 0.01


def test_refunded_is_payment_error() -> None:
    from x402_bazaar.exceptions import PaymentError

    err = PaymentRefundedError(tx_hash="0xdef", amount=0.02)
    assert isinstance(err, PaymentError)
    assert err.tx_hash == "0xdef"
    assert err.amount == 0.02


def test_public_exports() -> None:
    """Both new error types must be importable from the package root."""
    from x402_bazaar import PaymentNotChargedError as Err1
    from x402_bazaar import PaymentRefundedError as Err2

    assert Err1 is PaymentNotChargedError
    assert Err2 is PaymentRefundedError
