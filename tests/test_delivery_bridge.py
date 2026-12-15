import unittest

from platform_apis import PlatformApis


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeCookies:
    def __init__(self, token):
        self.token = token

    def get(self, key, default=None):
        if key == "_m_h5_tk":
            return self.token
        return default


class FakeOrderSession:
    def __init__(self):
        self.calls = []
        self.cookies = FakeCookies("testtoken_suffix")

    def post(self, url, params=None, data=None):
        self.calls.append(
            {
                "url": url,
                "params": params,
                "data": data,
            }
        )
        return FakeResponse(
            {
                "ret": ["SUCCESS::调用成功"],
                "data": {
                    "status": 2,
                    "peerUserId": 2217743439103,
                    "utArgs": {
                        "orderMainTitle": "待发货",
                    },
                    "components": [
                        {
                            "render": "orderInfoVO",
                            "data": {
                                "itemInfo": {
                                    "title": "product-title",
                                    "price": 15,
                                },
                                "orderInfoList": [
                                    {"title": "买家昵称", "value": "buyer-name"},
                                    {"title": "下单时间", "value": "2026-03-15 17:20:00"},
                                ],
                            },
                        }
                    ],
                },
            }
        )


class OrderDetailTests(unittest.TestCase):
    def test_query_order_detail_for_delivery_returns_normalized_pending_shipment_snapshot(self):
        api = PlatformApis()
        api.session = FakeOrderSession()

        result = api.query_order_detail_for_delivery("4502119251258018232")

        self.assertEqual(result["orderId"], "4502119251258018232")
        self.assertEqual(result["orderStatus"], 2)
        self.assertEqual(result["orderStatusText"], "待发货")
        self.assertEqual(result["buyerUserId"], "2217743439103")
        self.assertEqual(result["buyerNickname"], "buyer-name")
        self.assertEqual(result["itemTitle"], "product-title")
        self.assertEqual(result["actualPaid"], 15)


if __name__ == "__main__":
    unittest.main()
