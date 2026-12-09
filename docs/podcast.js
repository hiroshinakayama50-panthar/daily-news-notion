// DAYBREAK Podcast(P8-B): 今日のエピソードをアプリ内で再生する
// - podcast/episodes.json(Actions が毎朝更新)を読み、今日の分があればカードを出す
// - 音声は GitHub Release に置いた MP3。<audio> で再生するので、画面を消しても続く
// - 「Podcastアプリで登録」でフィードを Apple Podcast などに追加できる
(() => {
  "use strict";

  const EPISODES_URL = "podcast/episodes.json";
  const ARTWORK = "podcast/artwork.png";
  const box = document.getElementById("podcast");
  if (!box) return;

  let current = null; // 表示中のエピソード
  let audio = null;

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

  function safeUrl(url) {
    try {
      const u = new URL(url, location.href);
      return u.protocol === "https:" ? u.href : null;
    } catch { return null; }
  }

  function minutes(sec) {
    const s = Math.round(Number(sec) || 0);
    return s ? `${Math.floor(s / 60)}分${String(s % 60).padStart(2, "0")}秒` : "";
  }

  // podcast:// で開くと Apple Podcast の登録画面になる(他の端末では URL をコピー)
  function feedLinks(feed) {
    const url = safeUrl(feed);
    if (!url) return null;
    const isApple = /iPhone|iPad|Macintosh/.test(navigator.userAgent);
    const copy = async (e) => {
      e.preventDefault();
      try {
        await navigator.clipboard.writeText(url);
        e.target.textContent = "コピーしました";
      } catch {
        prompt("Podcast アプリにこの URL を追加してください", url);
      }
    };
    return h("div", { class: "podcast-links" },
      isApple ? h("a", { href: url.replace(/^https:/, "podcast:") }, "Podcastアプリで登録") : null,
      h("a", { href: url, onclick: copy }, "フィードのURLをコピー"));
  }

  function setMediaSession(ep) {
    if (!("mediaSession" in navigator)) return;
    try {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: ep.title, artist: "DAYBREAK", album: "DAYBREAK Podcast",
        artwork: [{ src: new URL(ARTWORK, location.href).href, sizes: "1400x1400", type: "image/png" }],
      });
    } catch { /* 古いブラウザ */ }
  }

  function render(ep, feed) {
    const src = safeUrl(ep.url);
    if (!src) { box.hidden = true; return; }
    if (current && current.url === ep.url && audio) return; // 再生中の音声を作り直さない
    current = ep;
    audio = h("audio", { controls: true, preload: "none", src });
    audio.addEventListener("play", () => {
      setMediaSession(ep);
      window.dispatchEvent(new Event("daybreak:podcast-play")); // 読み上げ(radio.js)を止める
    });
    box.replaceChildren(
      h("div", { class: "podcast-head" },
        h("span", { class: "podcast-icon", "aria-hidden": "true" }, "🎧"),
        h("div", {},
          h("div", { class: "podcast-title" }, "今日のPodcast"),
          h("div", { class: "podcast-meta" }, [ep.title, minutes(ep.duration)].filter(Boolean).join(" · ")))),
      audio,
      h("details", { class: "podcast-script" },
        h("summary", {}, "台本を読む"),
        String(ep.script || "").split(/\n{2,}/).map((p) => h("p", {}, p))),
      feedLinks(feed));
    box.hidden = false;
  }

  async function refresh(newsDate) {
    try {
      const r = await fetch(`${EPISODES_URL}?t=${Date.now()}`, { cache: "no-store" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const data = await r.json();
      const ep = (data.episodes || []).find((e) => e.date === newsDate);
      if (ep) render(ep, data.feed);
      else if (!audio || audio.paused) { box.hidden = true; current = null; audio = null; }
    } catch {
      if (!audio) box.hidden = true; // まだ一度も作られていない、またはオフライン
    }
  }

  let newsDate = null;
  window.addEventListener("daybreak:news", (e) => { newsDate = e.detail && e.detail.date; refresh(newsDate); });
  // Podcast はニュースの数分後にできるので、まだ無ければアプリに戻ったときにもう一度確かめる
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && newsDate && !current) refresh(newsDate);
  });
  window.addEventListener("daybreak:radio-play", () => { if (audio && !audio.paused) audio.pause(); });
})();
