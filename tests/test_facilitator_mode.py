"""Lot L-Py: tests for the EIP-3009 facilitator payment mode (Polygon).

Covers:
- PaymentHandler.should_use_facilitator() with the new top-level facilitator field
- PaymentHandler.get_facilitator_url() resolution priority
- PaymentHandler.pay() dispatches to send_via_facilitator for facilitator mode
- X402Client dispatches to facilitator path on Polygon 402 responses
- Facilitator URL resolved from both top-level and networks[].facilitator
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx

from x402_bazaar.payment import PaymentHandler
from x402_bazaar.types import NetworkInfo, PaymentDetails, PaymentResult

_KEY = "0x" + "ab" * 32
_FACIL_URL = "https://x402.polygon.technology"


def _facil_details(
    *,
    top_level: bool = True,
    in_network: bool = False,
) -> PaymentDetails:
    """Build a Polygon 402 PaymentDetails with facilitator URL in various positions."""
    networks = []
    if in_network:
        networks.append(
            NetworkInfo(
                network="polygon",
                chainId=137,
                label="Polygon",
                facilitator=_FACIL_URL,
            )
        )
    else:
        networks.append(NetworkInfo(network="polygon", chainId=137, label="Polygon"))

    return PaymentDetails(
        amount=0.01,
        network="polygon",
        payment_mode=None,
        provider_wallet="0x" + "cc" * 20,
        recipient="0x" + "dd" * 20,
        facilitator=_FACIL_URL if top_level else None,
        networks=networks,
    )


# ---------------------------------------------------------------------------
# should_use_facilitator
# ---------------------------------------------------------------------------


class TestShouldUseFacilitator:
    def test_polygon_top_level_facilitator(self) -> None:
        h = PaymentHandler(_KEY, "polygon")
        assert h.should_use_facilitator(_facil_details(top_level=True)) is True

    def test_polygon_network_facilitator(self) -> None:
        h = PaymentHandler(_KEY, "polygon")
        assert h.should_use_facilitator(_facil_details(top_level=False, in_network=True)) is True

    def test_polygon_no_facilitator(self) -> None:
        h = PaymentHandler(_KEY, "polygon")
        d = PaymentDetails(amount=0.01, networks=[], facilitator=None)
        assert h.should_use_facilitator(d) is False

    def test_base_with_facilitator_field_false(self) -> None:
        """Non-Polygon chain must never use facilitator even if field is set."""
        h = PaymentHandler(_KEY, "base")
        d = PaymentDetails(amount=0.01, facilitator=_FACIL_URL, networks=[])
        assert h.should_use_facilitator(d) is False

    def test_skale_with_facilitator_field_false(self) -> None:
        h = PaymentHandler(_KEY, "skale")
        d = PaymentDetails(amount=0.01, facilitator=_FACIL_URL, networks=[])
        assert h.should_use_facilitator(d) is False


# ---------------------------------------------------------------------------
# get_facilitator_url — priority: top-level > networks[]
# ---------------------------------------------------------------------------


class TestGetFacilitatorUrl:
    def test_top_level_wins(self) -> None:
        h = PaymentHandler(_KEY, "polygon")
        d = PaymentDetails(
            amount=0.01,
            facilitator="https://top-level.example",
            networks=[
                NetworkInfo(
                    network="polygon",
                    chainId=137,
                    label="Polygon",
                    facilitator="https://networks-level.example",
                )
            ],
        )
        assert h.get_facilitator_url(d) == "https://top-level.example"

    def test_networks_fallback(self) -> None:
        h = PaymentHandler(_KEY, "polygon")
        d = _facil_details(top_level=False, in_network=True)
        assert h.get_facilitator_url(d) == _FACIL_URL

    def test_none_when_absent(self) -> None:
        h = PaymentHandler(_KEY, "polygon")
        d = PaymentDetails(amount=0.01, facilitator=None, networks=[])
        assert h.get_facilitator_url(d) is None

    def test_none_for_wrong_network_in_list(self) -> None:
        h = PaymentHandler(_KEY, "polygon")
        d = PaymentDetails(
            amount=0.01,
            facilitator=None,
            networks=[
                NetworkInfo(
                    network="base",
                    chainId=8453,
                    label="Base",
                    facilitator="https://wrong.example",
                )
            ],
        )
        assert h.get_facilitator_url(d) is None


# ---------------------------------------------------------------------------
# PaymentHandler.pay() dispatch
# ---------------------------------------------------------------------------


class TestPayFacilitatorDispatch:
    @pytest.mark.asyncio
    async def test_pay_calls_send_via_facilitator(self) -> None:
        """pay() must call send_via_facilitator when on Polygon with a facilitator URL."""
        handler = PaymentHandler(_KEY, "polygon")
        details = _facil_details(top_level=True)

        facil_result = PaymentResult(
            tx_hash="0x" + "ab" * 32,
            chain="polygon",
            amount=0.01,
        )

        async def fake_balance(**_kw: object) -> float:
            return 1.0

        with (
            patch.object(handler, "get_balance", side_effect=fake_balance),
            patch.object(
                handler, "send_via_facilitator", new=AsyncMock(return_value=facil_result)
            ) as mock_facil,
        ):
            result = await handler.pay(details)

        mock_facil.assert_called_once()
        call_args = mock_facil.call_args
        # First positional arg is the recipient
        assert call_args[0][0] in (details.provider_wallet, details.recipient)
        assert call_args[0][2] == _FACIL_URL
        assert result is facil_result

    @pytest.mark.asyncio
    async def test_pay_does_not_call_facilitator_on_base(self) -> None:
        """Even if facilitator field is set, Base chain must use direct transfer."""
        handler = PaymentHandler(_KEY, "base")
        details = PaymentDetails(
            amount=0.01,
            recipient="0x" + "dd" * 20,
            facilitator=_FACIL_URL,
            networks=[],
        )

        direct_result = PaymentResult(tx_hash="0x" + "aa" * 32, chain="base", amount=0.01)

        async def fake_balance(**_kw: object) -> float:
            return 1.0

        with (
            patch.object(handler, "get_balance", side_effect=fake_balance),
            patch.object(
                handler, "send_usdc", new=AsyncMock(return_value=direct_result)
            ) as mock_direct,
            patch.object(handler, "send_via_facilitator", new=AsyncMock()) as mock_facil,
        ):
            result = await handler.pay(details)

        mock_direct.assert_called_once()
        mock_facil.assert_not_called()
        assert result is direct_result


# ---------------------------------------------------------------------------
# X402Client — end-to-end with Polygon facilitator 402 body
# ---------------------------------------------------------------------------


def _make_polygon_402_body() -> dict:
    return {
        "error": "Payment Required",
        "payment_details": {
            "amount": 0.01,
            "currency": "USDC",
            "network": "polygon",
            "recipient": "0x" + "dd" * 20,
            "facilitator": _FACIL_URL,
            "networks": [
                {
                    "network": "polygon",
                    "chainId": 137,
                    "label": "Polygon",
                    "facilitator": _FACIL_URL,
                }
            ],
        },
    }


@respx.mock
def test_client_polygon_facilitator_flow_sync() -> None:
    """X402Client on Polygon: 402 with facilitator triggers EIP-3009 path."""
    from x402_bazaar.client import X402Client

    facil_result = PaymentResult(tx_hash="0x" + "ab" * 32, chain="polygon", amount=0.01)

    with patch("x402_bazaar.client.load_or_create_wallet") as mock_wallet:
        mock_wallet.return_value = MagicMock(
            private_key=_KEY, address="0x" + "ab" * 20, is_new=False
        )
        client = X402Client(private_key=_KEY, chain="polygon")

    client._payment.pay_sync = MagicMock(return_value=facil_result)
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/polygon-svc").mock(
        side_effect=[
            httpx.Response(402, json=_make_polygon_402_body()),
            httpx.Response(200, json={"data": "ok"}),
        ]
    )

    result = client.call("polygon-svc")
    assert result.status == "success"
    assert result.tx_hash == facil_result.tx_hash


@respx.mock
@pytest.mark.asyncio
async def test_client_polygon_facilitator_flow_async() -> None:
    """Async path: Polygon facilitator 402 → pay() called with correct details."""
    from x402_bazaar.client import X402Client

    facil_result = PaymentResult(tx_hash="0x" + "cd" * 32, chain="polygon", amount=0.01)

    with patch("x402_bazaar.client.load_or_create_wallet") as mock_wallet:
        mock_wallet.return_value = MagicMock(
            private_key=_KEY, address="0x" + "ab" * 20, is_new=False
        )
        client = X402Client(private_key=_KEY, chain="polygon")

    client._payment.pay = AsyncMock(return_value=facil_result)
    base_url = client._base_url

    respx.post(f"{base_url}/api/call/polygon-svc").mock(
        side_effect=[
            httpx.Response(402, json=_make_polygon_402_body()),
            httpx.Response(200, json={"data": "ok"}),
        ]
    )

    result = await client.call_async("polygon-svc")
    assert result.status == "success"

    # Verify the PaymentDetails passed to pay() carried the facilitator URL
    call_args = client._payment.pay.call_args
    passed_details = call_args[0][0]
    assert passed_details.facilitator == _FACIL_URL
