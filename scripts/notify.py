import io
import logging
import os
import typing as typ

import requests


def _get_telegram_config() -> tuple[str | None, str | None, str]:
    tg_token = os.getenv("TG_BOT_TOKEN")
    tg_chat_id = os.getenv("TG_CHAT_ID")
    api_base = os.getenv("TG_API_BASE", "https://api.telegram.org").rstrip("/")
    return tg_token, tg_chat_id, api_base


class TelegramBalanceNotify(typ.NamedTuple):
    def __call__(self, user_id, balance):
        threshold = float(os.getenv("BALANCE", 10.0))
        logging.info(
            "Check the electricity bill balance. When the balance is less than %s CNY, the notification will be sent",
            threshold,
        )
        if balance >= threshold:
            return False

        tg_token, tg_chat_id, api_base = _get_telegram_config()
        if not tg_token or not tg_chat_id:
            logging.warning("Telegram balance notification is not configured.")
            return False

        url = f"{api_base}/bot{tg_token}/sendMessage"
        payload = {
            "chat_id": tg_chat_id,
            "text": f"您用户号{user_id}的当前电费余额为：{balance}元，请及时充值。",
        }
        try:
            resp = requests.post(url, json=payload, timeout=10)
            if resp.status_code == 200:
                logging.info(
                    "The current balance of user id %s is %s CNY less than %s CNY, telegram notice has been sent.",
                    user_id,
                    balance,
                    threshold,
                )
                return True
            logging.error("Telegram balance push failed: %s", resp.text)
        except Exception as exc:
            logging.exception("Telegram balance push exception: %s", exc)
        return False


class UrlLoginQrCodeNotify(typ.NamedTuple):
    def __call__(self, qrcode) -> bool:
        tg_token, tg_chat_id, api_base = _get_telegram_config()
        if not tg_token or not tg_chat_id:
            logging.warning("Telegram QRCode notification is not configured.")
            return False

        url = f"{api_base}/bot{tg_token}/sendPhoto"
        files = {
            "photo": ("qrcode.png", io.BytesIO(qrcode), "image/png")
        }
        data = {
            "chat_id": tg_chat_id,
            "caption": "新的国网登录二维码",
        }

        try:
            resp = requests.post(url, files=files, data=data, timeout=10)
            if resp.status_code == 200:
                logging.info("QRCode sent to Telegram")
                return True
            logging.error("Telegram QRCode push failed: %s", resp.text)
        except Exception as exc:
            logging.exception("Telegram QRCode push exception: %s", exc)

        return False
