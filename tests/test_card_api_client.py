import unittest

from card_api_client import CardApiClient, CardApiOutOfStockError


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, payload=None, get_payload=None):
        self.payload = payload if payload is not None else {}
        self.get_payload = get_payload if get_payload is not None else self.payload
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "json": json,
                "headers": headers,
                "timeout": timeout,
            }
        )
        return FakeResponse(self.payload)

    def get(self, url, headers=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "headers": headers,
                "timeout": timeout,
            }
        )
        return FakeResponse(self.get_payload)


class CardApiClientTests(unittest.TestCase):
    def test_generate_card_posts_expected_payload_and_auth_header(self):
        session = FakeSession(
            {
                "code": "card-001",
                "url": "https://team.example.com/redeem/card-001",
            }
        )
        client = CardApiClient(
            api_url="https://api.example.com/cards",
            token="secret-token",
            max_uses=5,
            duration_days=1,
            session=session,
        )

        result = client.generate_card("4502119251258018232")

        self.assertEqual(session.calls[0]["url"], "https://api.example.com/cards")
        self.assertEqual(session.calls[0]["headers"]["Authorization"], "Bearer secret-token")
        self.assertEqual(
            session.calls[0]["json"],
            {
                "orderId": "4502119251258018232",
                "sourceTag": "auto_reply",
                "maxUses": 5,
                "durationDays": 1,
            },
        )
        self.assertEqual(result["card"], "card-001")
        self.assertEqual(result["redeemUrl"], "https://team.example.com/redeem/card-001")

    def test_generate_card_extracts_nested_card_fields(self):
        session = FakeSession(
            {
                "data": {
                    "cardSecret": "nested-card",
                    "redeemUrl": "https://team.example.com/redeem/nested-card",
                }
            }
        )
        client = CardApiClient(
            api_url="https://api.example.com/cards",
            token="secret-token",
            session=session,
        )

        result = client.generate_card("order-1")

        self.assertEqual(result["card"], "nested-card")
        self.assertEqual(result["redeemUrl"], "https://team.example.com/redeem/nested-card")

    def test_generate_card_accepts_card_url_and_card_no_response_fields(self):
        session = FakeSession(
            {
                "ok": True,
                "data": {
                    "cardNo": "card-006",
                    "cardUrl": "https://team.example.com/redeem/card-006",
                },
            }
        )
        client = CardApiClient(
            api_url="https://api.example.com/cards",
            token="secret-token",
            session=session,
        )

        result = client.generate_card("order-1")

        self.assertEqual(result["card"], "card-006")
        self.assertEqual(result["redeemUrl"], "https://team.example.com/redeem/card-006")

    def test_generate_card_prefers_public_url_for_delivery_link(self):
        session = FakeSession(
            {
                "ok": True,
                "cardKey": "f08a2928bcf1",
                "publicUrl": "https://example.com/qrcard=f08a2928bcf1",
                "accountId": 11,
                "sourceTag": "auto_reply",
                "orderId": "order-20260621-001",
            }
        )
        client = CardApiClient(
            api_url="https://api.example.com/cards",
            token="secret-token",
            session=session,
        )

        result = client.generate_card("order-20260621-001")

        self.assertEqual(result["card"], "f08a2928bcf1")
        self.assertEqual(result["redeemUrl"], "https://example.com/qrcard=f08a2928bcf1")

    def test_get_inventory_calls_inventory_endpoint_with_auth_header(self):
        session = FakeSession(get_payload={"ok": True, "available": 12})
        client = CardApiClient(
            api_url="https://api.example.com/cards",
            token="secret-token",
            session=session,
        )

        result = client.get_inventory()

        self.assertEqual(session.calls[0]["url"], "https://api.example.com/cards/inventory")
        self.assertEqual(session.calls[0]["headers"]["Authorization"], "Bearer secret-token")
        self.assertEqual(result["available"], 12)

    def test_generate_card_raises_out_of_stock_when_api_returns_no_card(self):
        session = FakeSession({"ok": False, "message": "库存不足，没有账号可生成"})
        client = CardApiClient(
            api_url="https://api.example.com/cards",
            token="secret-token",
            session=session,
        )

        with self.assertRaisesRegex(CardApiOutOfStockError, "卡密接口返回库存不足"):
            client.generate_card("order-1")


if __name__ == "__main__":
    unittest.main()
