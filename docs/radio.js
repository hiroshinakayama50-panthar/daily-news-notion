// DAYBREAK ラジオ(P8-A): 今日のニュースを端末の声で読み上げる
// - 端末の音声合成(Web Speech API)を使うので無料・通信なし
// - 1文ずつ読む(iPhone で長い文が途中で切れるのを防ぎ、一時停止・スキップも文単位で正確にする)
// - 「ダイジェスト」= 各カテゴリのトップ+2件、「すべて」= 全記事+傾向
// - 画面を消したりアプリを切り替えたりすると端末側で止まる。戻ったら続きから読む
(() => {
  "use strict";

  const synth = window.speechSynthesis;
  const PREFS_KEY = "daybreak.radio";
  const RATES = [1, 1.15, 1.3, 1.5, 0.85];
  const DIGEST_ITEMS = 2; // ダイジェストでトップ以外に読む件数
  const WEEKDAYS = ["日", "月", "火", "水", "木", "金", "土"];

  const store = {
    get() { try { return JSON.parse(localStorage.getItem(PREFS_KEY)) || {}; } catch { return {}; } },
    set(v) { try { localStorage.setItem(PREFS_KEY, JSON.stringify(v)); } catch { /* 保存できなくても動く */ } },
  };

  const state = {
    data: null,
    segments: [],     // [{ key, cat, title, sentences: [] }]
    seg: 0,           // 今のセグメント
    sent: 0,          // セグメント内の文
    playing: false,
    open: false,
    utter: null,      // 読み上げ中の発話(参照を持たないと onend が来ないブラウザがある)
    token: 0,         // 古い発話の onend を無視するための番号
    voices: [],
    prefs: Object.assign({ rate: 1, mode: "digest", voice: "" }, store.get()),
  };

  // ── 台本づくり ─────────────────────────────
  // 読み上げに向かない記号を整える(絵文字・URL・装飾記号)
  function speakable(text) {
    return String(text || "")
      .replace(/https?:\/\/\S+/g, "")
      .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}\u{200D}]/gu, "")
      .replace(/[|｜#＃*＊]/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  // 文に分ける。長すぎる文は読点で区切る(iPhone は長い発話を途中で落とすことがある)
  function sentences(text) {
    const out = [];
    for (const s of speakable(text).split(/(?<=[。！？!?])\s*/)) {
      if (!s) continue;
      if (s.length <= 120) { out.push(s); continue; }
      let buf = "";
      for (const part of s.split(/(?<=、)/)) {
        if ((buf + part).length > 120 && buf) { out.push(buf); buf = ""; }
        buf += part;
      }
      if (buf) out.push(buf);
    }
    return out;
  }

  const endWith = (s) => (/[。！？!?]$/.test(s) ? s : s + "。");

  function greeting() {
    const h = Number(new Intl.DateTimeFormat("en-US", { timeZone: "Asia/Tokyo", hour: "numeric", hourCycle: "h23" }).format(new Date()));
    return h < 11 ? "おはようございます" : h < 18 ? "こんにちは" : "こんばんは";
  }

  function topUrl(c) { return (c.top && c.top.url) || ""; }

  function buildSegments(data, mode) {
    const segs = [];
    const [y, m, d] = String(data.date).split("-").map(Number);
    const wd = WEEKDAYS[new Date(Date.UTC(y, m - 1, d)).getUTCDay()];
    const cats = (data.categories || []).filter((c) => (c.items || []).length || c.top);
    const total = cats.reduce((n, c) => n + (c.items || []).length, 0);
    const scope = mode === "all" ? `${total}件のニュースを、すべてお届けします` : "注目のニュースをダイジェストでお届けします";
    segs.push({ key: null, cat: null, title: "オープニング",
      sentences: sentences(`${greeting()}。${m}月${d}日、${wd}曜日のデイブレイクです。今日は${cats.length}つのカテゴリから、${scope}。`) });

    cats.forEach((c, ci) => {
      const label = speakable(c.label);
      const intro = ci === 0 ? `まずは、${label}です。` : `続いて、${label}です。`;
      if (c.top && c.top.title) {
        segs.push({ key: `${c.id}:top`, cat: c, title: c.top.title,
          sentences: sentences(`${intro}トップニュース。${endWith(c.top.title)}${c.top.body || ""}`) });
      }
      const rest = (c.items || [])
        .map((it, i) => ({ it, key: `${c.id}:${i}` }))
        .filter(({ it }) => !topUrl(c) || it.url !== topUrl(c));
      const picked = mode === "all" ? rest : rest.slice(0, DIGEST_ITEMS);
      picked.forEach(({ it, key }, i) => {
        const lead = !c.top && i === 0 ? intro : "";
        segs.push({ key, cat: c, title: it.title,
          sentences: sentences(`${lead}${endWith(it.title)}${it.summary || ""}`) });
      });
      if (mode === "all" && c.trend) {
        segs.push({ key: null, cat: c, title: `${label}の傾向`, sentences: sentences(`${label}の傾向です。${c.trend}`) });
      }
    });

    segs.push({ key: null, cat: null, title: "エンディング",
      sentences: sentences(mode === "all"
        ? "以上、今日のデイブレイクでした。いってらっしゃい。"
        : "以上、今日のダイジェストでした。ほかの記事は画面でどうぞ。いってらっしゃい。") });
    return segs.filter((s) => s.sentences.length);
  }

  // ── 声 ─────────────────────────────────────
  function loadVoices() {
    const all = synth.getVoices();
    state.voices = all.filter((v) => /^ja(-|_|$)/i.test(v.lang));
    if (state.open) render();
  }

  function pickVoice() {
    const { voices } = state;
    if (!voices.length) return null;
    const saved = voices.find((v) => v.voiceURI === state.prefs.voice);
    if (saved) return saved;
    // 拡張版・高品質の声があれば優先
    return voices.find((v) => /enhanced|premium|拡張|高品質|siri/i.test(v.name)) || voices.find((v) => v.localService) || voices[0];
  }

  // ── 再生 ───────────────────────────────────
  function speakCurrent() {
    const seg = state.segments[state.seg];
    if (!seg) { stop(true); return; }
    const text = seg.sentences[state.sent];
    if (text == null) { next(true); return; }
    const token = ++state.token;
    const u = new SpeechSynthesisUtterance(text);
    u.lang = "ja-JP";
    const v = pickVoice();
    if (v) u.voice = v;
    u.rate = state.prefs.rate;
    u.onend = () => {
      if (token !== state.token || !state.playing) return;
      state.sent += 1;
      if (state.sent >= seg.sentences.length) { state.seg += 1; state.sent = 0; highlight(true); }
      speakCurrent();
    };
    u.onerror = (e) => {
      if (token !== state.token) return;
      if (e.error === "interrupted" || e.error === "canceled") return;
      console.warn("読み上げエラー", e.error);
      state.playing = false;
      render();
    };
    state.utter = u;
    synth.speak(u);
  }

  function play() {
    if (!state.segments.length) return;
    window.dispatchEvent(new Event("daybreak:radio-play")); // Podcast を再生中なら止めてもらう
    if (state.seg >= state.segments.length) { state.seg = 0; state.sent = 0; }
    synth.cancel();
    state.playing = true;
    highlight(true);
    render();
    speakCurrent();
  }

  function pause() {
    state.playing = false;
    state.token += 1;
    synth.cancel(); // pause/resume は iPhone で不安定なので、止めて同じ文から読み直す
    render();
  }

  function jump(to) {
    state.seg = Math.max(0, Math.min(to, state.segments.length - 1));
    state.sent = 0;
    if (state.playing) { state.token += 1; synth.cancel(); highlight(true); render(); speakCurrent(); }
    else { highlight(true); render(); }
  }

  function next(auto) {
    if (state.seg >= state.segments.length - 1) { if (auto) stop(true); else jump(state.seg); return; }
    jump(state.seg + 1);
  }

  function prev() {
    // 文の途中なら頭から、頭なら前の記事へ
    jump(state.sent > 0 ? state.seg : state.seg - 1);
  }

  function stop(finished) {
    state.playing = false;
    state.token += 1;
    synth.cancel();
    if (finished) { state.seg = 0; state.sent = 0; }
    highlight(false);
    render();
  }

  function close() {
    stop(false);
    state.open = false;
    document.body.classList.remove("radio-open");
    render();
  }

  // 画面に戻ったとき、端末側で止められていたら続きから
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || !state.playing) return;
    setTimeout(() => {
      if (state.playing && !synth.speaking) { state.token += 1; synth.cancel(); speakCurrent(); }
    }, 400);
  });

  // ── 今読んでいる記事を光らせる ──────────────
  function highlight(on) {
    document.querySelectorAll(".speaking").forEach((n) => n.classList.remove("speaking"));
    if (!on) return;
    const seg = state.segments[state.seg];
    if (!seg || !seg.key) return;
    const node = document.querySelector(`[data-say="${CSS.escape(seg.key)}"]`);
    if (!node) return;
    node.classList.add("speaking");
    const settings = document.getElementById("settings");
    // 設定画面を開いているときはスクロールしない
    if (document.visibilityState === "visible" && (!settings || settings.hidden)) {
      node.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  // ── 画面 ───────────────────────────────────
  const $ = (id) => document.getElementById(id);

  function h(tag, attrs = {}, ...children) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else if (k === "class") n.className = v;
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) if (c != null && c !== "") n.append(c instanceof Node ? c : String(c));
    return n;
  }

  const ICONS = {
    play: "M8 5.5v13l11-6.5z",
    pause: "M7 5h3.5v14H7zM13.5 5H17v14h-3.5z",
    prev: "M6 5h2v14H6zM20 5.5v13L9.5 12z",
    next: "M16 5h2v14h-2zM4 5.5v13L14.5 12z",
    close: "M6 6l12 12M18 6L6 18",
  };
  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p.setAttribute("d", ICONS[name]);
    if (name === "close") { p.setAttribute("fill", "none"); p.setAttribute("stroke", "currentColor"); p.setAttribute("stroke-width", "2.2"); p.setAttribute("stroke-linecap", "round"); }
    else p.setAttribute("fill", "currentColor");
    svg.append(p);
    return svg;
  }

  function estimateMinutes() {
    const chars = state.segments.reduce((n, s) => n + s.sentences.join("").length, 0);
    return Math.max(1, Math.round(chars / (330 * state.prefs.rate)));
  }

  function savePrefs(patch) {
    Object.assign(state.prefs, patch);
    store.set(state.prefs);
  }

  function setMode(mode) {
    if (mode === state.prefs.mode) return;
    const key = state.segments[state.seg] && state.segments[state.seg].key;
    savePrefs({ mode });
    const wasPlaying = state.playing;
    stop(false);
    state.segments = buildSegments(state.data, mode);
    // 同じ記事があればそこから続ける
    const i = key ? state.segments.findIndex((s) => s.key === key) : -1;
    state.seg = i >= 0 ? i : 0;
    state.sent = 0;
    if (wasPlaying) play(); else render();
  }

  function cycleRate() {
    const i = RATES.indexOf(state.prefs.rate);
    savePrefs({ rate: RATES[(i + 1) % RATES.length] });
    if (state.playing) { state.token += 1; synth.cancel(); speakCurrent(); }
    render();
  }

  function render() {
    const btn = $("radio-open");
    if (btn) btn.disabled = !state.data;
    let bar = $("radio");
    if (!state.open) { if (bar) bar.hidden = true; return; }
    if (!bar) { bar = h("section", { id: "radio", class: "radio", "aria-label": "読み上げ" }); document.body.append(bar); }
    bar.hidden = false;

    const seg = state.segments[state.seg];
    const where = seg && seg.cat ? `${seg.cat.emoji || "📰"} ${seg.cat.label}` : "☀️ DAYBREAK";
    const pos = `${Math.min(state.seg + 1, state.segments.length)} / ${state.segments.length}`;
    const voices = state.voices;
    const current = pickVoice();

    bar.replaceChildren(
      h("div", { class: "radio-now" },
        h("div", { class: "radio-where" }, where, h("span", {}, pos)),
        h("div", { class: "radio-title" }, seg ? seg.title : "")),
      h("div", { class: "radio-controls" },
        h("button", { type: "button", class: "radio-btn", "aria-label": "前へ", onclick: prev }, icon("prev")),
        h("button", { type: "button", class: "radio-btn radio-main", "aria-label": state.playing ? "一時停止" : "再生",
          onclick: () => (state.playing ? pause() : play()) }, icon(state.playing ? "pause" : "play")),
        h("button", { type: "button", class: "radio-btn", "aria-label": "次へ", onclick: () => next(false) }, icon("next")),
        h("button", { type: "button", class: "radio-pill", "aria-label": "読む速さ", onclick: cycleRate }, `${state.prefs.rate}×`),
        h("button", { type: "button", class: "radio-btn radio-close", "aria-label": "閉じる", onclick: close }, icon("close"))),
      h("div", { class: "radio-opts" },
        h("div", { class: "radio-seg", role: "group", "aria-label": "読む範囲" },
          h("button", { type: "button", "aria-pressed": String(state.prefs.mode === "digest"), onclick: () => setMode("digest") }, "ダイジェスト"),
          h("button", { type: "button", "aria-pressed": String(state.prefs.mode === "all"), onclick: () => setMode("all") }, "すべて")),
        h("span", { class: "radio-len" }, `約${estimateMinutes()}分`),
        voices.length > 1
          ? h("select", { class: "radio-voice", "aria-label": "声",
              onchange: (e) => { savePrefs({ voice: e.target.value }); if (state.playing) { state.token += 1; synth.cancel(); speakCurrent(); } } },
              voices.map((v) => h("option", { value: v.voiceURI, selected: current && v.voiceURI === current.voiceURI }, v.name.replace(/\s*\(.*\)$/, ""))))
          : null),
      h("p", { class: "radio-note" }, "画面を消すと止まります。戻ると続きから読みます。"));
  }

  function openRadio() {
    if (!state.data) return;
    if (!state.segments.length) state.segments = buildSegments(state.data, state.prefs.mode);
    state.open = true;
    document.body.classList.add("radio-open");
    play(); // ボタンを押した直後に読み始める(iPhone は操作直後でないと声が出ない)
  }

  // ── 起動 ───────────────────────────────────
  function mountButton() {
    const actions = document.querySelector(".masthead .actions");
    if (!actions || $("radio-open")) return;
    const btn = h("button", { class: "refresh", id: "radio-open", type: "button", "aria-label": "読み上げ", disabled: true,
      onclick: () => (state.open ? (state.playing ? pause() : play()) : openRadio()) });
    btn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 14v-2a8 8 0 0 1 16 0v2" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><rect x="3" y="13" width="5" height="7" rx="2" fill="currentColor"/><rect x="16" y="13" width="5" height="7" rx="2" fill="currentColor"/></svg>';
    actions.prepend(btn);
  }

  if (!synth || typeof SpeechSynthesisUtterance === "undefined") return; // 非対応ブラウザではボタンを出さない
  mountButton();
  loadVoices();
  if ("onvoiceschanged" in synth) synth.addEventListener("voiceschanged", loadVoices);

  window.addEventListener("daybreak:news", (e) => {
    const changed = !state.data || state.data.generated_at !== e.detail.generated_at;
    state.data = e.detail;
    if (changed) {
      // 新しい配信が来たら台本を作り直す(読み上げ中なら止める)
      if (state.playing) stop(false);
      state.segments = buildSegments(state.data, state.prefs.mode);
      state.seg = 0;
      state.sent = 0;
    } else {
      highlight(state.open); // 再描画で光が消えるので付け直す
    }
    render();
  });

  // Podcast の再生が始まったら読み上げを止める
  window.addEventListener("daybreak:podcast-play", () => { if (state.playing) pause(); });

  // テスト用(本番の動作には使わない)
  window.__daybreakRadio = { buildSegments, sentences, speakable, state };
})();
