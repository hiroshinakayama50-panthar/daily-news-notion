// DAYBREAK 閲覧アプリ(P3)
// docs/news.json を読み、カテゴリごとに表示する。ビルド不要の素の JS。
(() => {
  "use strict";

  const NEWS_URL = "news.json";
  const WEEKDAYS = ["日", "月", "火", "水", "木", "金", "土"];
  const COLORS = ["blue", "green", "brown", "red", "orange", "yellow", "purple", "pink", "gray"];
  // 色が入っていない古い news.json 用(P2 以前の4カテゴリ)
  const LEGACY_COLORS = { tech: "blue", business: "green", outdoor: "brown", f1: "red" };
  const AUTO_REFRESH_MS = 30 * 60 * 1000; // 30分以上たって画面に戻ったら読み直す

  const $ = (id) => document.getElementById(id);
  let lastLoaded = 0;

  // ── 小さなユーティリティ ──────────────────
  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "style") node.setAttribute("style", v);
      else node.setAttribute(k, v);
    }
    for (const c of children.flat()) {
      if (c == null || c === "") continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }

  function safeUrl(url) {
    try {
      const u = new URL(url);
      return u.protocol === "http:" || u.protocol === "https:" ? u.href : null;
    } catch {
      return null;
    }
  }

  function jstToday() {
    // 端末のタイムゾーンに関係なく JST の日付(YYYY-MM-DD)
    return new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Tokyo" }).format(new Date());
  }

  function formatDateHeading(isoDate) {
    const [y, m, d] = isoDate.split("-").map(Number);
    const wd = WEEKDAYS[new Date(Date.UTC(y, m - 1, d)).getUTCDay()];
    return { main: `${m}月${d}日`, sub: `(${wd})` };
  }

  function formatTime(iso) {
    return new Intl.DateTimeFormat("ja-JP", {
      timeZone: "Asia/Tokyo", hour: "numeric", minute: "2-digit",
    }).format(new Date(iso));
  }

  function relativeTime(iso) {
    const diff = (Date.now() - new Date(iso).getTime()) / 60000;
    if (!isFinite(diff)) return "";
    if (diff < 1) return "たった今";
    if (diff < 60) return `${Math.floor(diff)}分前`;
    if (diff < 60 * 24) return `${Math.floor(diff / 60)}時間前`;
    return `${Math.floor(diff / 60 / 24)}日前`;
  }

  // 「ITmedia AI＋ 最新記事一覧」「Foo | Bar」などを短く
  function shortSource(source) {
    let s = String(source || "").trim();
    s = s.split(/\s*[|｜]\s*|\s+[-–—]\s+/)[0].trim();
    s = s.replace(/\s*(の)?(最新記事一覧|新着記事|最新ニュース|ニュース一覧)$/, "");
    if (s.length > 24) s = s.slice(0, 23) + "…";
    return s || "出典不明";
  }

  // ── 描画 ────────────────────────────────
  function renderHeader(data, fromCache) {
    const { main, sub } = formatDateHeading(data.date);
    const date = $("date");
    date.replaceChildren(main, el("small", {}, sub));
    const total = data.categories.reduce((n, c) => n + c.items.length, 0);
    $("meta").textContent =
      `${formatTime(data.generated_at)} 更新 · ${data.categories.length}カテゴリ · ${total}件`;

    const notice = $("notice");
    const today = jstToday();
    if (fromCache) {
      notice.textContent = "オフラインのため、前回読み込んだ内容を表示しています。";
      notice.hidden = false;
    } else if (data.date < today) {
      const { main: m } = formatDateHeading(data.date);
      notice.textContent = `今日の配信はまだ届いていません。${m}の内容を表示しています。`;
      notice.hidden = false;
    } else {
      notice.hidden = true;
    }
    document.title = `DAYBREAK · ${main}`;
  }

  function renderChips(categories) {
    const inner = el("div", { class: "chips-inner" },
      categories.map((c) =>
        el("a", { class: "chip", href: `#cat-${c.id}` },
          el("span", { "aria-hidden": "true" }, c.emoji || "📰"),
          c.label,
          el("span", { class: "count" }, c.items.length))));
    $("chips").replaceChildren(inner);
  }

  // say: 読み上げ(P8 radio.js)で今読んでいる記事を光らせるための目印
  function renderItem(it, say) {
    const href = safeUrl(it.url);
    const meta = el("div", { class: "item-meta" },
      el("span", {}, shortSource(it.source)),
      it.published_at ? el("time", { datetime: it.published_at }, relativeTime(it.published_at)) : null,
      it.lang === "en" ? el("span", { class: "badge", title: "英語の記事" }, "EN") : null);
    const body = [
      el("div", { class: "item-title" }, it.title),
      it.summary ? el("p", { class: "item-summary" }, it.summary) : null,
      meta,
    ];
    return el("li", { "data-say": say },
      href ? el("a", { class: "item", href, target: "_blank", rel: "noopener" }, body)
           : el("div", { class: "item" }, body));
  }

  function pickColor(c, index) {
    if (COLORS.includes(c.color)) return c.color;
    return LEGACY_COLORS[c.id] || COLORS[index % COLORS.length];
  }

  function renderCategory(c, index) {
    const color = pickColor(c, index);
    const topUrl = safeUrl(c.top && c.top.url);
    // トップに使った記事は一覧から外す(同じ記事が2回出ないように)
    const rest = c.items
      .map((it, i) => ({ it, say: `${c.id}:${i}` }))
      .filter(({ it }) => !topUrl || safeUrl(it.url) !== topUrl);

    const topBody = [
      el("span", { class: "top-label" }, "TOP"),
      el("h3", {}, c.top.title),
      c.top.body ? el("p", {}, c.top.body) : null,
    ];
    const top = topUrl
      ? el("a", { class: "top", href: topUrl, target: "_blank", rel: "noopener", "data-say": `${c.id}:top` }, topBody)
      : el("div", { class: "top", "data-say": `${c.id}:top` }, topBody);

    return el("section", {
        class: "category", id: `cat-${c.id}`,
        style: `--accent: var(--c-${color})`, "aria-labelledby": `h-${c.id}`,
      },
      el("div", { class: "cat-head" },
        el("span", { class: "emoji", "aria-hidden": "true" }, c.emoji || "📰"),
        el("h2", { id: `h-${c.id}` }, c.label),
        el("span", { class: "count" }, `${c.items.length}件`)),
      el("div", { class: "card" },
        top,
        rest.length ? el("ul", { class: "items" }, rest.map(({ it, say }) => renderItem(it, say))) : null,
        c.trend ? el("p", { class: "trend" }, el("strong", {}, "💡 "), c.trend) : null));
  }

  function renderEmpty(icon, message, withRetry) {
    $("chips").replaceChildren();
    $("main").replaceChildren(
      el("div", { class: "empty" },
        el("span", { class: "big", "aria-hidden": "true" }, icon),
        message,
        withRetry ? el("div", {}, el("button", { type: "button", id: "retry" }, "もう一度読み込む")) : null));
    const retry = $("retry");
    if (retry) retry.addEventListener("click", load);
  }

  function render(data, fromCache = false) {
    if (!data || !Array.isArray(data.categories) || !data.date) {
      throw new Error("news.json の形式が想定と違います");
    }
    renderHeader(data, fromCache);
    if (data.categories.length === 0) {
      renderEmpty("🌅", "この日は新着ニュースがありませんでした。", false);
      return;
    }
    renderChips(data.categories);
    $("main").replaceChildren(...data.categories.map((c, i) => renderCategory(c, i)));
    // P8: 読み上げ(radio.js)に今日のデータを渡す
    window.dispatchEvent(new CustomEvent("daybreak:news", { detail: data }));
  }

  // ── 読み込み ──────────────────────────────
  async function load() {
    const btn = $("refresh");
    btn.classList.add("spinning");
    btn.disabled = true;
    try {
      const resp = await fetch(`${NEWS_URL}?t=${Date.now()}`, { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      render(await resp.json(), resp.headers.get("x-daybreak-cache") === "1");
      lastLoaded = Date.now();
    } catch (err) {
      console.error(err);
      $("meta").textContent = "読み込みに失敗しました";
      $("notice").hidden = true;
      renderEmpty("⚠️", "ニュースを読み込めませんでした。通信状態を確認してください。", true);
    } finally {
      btn.classList.remove("spinning");
      btn.disabled = false;
    }
  }

  $("refresh").addEventListener("click", load);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && Date.now() - lastLoaded > AUTO_REFRESH_MS) load();
  });

  // テスト用に一部を公開(画面の動作には影響しない)
  window.DAYBREAK = { shortSource, formatDateHeading, relativeTime };

  load();

  // P4: ホーム画面から開いたときもオフラインで前回の内容を見られるようにする
  // (Service Worker は https か localhost でしか動かない。ブラウザ側で判定される)
  if ("serviceWorker" in navigator) {
    // 新しい版が届いたら自動で読み直す(ホーム画面のアプリは開き直しても古い画面のままになりやすいため)
    // - 最初の登録時(controller なし)は読み直さない
    // - 読み上げ中は止めないよう、終わってから画面に戻ったときに読み直す
    const hadController = !!navigator.serviceWorker.controller;
    let updateReady = false;
    const radioPlaying = () => !!(window.__daybreakRadio && window.__daybreakRadio.state.playing);
    const reloadIfIdle = () => {
      if (!updateReady || radioPlaying()) return;
      updateReady = false;
      location.reload();
    };
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (!hadController) return;
      updateReady = true;
      reloadIfIdle();
    });
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("sw.js").then((reg) => {
        // アプリに戻るたびに新しい版がないか確かめる(iPhone は戻っても読み込み直さない)
        document.addEventListener("visibilitychange", () => {
          if (document.visibilityState !== "visible") return;
          reloadIfIdle();
          reg.update().catch(() => {});
        });
      }).catch((err) => console.warn("SW 登録失敗", err));
    });
    // P7: 通知をタップしてアプリが前に出たら最新を読み直す
    navigator.serviceWorker.addEventListener("message", (e) => {
      if (e.data && e.data.type === "daybreak-refresh") load();
    });
  }
})();
