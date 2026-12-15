# Auto Reply

自动回复和自动发货工具。当前是规则模式，不依赖大模型。

## 功能

- 首次触达自动发送欢迎语
- 命中关键词时发送固定回复
- 未命中规则时保存留言，不乱回
- 支持手动接管和恢复自动回复
- 支持待发货订单自动发送卡密链接
- 启动后自动打开本地面板和持久化登录浏览器

## 配置

复制 `.env.example` 为 `.env`，至少配置：

```env
COOKIES_STR=
TOGGLE_KEYWORDS=。
SIMULATE_HUMAN_TYPING=False
```

自动发货相关：

```env
ORDER_DELIVERY_ENABLED=True
DELIVERY_CARD_SECRET_DIR=data/card_secrets

CARD_API_URL=https://api.example.com/cards
CARD_API_TOKEN=
CARD_API_MAX_USES=5
CARD_API_DURATION_DAYS=1
```

说明：
- `DELIVERY_CARD_SECRET_DIR`：本地卡密文件目录，按商品 `item_id` 分文件存放。
- `CARD_API_*`：卡密接口配置。接口返回 `url/redeemUrl/link/redeemLink` 时优先把这个链接直接发给买家；否则发送返回的 `card/code/secret/cardSecret/redeemCode`。
- 不再配置单独的兑换链接。

## 本地卡密文件

目录：`data/card_secrets/`

文件名：`<item_id>.txt`

内容：一行一个卡密链接或卡密内容，例如：

```txt
https://team.example.com/card/abc
https://team.example.com/card/def
```

发货消息格式：

```txt
🚀 发货成功，请查收：

卡密链接：
https://team.example.com/card/abc
```

## 运行

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8765
```

面板地址：

```txt
http://127.0.0.1:8765/
```
