import os
import sys
import types


class _RequestsStub:
    def __init__(self):
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "json": json,
                "timeout": timeout,
            }
        )
        return types.SimpleNamespace(status_code=200, text="ok")


requests_stub = _RequestsStub()
sys.modules["requests"] = requests_stub

from notify import TelegramBalanceNotify  # noqa: E402


def test_telegram_balance_notify() -> None:
    os.environ["TG_BOT_TOKEN"] = "test_token"
    os.environ["TG_CHAT_ID"] = "test_chat_id"
    os.environ["BALANCE"] = "10.0"

    telegram_notify = TelegramBalanceNotify()
    assert telegram_notify("test_user", 5.0) is True
    assert requests_stub.calls[-1]["url"].endswith("/bottest_token/sendMessage")
    assert requests_stub.calls[-1]["json"]["chat_id"] == "test_chat_id"
