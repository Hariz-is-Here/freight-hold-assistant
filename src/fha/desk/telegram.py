import httpx


class TelegramError(Exception):
    pass


class Telegram:
    def __init__(self, api_base: str, token: str, timeout: float = 30):
        self.base = f"{api_base.rstrip('/')}/bot{token or 'simulator'}/"
        self.timeout = timeout

    def _call(self, method: str, **params) -> dict | list:
        try:
            response = httpx.post(self.base + method, json=params, timeout=self.timeout)
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TelegramError(f"{method} failed: {type(exc).__name__}") from exc
        if not data.get("ok"):
            raise TelegramError(f"{method} refused: {data.get('description', 'no reason given')}")
        return data["result"]

    def updates(self, offset: int, wait: int = 0) -> list[dict]:
        return self._call("getUpdates", offset=offset, timeout=wait, allowed_updates=["message"])

    def send(self, chat_id: str, text: str) -> dict:
        return self._call("sendMessage", chat_id=int(chat_id), text=text)
