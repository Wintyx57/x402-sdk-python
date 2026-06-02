"""Lot L-Py: tests for split_native payment mode.

Covers:
- PaymentHandler._pay_split() two-transfer logic
- PaymentHandler.pay() mode dispatch
- X402Client._build_retry_headers() sends provider/platform hashes
- X402Client._handle_402_sync / _handle_402_async with split_native
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx

from x402_bazaar.payment import PaymentHandler
from x402_bazaar.types import NetworkInfo, PaymentDetails, PaymentResult, SplitInfo

# Deterministic private key for tests
_KEY = "0x" + "ab" * 32


# ---------------------------------------------------------------------------
# PaymentDetails helpers
# ---------------------------------------------------------------------------


def _split_details(
    *,
    provider_wallet: str = "0x" + "cc" * 20,
    platform_wallet: str = "0x" + "dd" * 20,
    amount: float = 0.10,
    provider_amount: float = 0.095,
    platform_amount: float = 0.005,
) -> PaymentDetails:
    return PaymentDetails(
        amount=amount,
        payment_mode="split_native",
        provider_wallet=provider_wallet,
        recipient=platform_wallet,
        split=SplitInfo(
            provider_amount=provider_amount,
            platform_amount=platform_amount,
            provider_percent=95,
            platform_percent=5,
            provider_wallet=provider_wallet,
            platform_wallet=platform_wallet,
        ),
        networks=[
            NetworkInfo(network="base", chainId=8453, label="Base Mainnet"),
        ],
    )


# ---------------------------------------------------------------------------
# PaymentHandler — unit tests (RPC mocked)
# ---------------------------------------------------------------------------


class TestIsSplitNative:
    def test_split_native_true(self) -> None:
        h = PaymentHandler(_KEY, "base")
        d = PaymentDetails(amount=0.1, payment_mode="split_native")
        assert h._is_split_native(d) is True

    def test_legacy_false(self) -> None:
        h = PaymentHandler(_KEY, "base")
        d = PaymentDetails(amount=0.1, payment_mode=None)
        assert h._is_split_native(d) is False

    def test_facilitator_mode_false(self) -> None:
        h = PaymentHandler(_KEY, "polygon")
        d = PaymentDetails(amount=0.1, payment_mode="facilitator")
        assert h._is_split_native(d) is False


class TestPaySplitAmounts:
    """Verify the split amounts derived from SplitInfo vs. fallback proportions."""

    def _make_result(self, tx: str, amount: float) -> PaymentResult:
        return PaymentResult(
            tx_hash=tx,
            explorer="https://example.com/tx/" + tx,
            from_address="0x" + "ab" * 20,
            amount=amount,
            chain="base",
        )

    @pytest.mark.asyncio
    async def test_explicit_split_amounts_used(self) -> None:
        """When SplitInfo carries explicit amounts the handler sends those values."""
        handler = PaymentHandler(_KEY, "base")
        details = _split_details(amount=0.10, provider_amount=0.095, platform_amount=0.005)

        sent: list[tuple[str, float]] = []

        async def fake_send(to: str, amount: float, **_kw: object) -> PaymentResult:
            sent.append((to, amount))
            return self._make_result("0x" + "ff" * 32, amount)

        async def fake_balance(**_kw: object) -> float:
            return 1.0

        with (
            patch.object(handler, "send_usdc", side_effect=fake_send),
            patch.object(handler, "get_balance", side_effect=fake_balance),
        ):
            result = await handler.pay(details)

        assert len(sent) == 2
        assert sent[0] == (details.provider_wallet, 0.095)
        assert sent[1] == (details.recipient, 0.005)
        assert result.tx_hash == "0x" + "ff" * 32
        assert result.platform_tx_hash == "0x" + "ff" * 32

    @pytest.mark.asyncio
    async def test_fallback_95_5_split_when_no_explicit_amounts(self) -> None:
        """Without SplitInfo amounts the handler falls back to 95/5 proportional split."""
        handler = PaymentHandler(_KEY, "base")
        details = PaymentDetails(
            amount=0.10,
            payment_mode="split_native",
            provider_wallet="0x" + "cc" * 20,
            recipient="0x" + "dd" * 20,
            split=SplitInfo(provider_percent=95, platform_percent=5),
            networks=[],
        )

        sent: list[tuple[str, float]] = []

        async def fake_send(to: str, amount: float, **_kw: object) -> PaymentResult:
            sent.append((to, amount))
            return self._make_result("0x" + "ee" * 32, amount)

        async def fake_balance(**_kw: object) -> float:
            return 1.0

        with (
            patch.object(handler, "send_usdc", side_effect=fake_send),
            patch.object(handler, "get_balance", side_effect=fake_balance),
        ):
            result = await handler.pay(details)

        assert len(sent) == 2
        provider_sent = sent[0][1]
        platform_sent = sent[1][1]
        assert abs(provider_sent - 0.095) < 1e-9
        assert abs(platform_sent - (0.10 - provider_sent)) < 1e-9
        assert result.platform_tx_hash is not None

    @pytest.mark.asyncio
    async def test_platform_tx_hash_none_on_platform_failure(self) -> None:
        """Platform TX failure is best-effort — result still returned, platform_tx_hash=None."""
        handler = PaymentHandler(_KEY, "base")
        details = _split_details(amount=0.10, provider_amount=0.095, platform_amount=0.005)

        call_count = 0

        async def fake_send(to: str, amount: float, **_kw: object) -> PaymentResult:
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise Exception("RPC timeout")
            return self._make_result("0xprovider" + "a" * 56, amount)

        async def fake_balance(**_kw: object) -> float:
            return 1.0

        with (
            patch.object(handler, "send_usdc", side_effect=fake_send),
            patch.object(handler, "get_balance", side_effect=fake_balance),
        ):
            result = await handler.pay(details)

        assert result.tx_hash.startswith("0xprovider")
        assert result.platform_tx_hash is None


# ---------------------------------------------------------------------------
# X402Client — retry headers
# ---------------------------------------------------------------------------


class TestBuildRetryHeaders:
    """_build_retry_headers must send the right header set per mode."""

    def _client(self) -> object:
        from x402_bazaar.client import X402Client

        with patch("x402_bazaar.client.load_or_create_wallet") as mock_wallet:
            mock_wallet.return_value = MagicMock(
                private_key=_KEY, address="0x" + "ab" * 20, is_new=False
            )
            return X402Client(private_key=_KEY, chain="base")

    def test_legacy_mode_single_hash(self) -> None:
        from x402_bazaar.client import X402Client

        result = PaymentResult(tx_hash="0xprovider", chain="base", amount=0.01)
        details = PaymentDetails(amount=0.01, payment_mode=None)
        headers = X402Client._build_retry_headers(result, "base", "0xaddr", details)
        assert headers["X-Payment-TxHash"] == "0xprovider"
        assert "X-Payment-TxHash-Provider" not in headers
        assert headers["X-Payment-Chain"] == "base"
        assert headers["X-Agent-Wallet"] == "0xaddr"

    def test_split_native_provider_and_platform_hashes(self) -> None:
        from x402_bazaar.client import X402Client

        result = PaymentResult(
            tx_hash="0xprovider",
            platform_tx_hash="0xplatform",
            chain="base",
            amount=0.01,
        )
        details = PaymentDetails(amount=0.01, payment_mode="split_native")
        headers = X402Client._build_retry_headers(result, "base", "0xaddr", details)
        assert headers["X-Payment-TxHash-Provider"] == "0xprovider"
        assert headers["X-Payment-TxHash-Platform"] == "0xplatform"
        assert "X-Payment-TxHash" not in headers
        assert headers["X-Payment-Chain"] == "base"

    def test_split_native_no_platform_hash(self) -> None:
        from x402_bazaar.client import X402Client

        result = PaymentResult(
            tx_hash="0xprovider",
            platform_tx_hash=None,
            chain="base",
            amount=0.01,
        )
        details = PaymentDetails(amount=0.01, payment_mode="split_native")
        headers = X402Client._build_retry_headers(result, "base", "0xaddr", details)
        assert "X-Payment-TxHash-Platform" not in headers
        assert headers["X-Payment-TxHash-Provider"] == "0xprovider"


# ---------------------------------------------------------------------------
# X402Client — end-to-end sync / async with split_native 402 response
# ---------------------------------------------------------------------------


def _make_split_402_body(
    *,
    provider_wallet: str = "0x" + "cc" * 20,
    platform_wallet: str = "0x" + "dd" * 20,
) -> dict:
    return {
        "error": "Payment Required",
        "message": "Pay 0.10 USDC",
        "payment_details": {
            "amount": 0.10,
            "currency": "USDC",
            "payment_mode": "split_native",
            "provider_wallet": provider_wallet,
            "recipient": platform_wallet,
            "networks": [{"network": "base", "chainId": 8453, "label": "Base"}],
            "split": {
                "provider_amount": 0.095,
                "platform_amount": 0.005,
                "provider_percent": 95,
                "platform_percent": 5,
                "provider_wallet": provider_wallet,
                "platform_wallet": platform_wallet,
            },
        },
    }


def _make_client_and_payment(
    mock_pay_result: PaymentResult | None = None,
) -> tuple:
    """Return (client, mock_payment_handler) with patched wallet loading."""
    from x402_bazaar.client import X402Client

    if mock_pay_result is None:
        mock_pay_result = PaymentResult(
            tx_hash="0xprovider" + "a" * 56,
            platform_tx_hash="0xplatform" + "b" * 55,
            chain="base",
            amount=0.10,
        )

    with patch("x402_bazaar.client.load_or_create_wallet") as mock_wallet:
        mock_wallet.return_value = MagicMock(
            private_key=_KEY, address="0x" + "ab" * 20, is_new=False
        )
        client = X402Client(private_key=_KEY, chain="base")

    # Patch pay_sync and pay on the payment handler
    client._payment.pay_sync = MagicMock(return_value=mock_pay_result)
    client._payment.pay = AsyncMock(return_value=mock_pay_result)

    return client, mock_pay_result


@respx.mock
def test_handle_402_sync_split_native_sends_correct_headers() -> None:
    """_handle_402_sync: split_native 402 triggers provider+platform headers in retry."""
    client, pay_result = _make_client_and_payment()
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/test-svc").mock(
        side_effect=[
            httpx.Response(402, json=_make_split_402_body()),
            httpx.Response(200, json={"data": "ok"}),
        ]
    )

    result = client.call("test-svc")
    assert result.status == "success"
    assert result.tx_hash == pay_result.tx_hash


@respx.mock
def test_handle_402_sync_split_native_retry_headers_content() -> None:
    """Verify the actual HTTP headers sent during the retry contain split keys."""
    client, pay_result = _make_client_and_payment()
    base_url = client._base_url
    captured_headers: dict[str, str] = {}

    def capture(request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-Payment-TxHash-Provider"):
            captured_headers.update(dict(request.headers))
            return httpx.Response(200, json={"data": "ok"})
        return httpx.Response(402, json=_make_split_402_body())

    respx.post(f"{base_url}/api/call/test-svc").mock(side_effect=capture)

    client.call("test-svc")

    assert captured_headers.get("x-payment-txhash-provider") == pay_result.tx_hash
    assert captured_headers.get("x-payment-txhash-platform") == pay_result.platform_tx_hash
    assert captured_headers.get("x-payment-chain") == "base"
    assert captured_headers.get("x-agent-wallet") == client.wallet_address
    assert "x-payment-txhash" not in captured_headers


@respx.mock
@pytest.mark.asyncio
async def test_handle_402_async_split_native() -> None:
    """_handle_402_async: same split header behaviour as the sync path."""
    client, pay_result = _make_client_and_payment()
    base_url = client._base_url
    captured_headers: dict[str, str] = {}

    def capture(request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-Payment-TxHash-Provider"):
            captured_headers.update(dict(request.headers))
            return httpx.Response(200, json={"data": "ok"})
        return httpx.Response(402, json=_make_split_402_body())

    respx.post(f"{base_url}/api/call/test-svc").mock(side_effect=capture)

    result = await client.call_async("test-svc")
    assert result.status == "success"
    assert captured_headers.get("x-payment-txhash-provider") == pay_result.tx_hash
    assert captured_headers.get("x-payment-chain") == "base"


@respx.mock
def test_legacy_mode_still_uses_single_txhash() -> None:
    """Backward compat: a plain 402 (no payment_mode) uses X-Payment-TxHash."""
    client, _pay_result = _make_client_and_payment()
    base_url = client._base_url
    captured_headers: dict[str, str] = {}

    legacy_402 = {
        "error": "Payment Required",
        "payment_details": {
            "amount": 0.01,
            "currency": "USDC",
            "recipient": "0x" + "dd" * 20,
            "networks": [{"network": "base", "chainId": 8453, "label": "Base"}],
        },
    }

    def capture(request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-Payment-TxHash"):
            captured_headers.update(dict(request.headers))
            return httpx.Response(200, json={"data": "ok"})
        return httpx.Response(402, json=legacy_402)

    respx.post(f"{base_url}/api/call/legacy-svc").mock(side_effect=capture)

    client.call("legacy-svc")

    assert "x-payment-txhash" in captured_headers
    assert "x-payment-txhash-provider" not in captured_headers
    assert captured_headers.get("x-payment-chain") == "base"
    assert captured_headers.get("x-agent-wallet") == client.wallet_address
