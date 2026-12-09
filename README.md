# 📰 Daily News → Notion

毎朝6時台(JST)に4ジャンルのニュースを自動収集し、Claudeで要約してNotionに投稿するツール。

## 必要なもの

| サービス | 取得先 | 用途 |
|---------|--------|------|
| NewsAPI Key | https://newsapi.org | ニュース収集 |
| Anthropic API Key | https://console.anthropic.com | Claude要約 |
| Notion Integration Token | https://www.notion.so/my-integrations | Notion投稿 |
| Notion 親ページID | 下記参照 | 投稿先ページ |

---

## セットアップ手順

### 1. Notion Integration の作成

1. https://www.notion.so/my-integrations にアクセス
2. 「新しいインテグレーション」を作成
3. **Internal Integration Token** をコピー
4. Daily Newsを置きたいNotionページを開き、右上「…」→「コネクト」でインテグレーションを追加

### 2. Notion 親ページIDの取得

NotionページのURLから取得：
```
https://www.notion.so/My-Page-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
                                ↑ この32文字がページID
```
ハイフン区切りで `xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx` の形式でも可。

### 3. GitHubリポジトリの作成

```bash
git init
git add .
git commit -m "Initial commit"
gh repo create daily-news-notion --private --push
```

### 4. GitHub Secrets の設定

リポジトリの **Settings → Secrets and variables → Actions** で以下を追加：

| Secret名 | 値 |
|----------|----|
| `NEWSAPI_KEY` | NewsAPIのAPIキー |
| `ANTHROPIC_API_KEY` | AnthropicのAPIキー |
| `NOTION_TOKEN` | Notion Integration Token |
| `NOTION_PARENT_ID` | NotionページID |

### 5. 動作確認

GitHubのActionsタブ → `Daily News → Notion` → `Run workflow` で手動実行してテスト。

---

## 配信の仕組み(DAYBREAK P1)

- NewsAPI(英語)と日本語RSSから、**直近72時間**の記事を集める
- URLを正規化して重複を除き、**前日以前に配信した記事は出さない**(`data/seen_urls.json`、14日保持)
- 新着0件のカテゴリは表示しない
- Notion に1日1ページ投稿し、`docs/news.json`(閲覧アプリ用)を出力
- Actions が `data/seen_urls.json`・`data/categories.json`・`docs/news.json` を毎朝コミットする
  → 手元で作業する前に `git pull` すること

## 閲覧アプリ(DAYBREAK P3)

`docs/` に置いた静的なWebアプリ(`index.html` / `app.js` / `style.css`)が `docs/news.json` を読んで表示する。
ビルド不要。Actions が毎朝 `docs/news.json` をコミットすると、GitHub Pages に自動で反映される。

- カテゴリのチップで各セクションへ移動、トップ記事+一覧+今日のトレンドを表示
- 今日の配信がまだのときは「前日の内容を表示しています」と表示
- ダークモード対応、右上のボタンで再読み込み(30分以上たって画面に戻ると自動で再読み込み)

**公開手順(1回だけ)**: リポジトリの Settings → Pages → Build and deployment で
Source を「Deploy from a branch」、Branch を `main` / `/docs` にして Save。
数分後に `https://hiroshinakayama50-panthar.github.io/daily-news-notion/` で開ける。
※ 非公開リポジトリで Pages を使うには GitHub Pro 以上が必要。Pages のサイト自体は誰でも見られる。

### ホーム画面に追加(DAYBREAK P4)

- **Android(Chrome)**: アプリを開き、右上「︙」→「ホーム画面に追加」または「アプリをインストール」
- **iPhone(Safari)**: 共有ボタン →「ホーム画面に追加」
- ホーム画面から開くとアドレスバーなしの全画面で起動する。オフラインでも前回読み込んだ内容を表示する
- アイコンの元データは `docs/icons/icon.svg`(角丸)と `icon-maskable.svg`(全面)。PNG はここから書き出したもの
- `docs/` の画面ファイル(HTML/CSS/JS)を変えたら `docs/sw.js` の `VERSION` を上げる(端末側の古いキャッシュを捨てるため)。`news.json` は毎回ネットから取るので不要

