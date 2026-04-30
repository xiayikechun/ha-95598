import os
import sys
import types


class _RequestsStub:
    def __init__(self):
        self.calls = []

    def post(self, url, json=None, files=None, data=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "json": json,
                "files": files,
                "data": data,
                "timeout": timeout,
            }
        )
        return types.SimpleNamespace(status_code=200, text="ok")


requests_stub = _RequestsStub()
sys.modules["requests"] = requests_stub

from scripts.support.notifier import NoopNotifier, TelegramNotifier, build_notifier  # noqa: E402


def test_build_notifier_defaults_to_noop() -> None:
    os.environ.pop("NOTIFIER", None)
    os.environ.pop("TG_BOT_TOKEN", None)
    os.environ.pop("TG_CHAT_ID", None)
    notifier = build_notifier()
    assert isinstance(notifier, NoopNotifier)


def test_telegram_notifier_sends_stale_message() -> None:
    notifier = TelegramNotifier(bot_token="test_token", chat_id="test_chat_id")
    assert notifier.send_stale_data_alert("test_user", "2026-04-20", 3) is True
    assert requests_stub.calls[-1]["url"].endswith("/bottest_token/sendMessage")


def test_telegram_notifier_sends_qr_code() -> None:
    notifier = TelegramNotifier(bot_token="test_token", chat_id="test_chat_id")
    assert notifier.send_qr_code(b"fake_png") is True
    assert requests_stub.calls[-1]["url"].endswith("/bottest_token/sendPhoto")
