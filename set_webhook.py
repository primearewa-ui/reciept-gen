import argparse
import asyncio
import os
import sys

import httpx


async def main():
    parser = argparse.ArgumentParser(description="Register ReceiptGen's Telegram webhook.")
    parser.add_argument("base_url", help="Deployed app base URL, e.g. https://my-app.vercel.app")
    args = parser.parse_args()

    token = os.getenv("BOT_TOKEN", "").strip()
    secret = os.getenv("WEBHOOK_SECRET", "").strip()
    if not token or not secret:
        raise SystemExit("Set BOT_TOKEN and WEBHOOK_SECRET in your local environment first.")

    url = args.base_url.rstrip("/") + "/webhook"
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"https://api.telegram.org/bot{token}/setWebhook",
            json={
                "url": url,
                "secret_token": secret,
                "allowed_updates": ["message", "callback_query", "pre_checkout_query"],
                "drop_pending_updates": False,
            },
        )
        response.raise_for_status()
        result = response.json()
        print(result)
        if not result.get("ok"):
            raise SystemExit("Telegram did not accept the webhook. Check the token and URL.")


if __name__ == "__main__":
    asyncio.run(main())