### アプリ内のカテゴリ設定(DAYBREAK P5)

右上の設定ボタン(スライダーのアイコン)から、カテゴリのオン/オフ・並べ替え・追加・編集・削除ができる。
**次回の配信から反映**される。Notion の設定DBを直接編集してもよい(アプリで「Notion から読み直す」を押すと表示が更新される)。

仕組み: アプリは Notion を直接呼べないので、GitHub の **「DAYBREAK Settings」ワークフロー**(`.github/workflows/settings.yml`)を起動する。
Actions が `settings_sync.py` で設定DBを更新し、全行(オフの行も含む)を `docs/settings.json` に書き出してコミットする。
アプリは `settings.json` の `last_request` を見て反映完了を確認する(30秒〜1分)。

**最初に1回だけ**:

1. GitHub で Fine-grained token を作る(https://github.com/settings/personal-access-tokens/new)
   - Repository access: **Only select repositories** → `daily-news-notion`
   - Permissions → Repository permissions → **Actions: Read and write**(他は不要)
2. アプリの設定画面の「GitHub との接続」に貼り付けて保存(その端末のブラウザにだけ保存される。期限が切れたら貼り直す)
3. 「Notion から読み込む」を押す(`docs/settings.json` が作られる)
   ※ Actions タブから「DAYBREAK Settings」を `Run workflow`(changes は空)で実行しても同じ

メモ:
- 削除は Notion のゴミ箱へ移動(30日以内なら Notion で復元できる)。一時的に止めるならオフにする
- トークンは github.io の同じドメインで動く自分の他のアプリからも読める点に注意(権限はこのリポジトリの Actions だけに絞る)
- 反映に失敗した項目は画面にエラーとして表示され、Actions の実行も失敗(赤)になる

手元で見る場合:

```bash
cd docs && python3 -m http.server 8000   # http://localhost:8000 を開く
```

### 配信完了の通知(DAYBREAK P7: Web Push)

毎朝の配信が終わると、登録した端末へ各カテゴリのトップ見出しを通知します。タップするとアプリが開き、最新を読み直します。

**最初に一度だけ(Mac で)**: 通知用の鍵(VAPID)を作って GitHub Secret に入れ、設定を書き出し直します。鍵はファイルに残りません。

```bash
cd ~/daily-news-notion
openssl ecparam -name prime256v1 -genkey -noout | openssl pkcs8 -topk8 -nocrypt | gh secret set VAPID_PRIVATE_KEY
gh workflow run settings.yml
```

**端末ごと**: ホーム画面の DAYBREAK → 設定(右上)→「通知」→「通知をオンにする」→ 許可。「テスト通知を送る」で届くか確認できます。

- iPhone は iOS 16.4 以降、ホーム画面に追加したアプリから開いたときだけ設定できます(Safari のタブからは不可)
- 購読情報は `data/push_subscriptions.json` に保存されます。送信には Secret の秘密鍵が必要なため、この情報だけでは通知は送れません
- 購読が切れた端末(アプリ削除など)は、次の配信時に自動で外れます
- 鍵を作り直すと全端末の購読が無効になります。その場合は各端末で「通知をオンにする」を押し直してください

### 読み上げ(DAYBREAK P8-A)

右上のヘッドホンボタンで、今日のニュースを端末の声で読み上げます。費用はかかりません。

- **ダイジェスト**(約4分): 各カテゴリのトップ+2件 / **すべて**(約8分): 全記事+カテゴリの傾向
- 前へ・次へ、速さ(1〜1.5倍)、声(端末に入っている日本語の声)を選べます。範囲・速さ・声は端末に保存されます
- 読んでいる記事は画面で黄色く光り、自動でスクロールします
- iPhone では画面を消したりアプリを切り替えたりすると止まります(戻ると続きから)。聞きながら画面を消したい場合は P8-B(毎朝の Podcast)で対応予定
- 画面を更新したときは、アプリに戻ったタイミングで新しい版に自動で切り替わります(読み上げ中は終わってから)
- 声の質を上げるには: iPhone の「設定 → アクセシビリティ → 読み上げコンテンツ → 声 → 日本語」で「Kyoko(拡張)」などをダウンロード

### 毎朝の Podcast(DAYBREAK P8-B)

毎朝の配信のあと、約4分のニュース番組を自動で作ります。台本は Claude Haiku 5.5、音声は OpenAI gpt-4o-mini-tts です。

**最初に一度だけ**: OpenAI の API キーを Secret に入れます(Mac で)。

```bash
cd ~/daily-news-notion
gh secret set OPENAI_API_KEY      # 聞かれたらキーを貼り付ける
gh workflow run podcast.yml       # 今日の分をすぐ作る(以降は毎朝自動)
```

- **アプリで聴く**: 一覧の上に「今日のPodcast」が出ます。`<audio>` で再生するので画面を消しても止まりません
- **Podcast アプリで聴く**: カードの「Podcastアプリで登録」から Apple Podcast に追加できます(フィード: `https://hiroshinakayama50-panthar.github.io/daily-news-notion/podcast/feed.xml`)。ディレクトリには載せない設定(`itunes:block`)です
- 音声は GitHub Release「podcast」に置き、最新14日分だけ残します(リポジトリの履歴を膨らませないため)
- 公開時に `pages.yml` が Release の音声を Pages の `podcast/audio/` に載せます。Release の URL は「ダウンロード用ファイル」として配信され、iPhone のアプリ内では再生できないためです
- **Pages の公開方法は「GitHub Actions」**です(Settings → Pages → Build and deployment → Source)。毎朝の配信・設定の保存・Podcast の各ワークフローの最後で `pages.yml` を呼んで公開します
- 声を変えるとき: リポジトリの Variables に `PODCAST_VOICE`(例: `nova`、`shimmer`)を設定
- 台本だけ試すとき: Actions →「DAYBREAK Podcast」→ mode を `script` にして実行(音声の費用はかかりません)
- `OPENAI_API_KEY` が未設定の日は何もしません。台本の作成に失敗した日は、決まった型の台本で作ります

## 手元での確認

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v   # ユニットテスト(キー不要)
python settings_sync.py                   # 設定DBを docs/settings.json に書き出すだけ(要 NOTION_TOKEN)
python news_fetcher.py --show-categories  # 使われるカテゴリ設定だけ表示
python news_fetcher.py --fetch-only       # 取得と選別の結果だけ表示(費用ゼロ)
python news_fetcher.py --dry-run          # 要約まで実行し news.dry-run.json に出力
                                          # (Notion投稿・seen更新なし、要 ANTHROPIC_API_KEY)
python news_fetcher.py --probe-feeds URL ...  # 追加したいRSSの直近72時間の新着件数を確認(費用ゼロ)
```

取得元を追加する前の確認は、Actions の「DAYBREAK Daily News」→ Run workflow で
**probe_feeds** に URL をスペース区切りで入れて実行してもよい(配信はしない)。

## カスタマイズ

### ジャンル・RSSの変更(DAYBREAK P2: Notion の設定DB)

カテゴリは Notion の **「DAYBREAK カテゴリ設定」** DB(DAYBREAK のプロジェクトページ内)で管理する。
コードの変更は不要で、**次回の配信から反映**される。

| 列 | 内容 |
|----|------|
| Label | カテゴリ名(Notion の見出し・アプリに表示) |
| Enabled | オンの行だけ配信(**最大8件**、超えた分は Order の大きいものから除外) |
| Order | 表示順(小さい順) |
| Key | 英小文字・数字の識別子(`tech` など)。一度決めたら変えない。空なら自動 |
| ページアイコン | カテゴリの絵文字(未設定なら 📰) |
| Color | Notion の callout 色 |
| Query | NewsAPI の検索語(英語)。空なら NewsAPI を使わず RSS のみ |
| Language | NewsAPI の言語 |
| Feeds | RSS/Atom の URL。1行に1つ |

- Query と Feeds の両方が空の行は使われない(ログに警告)
- カテゴリが増えても、1日に要約する記事は合計32件まで(4件→各8件、8件→各4件)。API費用は P1 と同程度
- 設定DBが読めないときは、前回読めた設定(`data/categories.json`)→ `news_fetcher.py` の `DEFAULT_TOPICS` の順に使う
- 全行を Enabled オフにするとその日は配信しない
- 反映前の確認: `python news_fetcher.py --show-categories`(要 `NOTION_TOKEN`)

**初回のみ**: 設定DBの右上「…」→「接続」から、ニュース投稿に使っている Notion インテグレーションを追加する
(追加するまでは内蔵の初期設定で動く)。

### 毎朝の配信(DAYBREAK P6: GAS から起動)

GitHub Actions の `schedule` は混雑時に数時間〜半日遅れる(2026年12月の実績で 01:49〜19:40 JST)。
そのため **Google Apps Script(GAS)の時間主導型トリガーから毎朝6時台に `workflow_dispatch` で起動**する。

```
GAS(毎日6〜7時) ──POST /dispatches──▶ daily_news.yml ──▶ Notion・docs/news.json
GitHub schedule(7:47・予備) ─────────▶ daily_news.yml ──▶ 今日の分が済んでいれば即終了
```

- 同じ日に何度起動されても、ワークフロー冒頭の「今日の配信済みチェック」(`docs/news.json` の `date` が今日なら終了)で要約は1回だけ
- やり直したいときは Actions の Run workflow で **force** をオンにする(Notion ページは重複作成しない)
- 起動に失敗すると GAS が自分宛てにメールする(トークン期限切れなど)

**初回の設定**

1. GitHub → Settings → Developer settings → Fine-grained tokens で新しいトークンを作る
   - Repository access: `daily-news-notion` のみ / Permissions: **Actions: Read and write**
   - 期限を決め、切れる前に作り直す(切れるとメールが届く)
2. [script.google.com](https://script.google.com) で新しいプロジェクトを作り、`gas/daybreak_trigger.gs` の中身を貼り付ける
3. プロジェクトの設定 → タイムゾーンを「(GMT+09:00) 東京」に、スクリプト プロパティに `GITHUB_TOKEN` を追加
4. `setupTrigger` を1回実行(権限を許可)→ `runDaybreak` を1回実行し、Actions に「起動元: gas」が出ることを確認

時刻を変えるときは `setupTrigger` の `atHour(6)` を変えて再実行する。

---

## Notionの出力例

```
📰 2026年06月20日のDaily News｜自動生成
─────────────────────────────────
## 🤖 テクノロジー・AI
1. トップニュース
   ...
2. その他のポイント
   - ...
3. 今日の注目ポイント
   ...
📎 元記事リンク（トグル）

## 💹 ビジネス・経済
...
```

---

## コスト目安

| サービス | 月額 |
|---------|------|
| Anthropic API(毎朝の要約: Sonnet 4.6・1日4回) | 約$3 |
| Anthropic API(Podcast の台本: Haiku 5.5・1日1回) | 約$0.04 |
| OpenAI API(Podcast の音声: gpt-4o-mini-tts・約4分/日) | 約$1.8 |
| GitHub Actions / Pages / Release | 無料(公開リポジトリ) |
| NewsAPI(Developer プラン) | 無料 |
| Notion・Google Apps Script・Web Push | 無料 |
| **合計** | **約$4.9** |
