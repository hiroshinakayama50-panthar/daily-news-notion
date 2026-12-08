// DAYBREAK 設定画面(P5)
// - docs/settings.json(設定DBの全行)を表示し、オン/オフ・並べ替え・追加・編集・削除を行う
// - 保存すると GitHub の「DAYBREAK Settings」ワークフローを起動し、Actions が Notion の設定DBを更新する
// - 反映結果は settings.json の last_request で確認する(request_id が一致したら完了)
// - P7: 通知のオン/オフ・テスト送信も同じ流れ(Actions が data/push_subscriptions.json を更新)
(() => {
  "use strict";

  const OWNER = "hiroshinakayama50-panthar";
  const REPO = "daily-news-notion";
  const BRANCH = "main";
  const WORKFLOW = "settings.yml";
  const API = `https://api.github.com/repos/${OWNER}/${REPO}`;
  const ACTIONS_URL = `https://github.com/${OWNER}/${REPO}/actions/workflows/${WORKFLOW}`;
  const TOKEN_URL = "https://github.com/settings/personal-access-tokens/new";
  const TOKEN_KEY = "daybreak.githubToken";
  const PENDING_KEY = "daybreak.pendingRequest";
  const COLORS = ["blue", "green", "brown", "red", "orange", "yellow", "purple", "pink", "gray"];
  const COLOR_NAMES = { blue: "青", green: "緑", brown: "茶", red: "赤", orange: "橙", yellow: "黄", purple: "紫", pink: "桃", gray: "灰" };
  const POLL_MS = 5000;
  const POLL_TIMEOUT_MS = 4 * 60 * 1000;
  const PENDING_MAX_AGE_MS = 10 * 60 * 1000;

  const $ = (id) => document.getElementById(id);
  const root = $("settings");

  const state = {
    loaded: false,
    original: null,   // 最後に読んだ settings.json
    draft: [],        // 画面上で編集中の一覧(並び順 = 配信順)
    openId: null,     // 編集パネルを開いている行
    busy: false,      // 保存・読み直しの実行中
    status: null,     // { kind: "info" | "ok" | "error", text, detail?: string[], link?: bool }
    openedInApp: false,
    push: { checked: false, id: null }, // この端末の通知の購読(id は endpoint の SHA-256 先頭12桁)
  };

  // ── 小さなユーティリティ ──────────────────
  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "style") node.setAttribute("style", v);
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else if (v === true) node.setAttribute(k, "");
      else node.setAttribute(k, v);
    }
    for (const c of children.flat()) {
      if (c == null || c === "" || c === false) continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }

  // replaceChildren は null を "null" という文字にしてしまうので除いてから渡す
  function put(node, ...children) {
    node.replaceChildren(...children.flat().filter((c) => c != null && c !== false && c !== ""));
  }

  // localStorage は使えない環境(プライベートモード等)があるので必ず try で囲む
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); return true; } catch { return false; } },
    del(k) { try { localStorage.removeItem(k); } catch { /* 無視 */ } },
  };
  const getToken = () => (store.get(TOKEN_KEY) || "").trim();
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const newRequestId = () =>
    (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`);

  function firstGrapheme(s) {
    s = String(s || "").trim();
    if (!s) return "";
    if (typeof Intl !== "undefined" && Intl.Segmenter) {
      for (const { segment } of new Intl.Segmenter("ja", { granularity: "grapheme" }).segment(s)) return segment;
    }
    return Array.from(s)[0];
  }

  function splitFeeds(text) {
    return String(text || "").split(/[\s,、]+/).filter(Boolean);
  }
  const isUrl = (s) => /^https?:\/\/[^/\s]+/.test(s);

  function formatUpdated(iso) {
    try {
      return new Intl.DateTimeFormat("ja-JP", {
        timeZone: "Asia/Tokyo", month: "numeric", day: "numeric", hour: "numeric", minute: "2-digit",
      }).format(new Date(iso));
    } catch { return ""; }
  }

  // ── 編集データ ──────────────────────────────
  function toDraft(c) {
    return {
      id: c.id, isNew: false, key: c.key || "", label: c.label || "", emoji: c.emoji || "",
      enabled: !!c.enabled, query: c.query || "", feedsText: (c.feeds || []).join("\n"),
      language: c.language === "ja" ? "ja" : "en", color: COLORS.includes(c.color) ? c.color : "gray",
      url: c.url || "",
    };
  }

  function resetDraft() {
    state.draft = (state.original ? state.original.categories : []).map(toDraft);
    state.openId = null;
  }

  function fieldsOf(c, order) {
    return {
      label: c.label.trim(), enabled: c.enabled, order, emoji: c.emoji || "",
      query: c.query.trim(), feeds: splitFeeds(c.feedsText), language: c.language, color: c.color,
    };
  }

  function buildOps() {
    if (!state.original) return [];
    const ops = [];
    const kept = new Set(state.draft.filter((d) => !d.isNew).map((d) => d.id));
    for (const o of state.original.categories) {
      if (!kept.has(o.id)) ops.push({ op: "archive", id: o.id });
    }
    state.original.categories.forEach((o) => { o._draft = toDraft(o); });
    const byId = new Map(state.original.categories.map((o) => [o.id, o]));
    state.draft.forEach((d, i) => {
      const f = fieldsOf(d, i + 1);
      if (d.isNew) { ops.push({ op: "create", fields: f }); return; }
      const o = byId.get(d.id);
      const before = fieldsOf(o._draft, o.order);
      const changed = {};
      for (const k of Object.keys(f)) {
        if (JSON.stringify(f[k]) !== JSON.stringify(before[k])) changed[k] = f[k];
      }
      if (Object.keys(changed).length) ops.push({ op: "update", id: d.id, fields: changed });
    });
    return ops;
  }

  function problemsOf(d) {
    const p = [];
    if (!d.label.trim()) p.push("名前が空です");
    const feeds = splitFeeds(d.feedsText);
    if (!d.query.trim() && feeds.length === 0) p.push("検索語か RSS のどちらかが必要です");
    const bad = feeds.filter((f) => !isUrl(f));
    if (bad.length) p.push(`URL ではない RSS: ${bad.slice(0, 2).join(", ")}`);
    if (feeds.length > 10) p.push("RSS は10本までです");
    return p;
  }

  const maxEnabled = () => (state.original && state.original.max_enabled) || 8;
  const enabledCount = () => state.draft.filter((d) => d.enabled).length;

  // ── GitHub との通信 ──────────────────────────
  async function fetchSettings() {
    const token = getToken();
    try {
      const headers = { Accept: "application/vnd.github.raw+json" };
      if (token) headers.Authorization = `Bearer ${token}`;
      // Pages は反映に1〜2分かかるので、まず GitHub API で最新を読む
      const r = await fetch(`${API}/contents/docs/settings.json?ref=${BRANCH}&t=${Date.now()}`,
        { headers, cache: "no-store" });
      if (r.status === 404) return null;
      if (!r.ok) throw new Error(`GitHub ${r.status}`);
      return await r.json();
    } catch (err) {
      const r = await fetch(`settings.json?t=${Date.now()}`, { cache: "no-store" });
      if (r.status === 404) return null;
      if (!r.ok) throw err;
      return await r.json();
    }
  }

  async function dispatch(changes) {
    const token = getToken();
    if (!token) throw new Error("GitHub との接続が設定されていません。");
    let r;
    try {
      r = await fetch(`${API}/actions/workflows/${WORKFLOW}/dispatches`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: "application/vnd.github+json",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ ref: BRANCH, inputs: { changes: JSON.stringify(changes) } }),
      });
    } catch {
      throw new Error("GitHub に接続できませんでした。通信状態を確認してください。");
    }
    if (r.status === 204) return;
    if (r.status === 401) throw new Error("GitHub のトークンが無効か、期限が切れています。接続設定で貼り直してください。");
    if (r.status === 403 || r.status === 404) {
      throw new Error("トークンの権限が足りないか、ワークフローが見つかりません(Actions: Read and write が必要です)。");
    }
    throw new Error(`保存を開始できませんでした(GitHub ${r.status})。`);
  }

  async function waitForResult(requestId) {
    const start = Date.now();
    while (Date.now() - start < POLL_TIMEOUT_MS) {
      await sleep(POLL_MS);
      try {
        const s = await fetchSettings();
        if (s && s.last_request && s.last_request.id === requestId) return s;
      } catch { /* 一時的な失敗は次の周回で */ }
    }
    return null;
  }

  // 保存も「Notion から読み直す」も同じ流れ(ops が空なら読み直しだけ)
  // msg: { info, ok }(通知の操作など、カテゴリ以外の文言にしたいとき)
  async function run(ops, msg = {}) {
    const requestId = newRequestId();
    state.busy = true;
    state.status = {
      kind: "info",
      text: msg.info || (ops.length ? `${ops.length}件の変更を Notion に反映しています…(30秒〜1分ほど)` : "Notion から読み直しています…(30秒〜1分ほど)"),
    };
    render();
    try {
      await dispatch({ request_id: requestId, ops });
      store.set(PENDING_KEY, JSON.stringify({ id: requestId, at: Date.now(), count: ops.length, ok: msg.ok || null }));
      await finish(requestId, ops.length, msg.ok);
    } catch (err) {
      state.busy = false;
      state.status = { kind: "error", text: err.message };
      render();
    }
  }

  async function finish(requestId, count, okText) {
    const result = await waitForResult(requestId);
    store.del(PENDING_KEY);
    state.busy = false;
    if (!result) {
      state.status = {
        kind: "error",
        text: "反映の確認がタイムアウトしました。GitHub Actions の実行結果を確認してください。",
        link: true,
      };
      render();
      return;
    }
    state.original = result;
    resetDraft();
    const errors = (result.last_request && result.last_request.errors) || [];
    if (errors.length) {
      state.status = { kind: "error", text: "一部の変更を反映できませんでした。", detail: errors, link: true };
    } else if (okText) {
      state.status = { kind: "ok", text: okText };
    } else if (count) {
      state.status = { kind: "ok", text: "保存しました。次回の配信(毎朝6時台)から反映されます。" };
    } else {
      state.status = { kind: "ok", text: "Notion の最新の設定を読み込みました。" };
    }
    render();
  }

  // 保存中にアプリを閉じても、開き直したときに結果を待ち直す
  function resumePending() {
    let pending = null;
    try { pending = JSON.parse(store.get(PENDING_KEY) || "null"); } catch { /* 無視 */ }
    if (!pending || !pending.id || Date.now() - pending.at > PENDING_MAX_AGE_MS) {
      store.del(PENDING_KEY);
      return false;
    }
    state.busy = true;
    state.status = { kind: "info", text: "前回の保存の結果を確認しています…" };
    finish(pending.id, pending.count || 0, pending.ok || undefined);
    return true;
  }

  async function loadSettings() {
    state.status = null;
    render();
    try {
      state.original = await fetchSettings();
      resetDraft();
      state.loaded = true;
      resumePending();
      checkPush();
    } catch (err) {
      console.error(err);
      state.loaded = true;
      state.status = { kind: "error", text: "設定を読み込めませんでした。通信状態を確認してください。" };
    }
    render();
  }

  // ── 操作 ──────────────────────────────────
  function setStatus(kind, text) {
    state.status = { kind, text };
    renderStatus();
  }

  function toggleEnabled(d, on) {
    if (on && !d.enabled && enabledCount() >= maxEnabled()) {
      setStatus("error", `有効にできるのは${maxEnabled()}件までです。先にどれかをオフにしてください。`);
      render();
      return;
    }
    d.enabled = on;
    render();
  }

  function move(index, delta) {
    const j = index + delta;
    if (j < 0 || j >= state.draft.length) return;
    const [d] = state.draft.splice(index, 1);
    state.draft.splice(j, 0, d);
    render();
  }

  function addCategory() {
    const used = new Set(state.draft.map((d) => d.color));
    const d = {
      id: `new-${Date.now()}`, isNew: true, key: "", label: "", emoji: "📰",
      enabled: enabledCount() < maxEnabled(), query: "", feedsText: "", language: "en",
      color: COLORS.find((c) => !used.has(c)) || "gray", url: "",
    };
    state.draft.push(d);
    state.openId = d.id;
    render();
    const input = root.querySelector(`[data-id="${d.id}"] input[name="label"]`);
    if (input) input.focus();
  }

  function removeCategory(d) {
    const name = d.label.trim() || "このカテゴリ";
    if (!d.isNew && !confirm(`「${name}」を削除しますか?\n保存すると Notion のゴミ箱に移動します(30日以内なら Notion で復元できます)。\n一時的に止めたいだけなら、オフにする方がおすすめです。`)) return;
    state.draft = state.draft.filter((x) => x !== d);
    if (state.openId === d.id) state.openId = null;
    render();
  }

  function save() {
    const bad = state.draft.find((d) => problemsOf(d).length);
    if (bad) {
      state.openId = bad.id;
      setStatus("error", `「${bad.label.trim() || "新しいカテゴリ"}」: ${problemsOf(bad)[0]}`);
      render();
      return;
    }
    const ops = buildOps();
    if (ops.length) run(ops);
  }

  function discard() {
    resetDraft();
    state.status = null;
    render();
  }

  const isDirty = () => buildOps().length > 0;
  const canEdit = () => !state.busy && !!getToken();

  // ── 描画 ────────────────────────────────
  function renderStatus() {
    const box = root.querySelector(".set-live");
    if (!box) return;
    const s = state.status;
    if (!s) { box.hidden = true; put(box); return; }
    box.hidden = false;
    box.className = `set-status set-live ${s.kind}`;
    put(box,
      el("p", {}, s.kind === "info" ? el("span", { class: "spinner", "aria-hidden": "true" }) : null, s.text),
      s.detail && s.detail.length ? el("ul", {}, s.detail.map((t) => el("li", {}, t))) : null,
      s.link ? el("a", { href: ACTIONS_URL, target: "_blank", rel: "noopener" }, "GitHub Actions の実行結果を開く") : null);
  }

  function renderBar() {
    const bar = root.querySelector(".set-bar");
    if (!bar) return;
    const n = state.busy ? 0 : buildOps().length;
    bar.hidden = n === 0;
    const label = bar.querySelector(".set-bar-count");
    if (label) label.textContent = `未保存の変更 ${n}件`;
    const saveBtn = bar.querySelector(".primary");
    if (saveBtn) saveBtn.disabled = !getToken() || state.busy;
  }

  function subText(d) {
    const feeds = splitFeeds(d.feedsText).length;
    const parts = [];
    if (d.query.trim()) parts.push("NewsAPI");
    if (feeds) parts.push(`RSS ${feeds}本`);
    return parts.join(" · ") || "取得元なし";
  }

  function field(label, input, hint) {
    return el("label", { class: "set-field" }, el("span", { class: "set-field-label" }, label), input,
      hint ? el("span", { class: "set-hint" }, hint) : null);
  }

  function renderEditor(d) {
    const disabled = !canEdit();
    const onText = (key, transform) => (e) => {
      d[key] = transform ? transform(e.target.value) : e.target.value;
      if (key === "label") {
        const t = root.querySelector(`[data-id="${d.id}"] .set-name`);
        if (t) t.textContent = d.label.trim() || "新しいカテゴリ";
      }
      if (key === "emoji") {
        const t = root.querySelector(`[data-id="${d.id}"] .set-emoji`);
        if (t) t.textContent = d.emoji || "📰";
      }
      if (key === "query" || key === "feedsText") {
        const t = root.querySelector(`[data-id="${d.id}"] .set-sub`);
        if (t) t.textContent = subText(d);
      }
      renderBar();
    };

    const colorPicker = el("div", { class: "set-colors", role: "radiogroup", "aria-label": "色" },
      COLORS.map((c) => el("button", {
        type: "button", class: `swatch${d.color === c ? " on" : ""}`, role: "radio",
        "aria-checked": d.color === c ? "true" : "false", "aria-label": COLOR_NAMES[c],
        style: `--sw: var(--c-${c})`, disabled,
        onclick: () => { d.color = c; render(); },
      })));

    return el("div", { class: "set-editor" },
      el("div", { class: "set-row2" },
        field("絵文字", el("input", {
          name: "emoji", value: d.emoji, maxlength: "16", inputmode: "text", class: "emoji-input", disabled,
          onchange: (e) => { d.emoji = firstGrapheme(e.target.value); e.target.value = d.emoji; onText("emoji")({ target: e.target }); },
        })),
        field("名前", el("input", { name: "label", value: d.label, maxlength: "40", placeholder: "例: 将棋", disabled, oninput: onText("label") }))),
      field("RSS(1行に1つ)", el("textarea", {
        name: "feeds", rows: "3", placeholder: "https://example.jp/feed", spellcheck: "false",
        autocapitalize: "off", disabled, oninput: onText("feedsText"),
      }, d.feedsText), "日本語の記事は RSS から取ります。サイト名 + 「RSS」で検索すると URL が見つかります。"),
      field("NewsAPI の検索語(英語)", el("input", {
        name: "query", value: d.query, maxlength: "300", placeholder: "例: shogi OR chess", autocapitalize: "off",
        disabled, oninput: onText("query"),
      }), "空なら NewsAPI は使わず RSS だけで集めます。"),
      el("div", { class: "set-row2" },
        field("NewsAPI の言語", el("select", { name: "language", disabled, onchange: (e) => { d.language = e.target.value; renderBar(); } },
          el("option", { value: "en", selected: d.language === "en" }, "英語"),
          el("option", { value: "ja", selected: d.language === "ja" }, "日本語"))),
        el("div", { class: "set-field" }, el("span", { class: "set-field-label" }, "色"), colorPicker)),
      problemsOf(d).length ? el("p", { class: "set-problem" }, "⚠ ", problemsOf(d).join(" / ")) : null,
      el("div", { class: "set-editor-foot" },
        d.url ? el("a", { href: d.url, target: "_blank", rel: "noopener" }, "Notion で開く") : el("span"),
        el("button", { type: "button", class: "danger", disabled, onclick: () => removeCategory(d) }, "削除")));
  }

  function renderItem(d, i) {
    const open = state.openId === d.id;
    const editable = canEdit();
    return el("li", { class: `set-item${open ? " open" : ""}${d.enabled ? "" : " off"}`, "data-id": d.id, style: `--accent: var(--c-${d.color})` },
      el("div", { class: "set-main" },
        el("button", {
          type: "button", class: "set-title", "aria-expanded": open ? "true" : "false",
          onclick: () => { state.openId = open ? null : d.id; render(); },
        },
          el("span", { class: "set-emoji", "aria-hidden": "true" }, d.emoji || "📰"),
          el("span", { class: "set-text" },
            el("span", { class: "set-name" }, d.label.trim() || "新しいカテゴリ", d.isNew ? el("span", { class: "tag" }, "新規") : null),
            el("span", { class: "set-sub" }, subText(d)))),
        el("div", { class: "set-move" },
          el("button", { type: "button", "aria-label": "上へ", disabled: !editable || i === 0, onclick: () => move(i, -1) }, "▲"),
          el("button", { type: "button", "aria-label": "下へ", disabled: !editable || i === state.draft.length - 1, onclick: () => move(i, 1) }, "▼")),
        el("input", {
          type: "checkbox", role: "switch", class: "switch", checked: d.enabled, disabled: !editable,
          "aria-label": `${d.label || "カテゴリ"}を配信する`,
          onchange: (e) => toggleEnabled(d, e.target.checked),
        })),
      open ? renderEditor(d) : null);
  }

  // ── 通知(P7) ───────────────────────────────
  const pushSupported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const isIOS = () => /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const isStandalone = () => window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

  function deviceLabel() {
    const ua = navigator.userAgent;
    if (/iPad/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)) return "iPad";
    if (/iPhone/.test(ua)) return "iPhone";
    if (/Android/.test(ua)) return "Android";
    if (/Macintosh/.test(ua)) return "Mac";
    if (/Windows/.test(ua)) return "Windows";
    return "端末";
  }

  function b64urlToBytes(s) {
    const pad = "=".repeat((4 - (s.length % 4)) % 4);
    const bin = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(bin, (c) => c.charCodeAt(0));
  }

  async function subId(endpoint) {
    const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(endpoint));
    return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, "0")).join("").slice(0, 12);
  }

  async function currentSubscription() {
    if (!pushSupported()) return null;
    const reg = await navigator.serviceWorker.getRegistration();
    return reg ? reg.pushManager.getSubscription() : null;
  }

  async function checkPush() {
    try {
      const sub = await currentSubscription();
      state.push = { checked: true, id: sub ? await subId(sub.endpoint) : null };
    } catch {
      state.push = { checked: true, id: null };
    }
    if (!root.hidden) render();
  }

  async function pushOn(publicKey) {
    // 許可の確認は、ボタンを押した直後に呼ぶ必要がある(iPhone の決まり)
    let perm;
    try { perm = await Notification.requestPermission(); } catch { perm = "denied"; }
    if (perm !== "granted") {
      setStatus("error", perm === "denied"
        ? "通知が許可されていません。iPhone の「設定 → 通知 → DAYBREAK」で許可してから、もう一度押してください。"
        : "通知の許可がキャンセルされました。");
      return;
    }
    let sub;
    try {
      const reg = await navigator.serviceWorker.ready;
      const key = b64urlToBytes(publicKey);
      const old = await reg.pushManager.getSubscription();
      if (old) {
        // 鍵が変わっていたら作り直す(同じ鍵ならそのまま使う)
        const oldKey = old.options && old.options.applicationServerKey;
        const same = oldKey && new Uint8Array(oldKey).join() === key.join();
        if (!same) await old.unsubscribe();
        else sub = old;
      }
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
    } catch (err) {
      console.error(err);
      setStatus("error", "この端末で通知を登録できませんでした。ホーム画面の DAYBREAK から開いているか確認してください。");
      return;
    }
    state.push = { checked: true, id: await subId(sub.endpoint) };
    await run([{ op: "push_subscribe", subscription: sub.toJSON(), label: deviceLabel() }], {
      info: "通知の登録を保存しています…(30秒〜1分ほど)",
      ok: "通知をオンにしました。明日の朝から、配信が届いたらお知らせします。",
    });
  }

  async function pushTest(id) {
    await run([{ op: "push_test", id }], {
      info: "テスト通知を送っています…(30秒〜1分ほど)",
      ok: "テスト通知を送りました。届いていなければ、iPhone の通知設定(集中モードなど)を確認してください。",
    });
  }

  async function pushOff(id) {
    if (!confirm("この端末への通知をオフにしますか?")) return;
    await run([{ op: "push_unsubscribe", id }], {
      info: "通知をオフにしています…(30秒〜1分ほど)",
      ok: "この端末への通知をオフにしました。",
    });
    try { const sub = await currentSubscription(); if (sub) await sub.unsubscribe(); } catch { /* 無視 */ }
    state.push = { checked: true, id: null };
    render();
  }

  function renderPush() {
    const s = state.original;
    const info = (s && s.push) || null;
    const devices = (info && info.devices) || [];
    const token = getToken();
    const mine = state.push.id && devices.find((d) => d.id === state.push.id);
    let badge, body;

    if (!pushSupported() || (isIOS() && !isStandalone())) {
      badge = el("span", { class: "warn" }, "この画面では不可");
      body = el("p", { class: "set-hint" }, isIOS()
        ? "iPhone では、ホーム画面に追加した DAYBREAK のアイコンから開くと通知を設定できます(iOS 16.4 以降)。"
        : "このブラウザは Web 通知に対応していません。");
    } else if (!info || !info.public_key) {
      badge = el("span", { class: "warn" }, "準備中");
      body = el("p", { class: "set-hint" },
        "通知の鍵(VAPID_PRIVATE_KEY)がまだ設定されていません。設定後に「Notion から読み直す」を押すと使えるようになります。",
        info && info.problem ? ` (${info.problem})` : "");
    } else if (!state.push.checked) {
      badge = el("span", {}, "確認中");
      body = null;
    } else {
      const disabled = state.busy || !token;
      badge = el("span", { class: mine ? "ok" : "warn" }, mine ? "オン" : "オフ");
      body = el("div", {},
        el("p", { class: "set-hint" }, "毎朝の配信が届いたら、各カテゴリのトップ見出しを通知します。"),
        el("div", { class: "set-token" },
          mine
            ? [el("button", { type: "button", disabled, onclick: () => pushTest(mine.id) }, "テスト通知を送る"),
               el("button", { type: "button", class: "danger", disabled, onclick: () => pushOff(mine.id) }, "オフにする")]
            : el("button", { type: "button", class: "primary", disabled, onclick: () => pushOn(info.public_key) }, "通知をオンにする")),
        !token ? el("p", { class: "set-hint" }, "先に下の「GitHub との接続」を設定してください。") : null,
        devices.length ? el("p", { class: "set-hint" },
          `登録中の端末: ${devices.map((d) => `${d.label}${d.id === state.push.id ? "(この端末)" : ""}`).join("、")}`) : null);
    }
    return el("details", { class: "set-conn", open: !mine },
      el("summary", {}, "通知", badge), body);
  }

  function renderConnection() {
    const token = getToken();
    const input = el("input", {
      type: "password", name: "token", autocomplete: "off", spellcheck: "false", autocapitalize: "off",
      placeholder: token ? "設定済み(貼り直す場合のみ入力)" : "github_pat_…",
    });
    const msg = el("p", { class: "set-hint" });
    const saveToken = async () => {
      const v = input.value.trim();
      if (!v) return;
      msg.textContent = "確認中…";
      try {
        const r = await fetch(`${API}/actions/workflows/${WORKFLOW}`,
          { headers: { Authorization: `Bearer ${v}`, Accept: "application/vnd.github+json" }, cache: "no-store" });
        if (r.status === 401) { msg.textContent = "このトークンは使えません(無効または期限切れ)。"; return; }
        if (!r.ok && r.status !== 404) { msg.textContent = `確認できませんでした(GitHub ${r.status})。`; return; }
      } catch {
        msg.textContent = "GitHub に接続できませんでした。";
        return;
      }
      if (!store.set(TOKEN_KEY, v)) { msg.textContent = "この端末では保存できませんでした(プライベートモード等)。"; return; }
      input.value = "";
      setStatus("ok", "GitHub との接続を保存しました。");
      render();
    };
    return el("details", { class: "set-conn", open: !token },
      el("summary", {}, "GitHub との接続", el("span", { class: token ? "ok" : "warn" }, token ? "設定済み" : "未設定")),
      el("ol", {},
        el("li", {}, el("a", { href: TOKEN_URL, target: "_blank", rel: "noopener" }, "GitHub のトークン作成画面"), " を開く(Fine-grained token)"),
        el("li", {}, "Repository access: ", el("b", {}, "Only select repositories"), " → ", el("b", {}, REPO)),
        el("li", {}, "Permissions → Repository permissions → ", el("b", {}, "Actions: Read and write"), "(他は不要)"),
        el("li", {}, "発行されたトークンを下に貼り付けて保存")),
      el("p", { class: "set-hint" }, "トークンはこの端末のブラウザにだけ保存されます。期限が切れたら貼り直してください。"),
      el("div", { class: "set-token" }, input,
        el("button", { type: "button", onclick: saveToken }, "保存"),
        token ? el("button", {
          type: "button", class: "danger", onclick: () => {
            if (!confirm("この端末から GitHub のトークンを削除しますか?")) return;
            store.del(TOKEN_KEY); render();
          },
        }, "削除") : null),
      msg);
  }

  function render() {
    if (root.hidden) return;
    const s = state.original;
    const token = getToken();
    const head = el("div", { class: "set-head" },
      el("button", { type: "button", class: "set-back", onclick: closeSettings }, "‹ ニュース"),
      el("h1", {}, "カテゴリ設定"));

    if (!state.loaded) {
      put(root, head, el("div", { class: "skeleton", "aria-hidden": "true" }, el("div")));
      return;
    }

    const summary = el("p", { class: "set-summary" },
      s ? `有効 ${enabledCount()} / ${maxEnabled()} · ${formatUpdated(s.updated_at)} 時点の Notion の内容` : "");

    let body;
    if (!s) {
      body = el("div", { class: "empty" },
        el("span", { class: "big", "aria-hidden": "true" }, "🗂"),
        "設定がまだ書き出されていません。",
        token ? el("div", {}, el("button", { type: "button", disabled: state.busy, onclick: () => run([]) }, "Notion から読み込む"))
              : el("div", { class: "set-hint" }, "下の「GitHub との接続」を設定してから読み込んでください。"));
    } else {
      body = el("div", {},
        (s.warnings || []).length ? el("div", { class: "set-status error" },
          el("p", {}, "配信時の注意"), el("ul", {}, s.warnings.map((w) => el("li", {}, w)))) : null,
        el("ul", { class: "set-list" }, state.draft.map(renderItem)),
        el("button", { type: "button", class: "set-add", disabled: state.busy || !token, onclick: addCategory }, "+ カテゴリを追加"),
        el("p", { class: "set-hint center" }, "オンのカテゴリだけ、上から順に配信されます。変更は次回の配信から反映されます。"));
    }

    const tools = el("div", { class: "set-tools" },
      s && token ? el("button", { type: "button", disabled: state.busy, onclick: () => {
        if (isDirty() && !confirm("保存していない変更は破棄されます。読み直しますか?")) return;
        run([]);
      } }, "Notion から読み直す") : null,
      s && s.notion_db_url ? el("a", { href: s.notion_db_url, target: "_blank", rel: "noopener" }, "設定DBを Notion で開く") : null);

    const bar = el("div", { class: "set-bar", hidden: true },
      el("span", { class: "set-bar-count" }),
      el("button", { type: "button", onclick: discard }, "取り消す"),
      el("button", { type: "button", class: "primary", onclick: save }, "保存"));

    put(root, head,
      !token && s ? el("div", { class: "set-status info" }, el("p", {}, "表示のみのモードです。編集するには下の「GitHub との接続」を設定してください。")) : null,
      el("div", { class: "set-status set-live", hidden: true, role: "status", "aria-live": "polite" }),
      summary, body, tools, s ? renderPush() : null, renderConnection(), bar);
    renderStatus();
    renderBar();
  }

  // ── 画面の切り替え(#settings) ─────────────────
  function openSettings() {
    document.body.classList.add("view-settings");
    root.hidden = false;
    window.scrollTo(0, 0);
    if (!state.loaded && !state.busy) {
      render();
      loadSettings();
    } else {
      render();
    }
  }

  function hideSettings() {
    document.body.classList.remove("view-settings");
    root.hidden = true;
  }

  function closeSettings() {
    if (!state.busy && isDirty() && !confirm("保存していない変更があります。破棄して戻りますか?")) return;
    if (!state.busy && isDirty()) resetDraft();
    if (state.openedInApp) {
      history.back();
    } else {
      history.replaceState(null, "", location.pathname + location.search);
      hideSettings();
    }
  }

  function route() {
    if (location.hash === "#settings") openSettings();
    else hideSettings();
  }

  const gear = $("open-settings");
  if (gear) gear.addEventListener("click", () => { state.openedInApp = true; });
  window.addEventListener("hashchange", route);
  window.addEventListener("beforeunload", (e) => {
    if (!root.hidden && !state.busy && isDirty()) { e.preventDefault(); e.returnValue = ""; }
  });
  route();

  // テスト用に一部を公開
  window.DAYBREAK_SETTINGS = { splitFeeds, firstGrapheme, problemsOf, _state: state, _buildOps: buildOps };
})();
