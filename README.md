# llm-release-to-calendar

Gmail の受信箱を定期的に監視し、**特定の件名を持つメール**の本文を解析して、
**Google カレンダーのイベント**として自動登録します。

- 実行基盤: GitHub Actions の cron（既定 15 分ごと）。Claude のセッションが無くても動き続けます。
- 日時の決定: メール本文を **Claude (claude-opus-4-8)** が解析し、開始/終了日時を自動抽出します。
- 重複防止: 登録済みのメールには Gmail ラベルを付与し、次回以降スキップします。

## 仕組み

```
GitHub Actions (cron)
    └─ main.py
         1. Gmail を検索（対象件名 かつ 未処理ラベル）
         2. 本文を Claude に渡して日時・タイトルを抽出
         3. Google カレンダーにイベントを作成
         4. メールに「処理済み」ラベルを付与
```

## セットアップ

### 1. Google Cloud 側の準備

1. [Google Cloud Console](https://console.cloud.google.com/) でプロジェクトを作成（既存でも可）。
2. **Gmail API** と **Google Calendar API** を有効化。
3. 「APIとサービス > 認証情報」で **OAuth クライアント ID**（種類: **デスクトップ アプリ**）を作成。
4. クライアントの JSON をダウンロードし、このリポジトリの直下に `client_secret.json` として保存。
   - OAuth 同意画面が「テスト」状態の場合は、自分のアカウントを「テストユーザー」に追加してください。

### 2. リフレッシュトークンの取得（ローカルで一度だけ）

```bash
pip install -r requirements.txt
python get_refresh_token.py
```

ブラウザで認可すると、`GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` / `GOOGLE_REFRESH_TOKEN` が表示されます。

### 3. GitHub Secrets / Variables の登録

リポジトリの **Settings > Secrets and variables > Actions** で設定します。

**Secrets（機密情報）:**

| 名前 | 内容 |
| --- | --- |
| `GOOGLE_CLIENT_ID` | 手順 2 の出力 |
| `GOOGLE_CLIENT_SECRET` | 手順 2 の出力 |
| `GOOGLE_REFRESH_TOKEN` | 手順 2 の出力 |
| `ANTHROPIC_API_KEY` | [Anthropic Console](https://console.anthropic.com/) で発行した API キー |

**Variables（非機密の設定値）:**

| 名前 | 内容 | 既定値 |
| --- | --- | --- |
| `EMAIL_SUBJECT_QUERY` | **対象とするメールの件名（部分一致）** | （未設定なら件名で絞り込まない） |
| `CALENDAR_ID` | 登録先カレンダー ID | `primary` |
| `TIMEZONE` | イベントのタイムゾーン（IANA 名） | `Asia/Tokyo` |

> 件名はあとからいつでも `EMAIL_SUBJECT_QUERY` で変更できます。

### 4. 動作確認

**Actions** タブの `Mail to Calendar` ワークフローを開き、**Run workflow** で手動実行できます。
以降は cron で自動実行されます。

## 動作の調整

- **実行間隔**: `.github/workflows/poll.yml` の `cron` を編集（cron の最短間隔は 5 分）。
- **ラベル名**: 環境変数 `PROCESSED_LABEL` / `FAILED_LABEL` で変更可能。
- **モデル**: 環境変数 `CLAUDE_MODEL` で変更可能（既定 `claude-opus-4-8`）。
- **1 回の処理上限**: 環境変数 `MAX_MESSAGES`（既定 20）。

## ラベルの意味

| ラベル | 付与されるタイミング |
| --- | --- |
| `CalendarRegistered` | カレンダー登録に成功したメール |
| `CalendarParseFailed` | 本文から日時を特定できなかったメール（再処理されません） |

`CalendarParseFailed` が付いたメールを再度処理させたい場合は、Gmail でそのラベルを手動で外してください。

## ローカル実行

```bash
export GOOGLE_CLIENT_ID=... GOOGLE_CLIENT_SECRET=... GOOGLE_REFRESH_TOKEN=...
export ANTHROPIC_API_KEY=...
export EMAIL_SUBJECT_QUERY="リリースのお知らせ"
python main.py
```

## 注意事項

- `client_secret.json` やトークンは `.gitignore` 済みです。コミットしないでください。
- Gmail 検索は受信箱（`in:inbox`）かつ未処理ラベルのメールのみを対象にします。
