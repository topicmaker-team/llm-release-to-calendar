"""Gmail の受信箱を監視し、特定の件名を持つメールの本文を解析して
Google カレンダーのイベントとして登録するスクリプト。

GitHub Actions の cron などから定期実行されることを想定している。

処理の流れ:
  1. OAuth リフレッシュトークンから Gmail / Calendar の認証情報を構築
  2. 「処理済み」ラベルが付いていない、対象件名のメールを検索
  3. 各メールの本文を Claude に渡し、日時などのイベント情報を抽出
  4. Google カレンダーにイベントを作成
  5. 処理済みラベルを付与して再処理を防ぐ

設定はすべて環境変数で行う（README.md 参照）。
"""

from __future__ import annotations

import base64
import json
import os
import sys
from datetime import datetime, timedelta

import anthropic
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

# --- 環境変数による設定 -------------------------------------------------

# Google OAuth（個人 Gmail アカウント用のリフレッシュトークン方式）
GOOGLE_CLIENT_ID = os.environ["GOOGLE_CLIENT_ID"]
GOOGLE_CLIENT_SECRET = os.environ["GOOGLE_CLIENT_SECRET"]
GOOGLE_REFRESH_TOKEN = os.environ["GOOGLE_REFRESH_TOKEN"]

# Anthropic API（本文からの日時抽出に使用）
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]

# カレンダー登録の対象とするメール件名。部分一致で検索する。
# 例: "リリースのお知らせ"
EMAIL_SUBJECT_QUERY = os.environ.get("EMAIL_SUBJECT_QUERY", "")

# イベントを登録するカレンダー ID（既定はプライマリ）
CALENDAR_ID = os.environ.get("CALENDAR_ID", "primary")

# イベントのタイムゾーン（IANA 名）
TIMEZONE = os.environ.get("TIMEZONE", "Asia/Tokyo")

# 利用する Claude モデル
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-4-8")

# 処理済み / 解析失敗を表す Gmail ラベル名
PROCESSED_LABEL = os.environ.get("PROCESSED_LABEL", "CalendarRegistered")
FAILED_LABEL = os.environ.get("FAILED_LABEL", "CalendarParseFailed")

# 1 回の実行で処理する最大件数
MAX_MESSAGES = int(os.environ.get("MAX_MESSAGES", "20"))

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.events",
]


# --- 認証 ---------------------------------------------------------------

def build_credentials() -> Credentials:
    """リフレッシュトークンからアクセストークンを取得する。"""
    creds = Credentials(
        token=None,
        refresh_token=GOOGLE_REFRESH_TOKEN,
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        token_uri="https://oauth2.googleapis.com/token",
        scopes=GMAIL_SCOPES,
    )
    creds.refresh(Request())
    return creds


# --- Gmail ヘルパー -----------------------------------------------------

def ensure_label(gmail, name: str) -> str:
    """ラベルが存在しなければ作成し、ラベル ID を返す。"""
    labels = gmail.users().labels().list(userId="me").execute().get("labels", [])
    for label in labels:
        if label["name"] == name:
            return label["id"]
    created = (
        gmail.users()
        .labels()
        .create(
            userId="me",
            body={
                "name": name,
                "labelListVisibility": "labelShow",
                "messageListVisibility": "show",
            },
        )
        .execute()
    )
    return created["id"]


def search_messages(gmail) -> list[dict]:
    """対象件名で未処理のメールを検索する。"""
    query_parts = ["in:inbox", f"-label:{PROCESSED_LABEL}", f"-label:{FAILED_LABEL}"]
    if EMAIL_SUBJECT_QUERY:
        # 件名にスペースを含む場合に備えて引用符で囲む
        query_parts.append(f'subject:"{EMAIL_SUBJECT_QUERY}"')
    query = " ".join(query_parts)

    result = (
        gmail.users()
        .messages()
        .list(userId="me", q=query, maxResults=MAX_MESSAGES)
        .execute()
    )
    return result.get("messages", [])


def _decode_part(data: str) -> str:
    return base64.urlsafe_b64decode(data.encode("utf-8")).decode("utf-8", errors="replace")


def extract_body(payload: dict) -> str:
    """MIME ツリーを走査して本文テキストを取り出す（text/plain 優先）。"""
    plain: list[str] = []
    html: list[str] = []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        body = part.get("body", {})
        data = body.get("data")
        if mime == "text/plain" and data:
            plain.append(_decode_part(data))
        elif mime == "text/html" and data:
            html.append(_decode_part(data))
        for sub in part.get("parts", []) or []:
            walk(sub)

    walk(payload)

    if plain:
        return "\n".join(plain)
    if html:
        # 簡易的にタグを除去
        import re

        text = "\n".join(html)
        text = re.sub(r"<\s*br\s*/?>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        return text
    return ""


def get_header(payload: dict, name: str) -> str:
    for header in payload.get("headers", []):
        if header.get("name", "").lower() == name.lower():
            return header.get("value", "")
    return ""


# --- Claude による本文解析 ----------------------------------------------

EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "found": {
            "type": "boolean",
            "description": "本文からイベントの日時を特定できたかどうか",
        },
        "summary": {"type": "string", "description": "イベントのタイトル"},
        "all_day": {"type": "boolean", "description": "終日イベントかどうか"},
        "start": {
            "type": "string",
            "description": "開始日時 (ISO 8601, 例 2026-06-15T14:00:00)。終日の場合は日付のみでも可。",
        },
        "end": {
            "type": "string",
            "description": "終了日時 (ISO 8601)。不明な場合は開始の1時間後とする。",
        },
        "location": {"type": "string", "description": "場所。不明なら空文字。"},
        "description": {
            "type": "string",
            "description": "イベントの補足説明。元メールの要点を含める。",
        },
    },
    "required": ["found", "summary", "all_day", "start", "end", "location", "description"],
    "additionalProperties": False,
}


