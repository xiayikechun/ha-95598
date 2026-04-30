import io
import logging
import os
import typing as typ

import requests


def _get_telegram_config() -> tuple[str | None, str | None]:
    tg_token = os.getenv("TG_BOT_TOKEN")
    tg_chat_id = os.getenv("TG_CHAT_ID")
    return tg_token, tg_chat_id


def _send_telegram_message(text: str) -> bool:
    tg_token, tg_chat_id = _get_telegram_config()
    if not tg_token or not tg_chat_id:
        logging.warning("Telegram message notification is not configured.")
        return False

    url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
    payload = {
        "chat_id": tg_chat_id,
        "text": text,
    }
    try:
        resp = requests.post(url, json=payload, timeout=10)
        if resp.status_code == 200:
            return True
        logging.error("Telegram message push failed: %s", resp.text)
    except Exception as exc:
        logging.exception("Telegram message push exception: %s", exc)
    return False


class TelegramBalanceNotify(typ.NamedTuple):
    def __call__(self, user_id, balance):
        threshold = float(os.getenv("BALANCE", 10.0))
        logging.info(
            "Check the electricity bill balance. When the balance is less than %s CNY, the notification will be sent",
            threshold,
        )
        if balance >= threshold:
            return False

        if _send_telegram_message(f"您用户号{user_id}的当前电费余额为：{balance}元，请及时充值。"):
            logging.info(
                "The current balance of user id %s is %s CNY less than %s CNY, telegram notice has been sent.",
                user_id,
                balance,
                threshold,
            )
            return True
        return False


class TelegramDataStaleNotify(typ.NamedTuple):
    def __call__(self, user_id: str, latest_date: str, stale_days: int) -> bool:
        message = (
            f"国网数据停更告警\n"
            f"用户号：{user_id}\n"
            f"最新日电量日期：{latest_date}\n"
            f"距离今天已落后：{stale_days}天\n"
            f"请检查登录、验证码或网站状态。"
        )
        if _send_telegram_message(message):
            logging.info(
                "Telegram stale data notice has been sent for user %s, latest_date=%s, stale_days=%s.",
                user_id,
                latest_date,
                stale_days,
            )
            return True
        return False


class UrlLoginQrCodeNotify(typ.NamedTuple):
    def __call__(self, qrcode) -> bool:
        tg_token, tg_chat_id = _get_telegram_config()
        if not tg_token or not tg_chat_id:
            logging.warning("Telegram QRCode notification is not configured.")
            return False

        url = f"https://api.telegram.org/bot{tg_token}/sendPhoto"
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
