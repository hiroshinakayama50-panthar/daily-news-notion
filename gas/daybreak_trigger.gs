/**
 * DAYBREAK 毎朝の起動スクリプト(Google Apps Script)
 *
 * GitHub Actions の schedule は数時間〜半日遅れることがあるため、
 * GAS の時間主導型トリガー(毎日 6〜7時)から workflow_dispatch で起動する。
 * 同じ日に2回以上起動しても、ワークフロー側の「今日の配信済みチェック」で2回目以降はすぐ終わる。
 *
 * 初回の設定(README の「P6: 毎朝の配信(GAS)」も参照):
 *   1. プロジェクトの設定 → タイムゾーンを「(GMT+09:00) 東京」にする
 *   2. プロジェクトの設定 → スクリプト プロパティに GITHUB_TOKEN を追加
 *      (Fine-grained token / 対象リポジトリ daily-news-notion のみ / Actions: Read and write)
 *   3. エディタで setupTrigger を1回実行して権限を許可する
 *   4. runDaybreak を1回手動実行し、Actions に「起動元: gas」の実行が出ることを確認する
 */

const REPO = 'hiroshinakayama50-panthar/daily-news-notion';
const WORKFLOW_FILE = 'daily_news.yml';
const REF = 'main';
const MAX_ATTEMPTS = 3;

/** トリガーから毎朝呼ばれる本体 */
function runDaybreak() {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) {
    notifyFailure_('スクリプト プロパティに GITHUB_TOKEN がありません');
    return;
  }
  const url = `https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW_FILE}/dispatches`;
  const options = {
    method: 'post',
    contentType: 'application/json',
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
    },
    payload: JSON.stringify({ ref: REF, inputs: { caller: 'gas' } }),
    muteHttpExceptions: true,
  };

  let last = '';
  for (let i = 1; i <= MAX_ATTEMPTS; i++) {
    try {
      const res = UrlFetchApp.fetch(url, options);
      const code = res.getResponseCode();
      if (code === 204) {
        console.log(`DAYBREAK を起動しました(${i}回目)`);
        return;
      }
      last = `HTTP ${code}: ${res.getContentText().slice(0, 300)}`;
      // 401/403/404 はトークンや設定の問題なので、やり直しても直らない
      if (code === 401 || code === 403 || code === 404 || code === 422) break;
    } catch (e) {
      last = String(e);
    }
    Utilities.sleep(30 * 1000 * i);
  }
  notifyFailure_(last);
}

/** 毎日 6〜7時(GAS は1時間の幅のどこかで実行する)のトリガーを作り直す。初回に1回だけ実行する */
function setupTrigger() {
  ScriptApp.getProjectTriggers()
    .filter((t) => t.getHandlerFunction() === 'runDaybreak')
    .forEach((t) => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('runDaybreak')
    .timeBased()
    .everyDays(1)
    .atHour(6)
    .inTimezone('Asia/Tokyo')
    .create();
  console.log('毎日 6〜7時のトリガーを設定しました');
}

function notifyFailure_(detail) {
  const to = Session.getEffectiveUser().getEmail();
  console.error(`DAYBREAK の起動に失敗: ${detail}`);
  if (to) {
    MailApp.sendEmail(
      to,
      '[DAYBREAK] 毎朝の起動に失敗しました',
      `GitHub Actions を起動できませんでした。\n\n${detail}\n\n` +
        'トークンの期限切れの場合は、新しいトークンをスクリプト プロパティ GITHUB_TOKEN に入れ直してください。\n' +
        '今日の分は Actions の画面から手動実行するか、7:47 の予備実行を待ってください。'
    );
  }
}
