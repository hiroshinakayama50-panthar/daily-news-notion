#!/usr/bin/env bash
# P8-B: Podcast を作って、エピソード一覧とフィードをコミットする(daily_news.yml と podcast.yml から呼ぶ)
set -euo pipefail
command -v ffmpeg >/dev/null || { sudo apt-get update -qq && sudo apt-get install -y -qq ffmpeg; }
git config user.name  "github-actions[bot]"
git config user.email "41898283+github-actions[bot]@users.noreply.github.com"
git pull --rebase -q || true
python podcast.py "$@"
git add docs/podcast/episodes.json docs/podcast/feed.xml 2>/dev/null || true
if git diff --cached --quiet; then
  echo "フィードの変更なし"
  exit 0
fi
git commit -q -m "chore: podcast $(TZ=Asia/Tokyo date +%F)"
for i in 1 2 3; do git pull --rebase -q && git push -q && exit 0; sleep 5; done
echo "push に失敗しました" >&2
exit 1
