import requests


class CardApiOutOfStockError(RuntimeError):
    pass


class CardApiClient:
    def __init__(
        self,
        api_url,
        token,
        source_tag="auto_reply",
        max_uses=5,
        duration_days=1,
        timeout_seconds=15,
        session=None,
    ):
        self.api_url = str(api_url or "").strip()
        self.token = str(token or "").strip()
        self.source_tag = str(source_tag or "auto_reply").strip()
        self.max_uses = int(max_uses or 5)
        self.duration_days = int(duration_days or 1)
        self.timeout_seconds = int(timeout_seconds or 15)
        self.session = session or requests.Session()

    def generate_card(self, order_id):
        if not self.api_url:
            raise ValueError("CARD_API_URL is required")
        if not self.token:
            raise ValueError("CARD_API_TOKEN is required")

        payload = {
            "orderId": str(order_id),
            "sourceTag": self.source_tag,
            "maxUses": self.max_uses,
            "durationDays": self.duration_days,
        }
        response = self.session.post(
            self.api_url,
            json=payload,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        raw = response.json()
        card = self._pick(
            raw,
            (
                "card",
                "code",
                "secret",
                "cardSecret",
                "redeemCode",
                "cardNo",
                "cardCode",
                "cardKey",
                "cardNumber",
                "key",
            ),
        )
        redeem_url = self._pick(
            raw,
            (
                "url",
                "redeemUrl",
                "redeemURL",
                "redeem_url",
                "link",
                "redeemLink",
                "publicUrl",
                "publicURL",
                "public_url",
                "cardUrl",
                "cardURL",
                "card_url",
                "shortUrl",
                "short_url",
                "linkUrl",
            ),
        )
        if self._is_out_of_stock(raw) or (not card and not redeem_url):
            raise CardApiOutOfStockError("卡密接口返回库存不足")
        return {
            "orderId": str(order_id),
            "card": card,
            "redeemUrl": redeem_url,
            "raw": raw,
        }

    def get_inventory(self):
        if not self.api_url:
            raise ValueError("CARD_API_URL is required")
        if not self.token:
            raise ValueError("CARD_API_TOKEN is required")

        response = self.session.get(
            f"{self.api_url.rstrip('/')}/inventory",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        raw = response.json()
        return {
            "available": int(self._pick(raw, ("available",)) or 0),
            "raw": raw,
        }

    def _pick(self, value, keys):
        if isinstance(value, dict):
            for key in keys:
                found = value.get(key)
                if found:
                    return str(found)
            for nested in value.values():
                found = self._pick(nested, keys)
                if found:
                    return found
        if isinstance(value, list):
            for nested in value:
                found = self._pick(nested, keys)
                if found:
                    return found
        return ""

    def _is_out_of_stock(self, raw):
        if not isinstance(raw, dict):
            return False
        if raw.get("available") == 0:
            return True
        message = str(
            raw.get("message")
            or raw.get("msg")
            or raw.get("error")
            or raw.get("reason")
            or ""
        )
        if raw.get("ok") is False and any(term in message for term in ("库存", "不足", "没有账号", "无法生成")):
            return True
        return False