def parse_event(client: anthropic.Anthropic, subject: str, received: str, body: str) -> dict:
    """メール本文からイベント情報を抽出する。"""
    today = datetime.now().strftime("%Y-%m-%d")
    prompt = (
        "あなたはメールからカレンダー予定を抽出するアシスタントです。"
        "以下のメールから、登録すべきイベントの日時とタイトルを抽出してください。\n\n"
        f"今日の日付: {today}\n"
        f"メール受信日時: {received}\n"
        f"想定タイムゾーン: {TIMEZONE}\n\n"
        "ルール:\n"
        "- 本文に明確な日時の記載がある場合のみ found=true としてください。\n"
        "- 「明日」「来週月曜」などの相対表現はメール受信日時を基準に解決してください。\n"
        "- 日付のみで時刻の記載がない場合は all_day=true としてください。\n"
        "- 終了時刻が不明な場合は開始の1時間後にしてください。\n"
        "- 日時を特定できない場合は found=false とし、他のフィールドは空でかまいません。\n\n"
        f"件名: {subject}\n"
        f"本文:\n{body}"
    )

    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=2000,
        thinking={"type": "adaptive"},
        output_config={"format": {"type": "json_schema", "schema": EXTRACTION_SCHEMA}},
        messages=[{"role": "user", "content": prompt}],
    )
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


# --- Calendar ヘルパー --------------------------------------------------

def build_event_body(parsed: dict) -> dict:
    """抽出結果から Calendar API のイベント本文を構築する。"""
    summary = parsed.get("summary") or "(無題のイベント)"
    description = parsed.get("description", "")
    location = parsed.get("location", "")

    body: dict = {"summary": summary}
    if description:
        body["description"] = description
    if location:
        body["location"] = location

    if parsed.get("all_day"):
        start_date = parsed["start"][:10]
        end_raw = parsed.get("end") or parsed["start"]
        end_date = end_raw[:10]
        # 終日イベントの end.date は排他的なので、同日なら翌日にする
        if end_date <= start_date:
            end_date = (datetime.fromisoformat(start_date) + timedelta(days=1)).strftime(
                "%Y-%m-%d"
            )
        body["start"] = {"date": start_date}
        body["end"] = {"date": end_date}
    else:
        body["start"] = {"dateTime": parsed["start"], "timeZone": TIMEZONE}
        body["end"] = {"dateTime": parsed["end"], "timeZone": TIMEZONE}

    return body


# --- メイン -------------------------------------------------------------

def main() -> int:
    creds = build_credentials()
    gmail = build("gmail", "v1", credentials=creds, cache_discovery=False)
    calendar = build("calendar", "v3", credentials=creds, cache_discovery=False)
    anthropic_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    processed_label_id = ensure_label(gmail, PROCESSED_LABEL)
    failed_label_id = ensure_label(gmail, FAILED_LABEL)

    messages = search_messages(gmail)
    if not messages:
        print("対象のメールはありませんでした。")
        return 0

    print(f"{len(messages)} 件の対象メールを処理します。")
    created = 0

    for ref in messages:
        msg_id = ref["id"]
        try:
            msg = (
                gmail.users()
                .messages()
                .get(userId="me", id=msg_id, format="full")
                .execute()
            )
            payload = msg.get("payload", {})
            subject = get_header(payload, "Subject")
            received = get_header(payload, "Date")
            body = extract_body(payload)

            parsed = parse_event(anthropic_client, subject, received, body)

            if not parsed.get("found"):
                print(f"[skip] 日時を特定できませんでした: {subject!r}")
                gmail.users().messages().modify(
                    userId="me", id=msg_id, body={"addLabelIds": [failed_label_id]}
                ).execute()
                continue

            event_body = build_event_body(parsed)
            event = (
                calendar.events()
                .insert(calendarId=CALENDAR_ID, body=event_body)
                .execute()
            )
            print(f"[ok] イベント作成: {event.get('summary')} -> {event.get('htmlLink')}")

            gmail.users().messages().modify(
                userId="me", id=msg_id, body={"addLabelIds": [processed_label_id]}
            ).execute()
            created += 1

        except Exception as exc:  # noqa: BLE001 - 1 件の失敗で全体を止めない
            print(f"[error] メール {msg_id} の処理に失敗: {exc}", file=sys.stderr)

    print(f"完了: {created} 件のイベントを作成しました。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
