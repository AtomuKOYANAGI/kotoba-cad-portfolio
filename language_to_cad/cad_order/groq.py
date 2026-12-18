"""Groq Chat Completions transport for JSON responses."""

from http.client import HTTPException
import json
from math import isfinite
import re
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .drawing import DrawingError, _unique_keys


ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "openai/gpt-oss-120b"
DEFAULT_TIMEOUT = 120
USER_AGENT = "Language-to-AutoCAD/1.0"

ACCESS_HINTS = {
    "model_permission_blocked_org": "Groq ConsoleのOrganization → Limitsで、このモデルの許可を確認してください。",
    "model_permission_blocked_project": "APIキーを発行したプロジェクトのProject → Limitsで、このモデルの許可を確認してください。",
    "model_terms_required": "Groq ConsoleのOrganization → Model Termsで、このモデルの利用条件を確認してください。",
    "organization_restricted": "APIキーを発行したGroq組織の利用状態を確認してください。",
}


def _error_detail(error: HTTPError, api_key: str) -> str:
    headers = error.headers or {}
    try:
        body = error.read(8192)
    except (OSError, HTTPException):
        body = b""
    finally:
        error.close()
    if headers.get("cf-error-type") == "1010" or body.strip().lower() == b"error code: 1010":
        return "Cloudflare 1010"
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return ""
    details = data.get("error") if isinstance(data, dict) else None
    if isinstance(details, dict):
        for field in ("code", "type"):
            value = details.get(field)
            if (
                isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value)
                and api_key not in value and not value.startswith("gsk_")
            ):
                return value
    return ""


def json_completion(
    messages: list[dict], model: str, api_key: str, deadline: float, *, max_tokens: int,
) -> dict:
    payload = {
        "model": model,
        "messages": messages,
        "response_format": {"type": "json_object"},
        "max_completion_tokens": max_tokens,
        "temperature": 0,
        "stream": False,
    }
    if model.startswith("openai/gpt-oss-"):
        payload["reasoning_effort"] = "low"
        payload["include_reasoning"] = False
    request = Request(
        ENDPOINT,
        data=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    request.add_unredirected_header("Authorization", f"Bearer {api_key}")
    for attempt in range(3):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise DrawingError("Groqの応答待ちが制限時間を超えました。")
        try:
            with urlopen(request, timeout=remaining) as response:
                choice = json.load(response, object_pairs_hook=_unique_keys)["choices"][0]
            if choice.get("finish_reason") == "length":
                raise DrawingError("Groqの応答が生成上限で打ち切られました。")
            value = json.loads(choice["message"]["content"], object_pairs_hook=_unique_keys)
            if not isinstance(value, dict):
                raise DrawingError("Groqの応答にはJSONオブジェクトが必要です。")
            return value
        except HTTPError as error:
            status = error.code
            if status == 429 or 500 <= status < 600:
                retry_after = error.headers.get("Retry-After") if error.headers else None
                try:
                    delay = float(retry_after) if retry_after is not None else float(2**attempt)
                except ValueError:
                    delay = float(2**attempt)
                if attempt < 2 and isfinite(delay) and 0 <= delay < deadline - monotonic():
                    error.close()
                    sleep(delay)
                    continue
            if status == 429:
                error.close()
                raise DrawingError("Groqの利用上限に達しました。時間をおいて実行してください。") from error
            detail = _error_detail(error, api_key)
            status_label = f"HTTP {status}" + (f" / {detail}" if detail else "")
            if status == 401:
                raise DrawingError(f"Groqの認証に失敗しました（{status_label}）。GROQ_API_KEYに有効なキーを設定してください。") from error
            if status == 403:
                hint = ACCESS_HINTS.get(detail, "Groqの組織・プロジェクトの設定を確認してください。")
                if detail == "Cloudflare 1010":
                    hint = "Groqの接続先でクライアントの通信が拒否されました。Groqのサポートにエラー番号を伝えてください。"
                raise DrawingError(f"Groqへのアクセスが拒否されました（{status_label}）。{hint}") from error
            raise DrawingError(f"Groqへのリクエストが失敗しました（{status_label}）。") from error
        except TimeoutError as error:
            raise DrawingError("Groqの応答待ちが制限時間を超えました。") from error
        except (URLError, HTTPException) as error:
            raise DrawingError("Groqとの通信に失敗しました。インターネット接続を確認してください。") from error
        except (json.JSONDecodeError, UnicodeError, KeyError, IndexError, TypeError, AttributeError, RecursionError) as error:
            raise DrawingError("GroqのAPI応答を読み取れませんでした。") from error
    raise DrawingError("Groqへの再試行回数を超えました。")
