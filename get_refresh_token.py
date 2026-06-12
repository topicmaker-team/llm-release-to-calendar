"""ローカルで一度だけ実行して Google OAuth のリフレッシュトークンを取得するスクリプト。

事前準備:
  1. Google Cloud Console で OAuth クライアント（種類: デスクトップ アプリ）を作成
  2. ダウンロードした JSON を client_secret.json としてこのディレクトリに置く
  3. Gmail API と Google Calendar API を有効化

実行:
  pip install -r requirements.txt
  python get_refresh_token.py

ブラウザでの認可後、表示される GOOGLE_REFRESH_TOKEN / GOOGLE_CLIENT_ID /
GOOGLE_CLIENT_SECRET を GitHub Secrets に登録してください。
"""

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.events",
]


def main() -> None:
    flow = InstalledAppFlow.from_client_secrets_file("client_secret.json", SCOPES)
    # access_type=offline かつ prompt=consent でリフレッシュトークンを確実に得る
    creds = flow.run_local_server(
        port=0, access_type="offline", prompt="consent"
    )

    print("\n=== 以下を GitHub Secrets に登録してください ===\n")
    print(f"GOOGLE_CLIENT_ID={creds.client_id}")
    print(f"GOOGLE_CLIENT_SECRET={creds.client_secret}")
    print(f"GOOGLE_REFRESH_TOKEN={creds.refresh_token}")
    print()


if __name__ == "__main__":
    main()
