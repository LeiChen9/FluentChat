// 对话页：消息由服务端时间线驱动，手机只负责发送与渲染。
// 发送 = POST /messages（服务端排期），打开/可见时轮询 /conversation，
// 已读 = POST /seen；通话仍是浏览器直连 Gemini Live，只把转写回传服务端。
// 音频双向：AI 声音在浏览器直接播（24kHz PCM16），麦克风分片上行（16kHz PCM16）。

import { api, isBrowserOnline } from "./net.js?v=2";
import { loadContacts } from "./personas.js?v=20261218-01";
import { saveCall, fmtDur } from "./calls.js?v=20261218-01";
import { fmtRowTime } from "./time.js?v=1";

const WS_BASE =
  "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage." +
  "v1beta.GenerativeService.BidiGenerateContentConstrained";

const STICKER_VER = "2";
const MIC_RATE = 16000;
const OUT_RATE = 24000;

const STATUS_LABEL = { active: "在线", away: "离开", busy: "忙碌", offline: "离线" };
const callName = (t) => String(t || "")
  .replace(/^Class call/, "课堂通话").replace(/^Voice call/, "语音通话");

export function initChat({ show, back, openCall, openClass }) {
  const nameEl = document.getElementById("chat-name");
  const stateEl = document.getElementById("chat-state");
  const stateDot = document.getElementById("chat-dot");
  const avEl = document.getElementById("chat-av");
  const avImg = avEl.querySelector("img");
  const body = document.getElementById("chat-body");
  const bar = document.getElementById("chat-bar");
  const input = document.getElementById("chat-input");
  const sendBtn = document.getElementById("chat-send");
  const backBtn = document.getElementById("chat-back");
  const callBtn = document.getElementById("chat-call");
  const voiceBtn = document.getElementById("chat-voice");
  const stickerBtn = document.getElementById("chat-sticker");
  const stickerPanel = document.getElementById("sticker-panel");
  const stickerGrid = document.getElementById("sticker-grid");
  const holdBtn = document.getElementById("chat-hold");
  const recOverlay = document.getElementById("rec");
  const recTimeEl = document.getElementById("rec-time");
  const recHintEl = document.getElementById("rec-hint");
  const micNudge = document.getElementById("mic-nudge");
  const micEnable = document.getElementById("mic-enable");
  const micClose = document.getElementById("mic-close");

  const callBox = document.getElementById("call");
  const callAv = document.getElementById("call-av");
  const callAvImg = callAv.querySelector("img");
  const callNameEl = document.getElementById("call-name");
  const callState = document.getElementById("call-state");
  const callSaid = document.getElementById("call-said");
  const callTimerEl = document.getElementById("call-timer");
  const muteBtn = document.getElementById("call-mute");
  const callEnd = document.getElementById("call-end");

  let ws = null;
  let connectSeq = 0;
  let unit = null;
  let mode = "text";
  let voiceMode = false;
  let micGranted = false;

  let audioCtx = null;
  const tryResumeAudio = () => { if (audioCtx?.state === "suspended") audioCtx.resume().catch(() => {}); };
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") tryResumeAudio(); });
  document.addEventListener("pointerdown", tryResumeAudio, { passive: true });
  let stickerSet = null;
  let micStream = null;
  let micSrc = null;
  let micProc = null;
  let micSink = null;
  let micActive = false;
  let micReady = false;
  let playHead = 0;
  let liveSources = [];

  let pendingAi = "";
  let pendingMe = "";
  let typingEl = null;
  let lastId = 0;
  let oldestId = 0, noOlder = false, loadingOlder = false, olderBuf = null, scrollLock = true;
  let pollTimer = 0;
  let pollBusy = false;
  let pollFail = 0;
  let listTimer = 0, listBusy = false, listFail = 0, listQueued = false;
  let openSeq = 0;
  const pendingNodes = new Map(); // client_id -> 乐观气泡 node
  const drawnIds = new Set();     // 已上屏的服务端消息 id

  // 本机消息缓存：同设备秒开用。只存服务端确认过的消息，服务端永远权威。
  const CACHE_VER = "v1";
  const CACHE_MAX = 50;
  let currentUser = "";
  let unitCache = [];

  // 语音条录制：WebAudio 抓 PCM16@16k，前端拼 WAV 上传（避开 MediaRecorder 的
  // Safari/编码差异，Groq Whisper 对 WAV 最稳）。
  const REC_RATE = 16000;
  const REC_HINT = "松开发送 · 上滑取消";
  const REC_HINT_CANCEL = "松开取消";
  let recActive = false;
  let recStream = null;
  let recPcm = [];
  let recStart = 0;
  let recTimer = 0;
  let recCancel = false;
  let recHeld = false;
  let recStartY = 0;
  let recSrc = null, recProc = null, recSink = null;

  let people = [];
  const statusMap = new Map(); // unit -> active/away/busy/offline
  const rowOf = new Map();
  let lastStamp = null;
  const TIME_GAP = 5 * 60_000;

  const clip = (text) => (text.length > 48 ? text.slice(0, 48) + "…" : text);
  const JUNK = /(?:<no\s*speech>|<silence>|<pause>|\{\s*pause\s*\}|\{\s*beat\s*\}|\{\s*hesitate\s*\}|\{\s*long\s*pause\s*\})/gi;
  const clean = (text) => String(text).replace(JUNK, " ").replace(/\s+/g, " ").trim();

  // ── 列表 ─────────────────────────────────────────────────────────────
  function sortRows() {
    const list = document.getElementById("chat-list");
    const rows = [...rowOf.values()].sort((a, b) => (b.at || 0) - (a.at || 0));
    for (const row of rows) list.append(row.li);
  }

  const tabBadge = document.querySelector('.tab[data-view="chats"]')
    ?.appendChild(Object.assign(document.createElement("i"), { className: "tab__badge", hidden: true }));

  const browserOnline = () => isBrowserOnline();

  async function refresh() {
    if (!browserOnline() || document.visibilityState !== "visible") return false;
    if (listBusy) { listQueued = true; return false; }
    listBusy = true;
    clearTimeout(listTimer);
    listTimer = 0;
    let again = true, delay = 15000, ok = false;
    try {
      const { data } = await api("/conversations", { cache: "no-store", timeout: 10000, retries: 1 });
      if (!data || !Array.isArray(data.conversations)) throw new Error("会话数据格式不对");
      let total = 0;
      for (const c of data.conversations) {
        statusMap.set(c.unit, c.status);
        const row = rowOf.get(c.unit);
        if (!row) continue;
        row.dot.className = `dot dot--${c.status}`;
        const last = c.last;
        if (last) {
          const who = last.role === "me" ? "你：" : "";
          const shown = last.kind === "call" ? callName(last.text)
            : last.kind === "image" ? "[图片]"
            : last.kind === "sticker" ? "[表情]" : last.text;
          row.preview.textContent = last.kind === "voice" ? `${who}语音消息` : clip(who + shown);
          row.time.textContent = fmtRowTime(last.t);
          row.at = last.t;
        } else {
          row.preview.textContent = "";
          row.time.textContent = "";
          row.at = 0;
        }
        const n = unit?.id === c.unit ? 0 : (c.unread || 0);
        row.badge.hidden = !n;
        row.badge.textContent = n;
        total += n;
      }
      sortRows();
      if (tabBadge) { tabBadge.hidden = !total; tabBadge.textContent = total; }
      listFail = 0;
      ok = true;
    } catch (e) {
      if (e.status === 401) {
        again = false;
        listQueued = false;
        return false;
      }
      listFail += 1;
      delay = Math.min(60000, 15000 * 2 ** Math.min(listFail - 1, 2));
    } finally {
      listBusy = false;
      if (again) {
        if (listQueued) { listQueued = false; setTimeout(refresh, 0); }
        else listTimer = setTimeout(refresh, delay);
      }
    }
    return ok;
  }

  loadContacts().then((list) => {
    people = list;
    const chatList = document.getElementById("chat-list");
    for (const p of people) {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "row";
      btn.innerHTML =
        `<span class="row__avwrap"><img class="row__av" src="${p.avatar}" alt=""><i class="row__badge" hidden></i></span>` +
        `<span class="row__text"><b class="row__name">${p.name}<span class="dot"></span></b><i></i></span>` +
        `<span class="row__time"></span>`;
      btn.addEventListener("click", () => openChat(p));
      li.append(btn);
      chatList.append(li);
      rowOf.set(p.id, {
        li,
        preview: btn.querySelector(".row__text i"),
        time: btn.querySelector(".row__time"),
        dot: btn.querySelector(".row__name .dot"),
        badge: btn.querySelector(".row__badge"),
        at: 0,
      });
    }

    // Fiona's Class：她自己的服务号，和聊天行一样按最近活动时间排序；
    // 点进去后把 at 置为现在，它就会浮上去。没有未读、没有预览。
    let classAt = 0;
    try { classAt = Number(localStorage.getItem("fluentchat:classAt")) || 0; } catch {}
    const fiona = people.find((p) => p.id === "persona-Fiona");
    const classLi = document.createElement("li");
    const classBtn = document.createElement("button");
    classBtn.type = "button";
    classBtn.className = "row row--class";
    classBtn.innerHTML =
      `<span class="row__avwrap"><img class="row__av" src="${fiona?.avatar || "assets/contacts/Fiona/avatar.png"}" alt=""></span>` +
      `<span class="row__text"><b class="row__name">Fiona's Class<i class="row__tag">Class</i></b><i>English, one topic at a time</i></span>` +
      `<span class="row__time"></span>`;
    classBtn.addEventListener("click", () => {
      const now = Date.now();
      const row = rowOf.get("class");
      if (row) row.at = now;
      try { localStorage.setItem("fluentchat:classAt", String(now)); } catch {}
      sortRows();
      openClass?.();
    });
    classLi.append(classBtn);
    chatList.append(classLi);
    rowOf.set("class", { li: classLi, at: classAt });

    refresh();
  });

  // ── 小工具 ───────────────────────────────────────────────────────────
  function scrollDown(force) {
    const gap = body.scrollHeight - body.scrollTop - body.clientHeight;
    if (!force && gap > 160) return;
    body.scrollTo({ top: body.scrollHeight, behavior: "smooth" });
  }
  function setChatState(text, st) {
    stateEl.textContent = text;
    stateDot.className = `dot dot--${st || ""}`;
    stateDot.hidden = !st;
  }
  function setCallState(text) { callState.textContent = text; }
  // 电话键只在「有会话且不在通话中」时可点；通话结束必须恢复，别靠一次性的 ready。
  function syncCallBtn() { callBtn.disabled = !unit || mode !== "text"; }
  function showStatus() {
    if (unit && !typingEl) {
      const st = statusMap.get(unit.id);
      setChatState(STATUS_LABEL[st] || "", st);
    }
  }

  // 本地缓存：key 按账号隔离；只存 id 已确认的消息，按 id 只增不删。
  function cacheKey(unitId) {
    return `fluentchat:cache:${CACHE_VER}:${currentUser}:${unitId}`;
  }
  function loadCache(unitId) {
    if (!currentUser || !unitId) return [];
    try {
      const arr = JSON.parse(localStorage.getItem(cacheKey(unitId)) || "[]");
      return Array.isArray(arr) ? arr : [];
    } catch { return []; }
  }
  function saveCache(unitId) {
    if (!currentUser || !unitId) return;
    try { localStorage.setItem(cacheKey(unitId), JSON.stringify(unitCache.slice(-CACHE_MAX))); } catch {}
  }
  function remember(rows) {
    if (!unit || !currentUser || !rows?.length) return;
    const map = new Map(unitCache.map((m) => [m.id, m]));
    for (const m of rows) if (m && m.id && !m.hidden) map.set(m.id, m);
    unitCache = [...map.values()].sort((a, b) => a.id - b.id).slice(-CACHE_MAX);
    saveCache(unit.id);
  }
  // 换号/登出时清掉别的账号缓存，避免串数据。
  function setUser(u) {
    const next = u || "";
    if (next === currentUser) return;
    currentUser = next;
    try {
      const drop = [];
      for (let i = 0; i < localStorage.length; i++) {
        const k = localStorage.key(i);
        if (k && k.startsWith("fluentchat:cache:")
            && !k.startsWith(`fluentchat:cache:${CACHE_VER}:${next}:`)) drop.push(k);
      }
      for (const k of drop) localStorage.removeItem(k);
    } catch {}
  }

  // 微信式：点麦克风 → 输入栏整条换成「按住 说话」；点键盘切回文字
  function setVoiceMode(on) {
    if (recActive) return;
    voiceMode = on;
    bar.classList.toggle("is-voice", on);
    voiceBtn?.setAttribute("aria-pressed", on ? "true" : "false");
    if (holdBtn) holdBtn.hidden = !on;
    if (on) input.blur();
    else input.focus();
  }

  function showRec() {
    if (recOverlay) recOverlay.hidden = false;
    if (holdBtn) holdBtn.classList.add("is-recording");
    if (recTimeEl) recTimeEl.textContent = "0:00";
    if (recHintEl) recHintEl.textContent = REC_HINT;
  }
  function hideRec() {
    if (recOverlay) recOverlay.hidden = true;
    if (holdBtn) holdBtn.classList.remove("is-recording");
  }

  // 麦克风权限提醒：没在本会话成功拿到过 mic，就在 Chats 列表顶部挂一条。
  const MIC_HIDE = "fluentchat:micnudge:hide";
  function refreshMicNudge() {
    if (!micNudge) return;
    let dismissed = false;
    try { dismissed = sessionStorage.getItem(MIC_HIDE) === "1"; } catch {}
    micNudge.hidden = micGranted || dismissed;
  }
  async function primeMic() {
    if (!navigator.mediaDevices) { setChatState("麦克风不可用"); return; }
    try {
      const s = await navigator.mediaDevices.getUserMedia({ audio: true });
      s.getTracks().forEach((t) => t.stop());
      micGranted = true;
      refreshMicNudge();
    } catch {
      setChatState("麦克风被禁用 — 请在系统设置里开启");
    }
  }

  function maybeStamp(t) {
    if (t == null) return;
    if (lastStamp == null || t - lastStamp >= TIME_GAP
        || new Date(t).toDateString() !== new Date(lastStamp).toDateString()) {
      const cur = new Date(t), prev = new Date(lastStamp ?? t);
      const stamp = document.createElement("p");
      stamp.className = "msg msg--time";
      const fmt = lastStamp != null && cur.toDateString() === prev.toDateString()
        ? { hour: "2-digit", minute: "2-digit", hour12: false }
        : { month: "long", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false };
      stamp.textContent = cur.toLocaleString("zh-CN", fmt);
      addNode(stamp);
    }
    lastStamp = t;
  }

  function addNode(node) {
    if (olderBuf) olderBuf.push(node); else body.append(node);
    return node;
  }

  function mount(node) {
    addNode(node);
    if (!olderBuf) { if (typingEl) body.append(typingEl); scrollDown(true); }
    return node;
  }

  function addBubble(who, text, t, opts = {}) {
    if (t === undefined) t = Date.now();
    maybeStamp(t);
    const node = document.createElement("p");
    node.className = `msg msg--${who}`;
    node.textContent = text;
    if (opts.id) node.dataset.id = opts.id;
    if (opts.clientId) node.dataset.clientId = opts.clientId;
    return mount(node);
  }

  function addSticker(who, id, t, opts = {}) {
    if (t === undefined) t = Date.now();
    maybeStamp(t);
    const node = document.createElement("div");
    node.className = `msg msg--${who} msg--sticker`;
    const img = document.createElement("img");
    img.src = `/media/sticker_${encodeURIComponent(id)}?v=${STICKER_VER}`;
    img.alt = id;
    img.loading = "lazy";
    node.append(img);
    if (opts.id) node.dataset.id = opts.id;
    if (opts.clientId) node.dataset.clientId = opts.clientId;
    return mount(node);
  }

  function addVoice(m) {
    maybeStamp(m.t);
    const node = document.createElement("div");
    node.className = `msg msg--${m.role === "me" ? "me" : "ai"} msg--voice`;
    node.innerHTML = `
      <div class="voice__row">
        <span class="voice__play"></span>
        <span class="voice__wave"></span>
        <span class="voice__dur">${fmtDur(m.dur || 0)}</span>
      </div>
      <p class="voice__text"></p>`;
    const textEl = node.querySelector(".voice__text");
    textEl.textContent = m.text || "没听清这条语音";
    bindVoice(node, m);
    return mount(node);
  }

  function addImage(m) {
    maybeStamp(m.t);
    const node = document.createElement("div");
    node.className = `msg msg--${m.role === "me" ? "me" : "ai"} msg--image`;
    const img = document.createElement("img");
    img.src = `/media/${encodeURIComponent(m.text)}`;
    img.alt = "";
    img.loading = "lazy";
    img.addEventListener("error", () => node.classList.add("is-broken"));
    node.append(img);
    if (m.id) node.dataset.id = m.id;
    return mount(node);
  }

  // 短按播放/暂停；长按 0.5s 展开或收起转写（转写已随消息存好，不用再请求）
  function bindVoice(node, m) {
    const unitId = unit?.id;
    const textEl = node.querySelector(".voice__text");
    let longTimer = 0, long = false, startY = 0;
    const toggleText = () => {
      textEl.hidden = !textEl.hidden;
    };
    const play = () => {
      let audio = node._audio;
      if (!audio) {
        audio = new Audio(`/voice?unit=${encodeURIComponent(unitId)}&client_id=${encodeURIComponent(m.client_id)}`);
        audio.preload = "auto";
        audio.addEventListener("ended", () => node.classList.remove("is-playing"));
        node._audio = audio;
      }
      if (audio.paused) {
        audio.currentTime = 0;
        audio.play().catch(() => setChatState("无法播放语音"));
      } else {
        audio.pause();
      }
      node.classList.toggle("is-playing", !audio.paused);
    };
    node.addEventListener("pointerdown", (e) => {
      long = false; startY = e.clientY;
      longTimer = setTimeout(() => { long = true; toggleText(); }, 500);
    });
    node.addEventListener("pointermove", (e) => {
      if (Math.abs(e.clientY - startY) > 10) clearTimeout(longTimer);
    });
    node.addEventListener("pointerup", () => {
      clearTimeout(longTimer);
      if (!long) play();
    });
    node.addEventListener("pointercancel", () => clearTimeout(longTimer));
    node.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  function showTyping() {
    if (typingEl) return;
    typingEl = document.createElement("p");
    typingEl.className = "msg msg--ai msg--typing";
    typingEl.innerHTML = "<i></i><i></i><i></i>";
    body.append(typingEl);
    scrollDown(true);
  }
  function hideTyping() {
    if (!typingEl) return;
    typingEl.remove();
    typingEl = null;
  }

  function render(m) {
    if (m.hidden) return;
    // 服务端会重发同一条（乐观气泡的 ack 与它自己的回声撞在一起），画过一次就不再画。
    if (drawnIds.has(m.id)) return;
    drawnIds.add(m.id);
    if (m.kind === "call") { addCallLine({ id: m.client_id, text: m.text }); return; }
    if (m.kind === "review") { addReviewCard(m.text); return; }
    if (m.kind === "voice") { addVoice(m); return; }
    if (m.kind === "image") { addImage(m); return; }
    if (m.kind === "sticker") {
      if (m.client_id && pendingNodes.has(m.client_id)) { settle(m.client_id, m.id); return; }
      addSticker(m.role === "me" ? "me" : "ai", m.text, m.t, { id: m.id });
      return;
    }
    if (m.client_id && pendingNodes.has(m.client_id)) { settle(m.client_id, m.id); return; }
    addBubble(m.role === "me" ? "me" : "ai", m.text, m.t, { id: m.id });
  }

  // 乐观气泡对账：服务端 id 回来（ack 或回声），把气泡钉上 id 并摘出 pending。
  function settle(clientId, id) {
    const node = pendingNodes.get(clientId);
    if (!node) return;
    if (id) node.dataset.id = id;
    pendingNodes.delete(clientId);
  }

  function updateHeader(data) {
    statusMap.set(data.unit, data.status);
    if (recActive || recHeld) return;
    if (data.typing) { showTyping(); setChatState("正在输入…"); }
    else { hideTyping(); setChatState(STATUS_LABEL[data.status] || "", data.status); }
  }

  let lastSeenSent = 0;
  function seen(seq) {
    if (!unit || !seq || seq <= lastSeenSent) return;
    lastSeenSent = seq;
    api("/seen", { method: "POST", body: { unit: unit.id, seq }, timeout: 8000 }).catch(() => {});
    const row = rowOf.get(unit.id);
    if (row) { row.badge.hidden = true; row.badge.textContent = 0; }
  }

  // ── 轮询当前对话 ─────────────────────────────────────────────────────
  function stopPoll() {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = 0;
  }
  function startPoll() {
    stopPoll();
    pollFail = 0;
    if (!unit) return;
    poll();
  }
  async function poll() {
    if (!unit || pollBusy) return;
    if (!browserOnline() || document.visibilityState !== "visible") return;
    const u = unit, seq = openSeq;
    pollBusy = true;
    let again = true;
    try {
      const { data } = await api(
        `/conversation?unit=${encodeURIComponent(u.id)}&after=${lastId}`,
        { cache: "no-store", timeout: 10000, retries: 1 },
      );
      if (seq !== openSeq) return;
      if (!data || typeof data !== "object") throw new Error("会话数据格式不对");
      if (data.messages?.length) {
        hideTyping();
        for (const m of data.messages) {
          if (m.id > lastId) lastId = m.id;
          render(m);
        }
        remember(data.messages);
        scrollDown();
      }
      updateHeader(data);
      if (data.messages?.length) seen(lastId);
      pollFail = 0;
    } catch (e) {
      if (e.status === 401) { again = false; return; }
      if (seq !== openSeq || !unit) return;
      pollFail += 1;
      setChatState(e.offline ? "连接中断，重试中…" : (e.message || "同步失败，重试中…"));
    } finally {
      pollBusy = false;
      if (again && unit && seq === openSeq && browserOnline()
          && document.visibilityState === "visible") {
        const delay = pollFail
          ? Math.min(30000, 1500 * 2 ** Math.min(pollFail - 1, 5))
          : 1500;
        clearTimeout(pollTimer);
        pollTimer = setTimeout(poll, delay);
      }
    }
  }

  // ── 打开 / 关闭 ──────────────────────────────────────────────────────
  // 普通打开：先用本机缓存秒出历史，再拉服务端按 id 合并（服务端权威）。
  // 通知打开（networkFirst）：不铺旧缓存，等这一次拉取回来再画，保证通知那条一定在。
  async function openChat(u, opts = {}) {
    if (unit === u) { show?.(); if (opts.networkFirst) poll(); return; }
    teardown();
    if (voiceMode) setVoiceMode(false); // 草稿与语音模式跟着会话走，别串到下一个人
    input.value = "";
    fitInput();
    sendBtn.disabled = true;
    const seq = ++openSeq;
    unit = u;
    lastId = 0;
    lastSeenSent = 0;
    pendingNodes.clear();
    oldestId = 0; noOlder = false; loadingOlder = false; scrollLock = true;
    unitCache = opts.networkFirst ? [] : loadCache(u.id);

    avImg.src = u.avatar;
    avImg.style.removeProperty("--fx");
    avEl.style.removeProperty("--av");
    callAvImg.src = u.avatar;
    callAvImg.style.removeProperty("--fx");
    callAv.style.removeProperty("--av");
    nameEl.textContent = u.name;
    callSaid.textContent = "";
    const st0 = opts.networkFirst ? "" : statusMap.get(u.id);
    setChatState(opts.networkFirst ? "…" : (st0 ? STATUS_LABEL[st0] : "…"), st0);
    syncCallBtn();

    if (unitCache.length) {
      for (const m of unitCache) render(m);
      lastId = unitCache[unitCache.length - 1].id || 0;
      oldestId = unitCache[0].id || 0;
      show?.();
      scrollDown(true);
    }

    try {
      const { data } = await api(
        `/conversation?unit=${encodeURIComponent(u.id)}&limit=50`,
        { cache: "no-store", timeout: 12000, retries: 1 },
      );
      if (seq !== openSeq || !unit) return;
      if (!data || !Array.isArray(data.messages)) throw new Error("会话数据格式不对");
      const rows = data.messages;
      if (!rows.length && unitCache.length) {
        unitCache = [];
        body.innerHTML = "";
        lastId = 0;
        oldestId = 0;
        lastStamp = null;
        drawnIds.clear();
        pendingNodes.clear();
        try { localStorage.removeItem(cacheKey(u.id)); } catch {}
      } else {
        for (const m of rows) render(m);
        remember(rows);
        if ((data.cursor || 0) > lastId) lastId = data.cursor;
        if (rows[0]?.id) oldestId = rows[0].id;
        noOlder = rows.length < 50;
        if (document.visibilityState === "visible" && lastId) seen(lastId);
      }
      updateHeader(data);
    } catch (e) {
      if (e.status === 401) return;
      if (seq === openSeq && unit) {
        setChatState(unitCache.length ? "连接中断，显示缓存" : "连接中断，重试中…");
      }
    }
    if (seq !== openSeq || !unit) return;
    show?.();
    scrollDown(true);
    refreshMicNudge();
    startPoll();
    setTimeout(() => { scrollLock = false; }, 600);
  }

  async function loadOlder() {
    if (!unit || loadingOlder || noOlder || !oldestId) return;
    loadingOlder = true;
    const seq = openSeq;
    const keepStamp = lastStamp;
    try {
      const { data } = await api(
        `/conversation?unit=${encodeURIComponent(unit.id)}&before=${oldestId}&limit=50`,
        { cache: "no-store", timeout: 12000, retries: 1 },
      );
      if (seq !== openSeq || !data || !Array.isArray(data.messages)) return;
      const rows = data.messages;
      if (rows.length < 50) noOlder = true;
      if (!rows.length) return;
      const h = body.scrollHeight;
      lastStamp = null;
      olderBuf = [];
      for (const m of rows) render(m);
      for (const n of olderBuf) body.insertBefore(n, body.firstChild);
      olderBuf = null;
      lastStamp = keepStamp;
      oldestId = rows[0].id || oldestId;
      remember(rows);
      body.scrollTop += body.scrollHeight - h;
    } catch (e) {
      if (e.status !== 401 && unit) setChatState("更早的消息加载失败");
    } finally { olderBuf = null; lastStamp = keepStamp; loadingOlder = false; }
  }

  function teardown() {
    if (recActive) stopVoice(true);
    openSeq++;
    connectSeq++;
    if (callRec) { flushPending(); finalizeCall(); }
    stopPoll();
    stopMic();
    stopPlayback();
    stopRingback();
    clearConnectTimeout();
    callBox.hidden = true;
    callSaid.textContent = "";
    if (ws) { try { ws.close(); } catch {} }
    ws = null;
    playHead = 0;
    unit = null;
    mode = "text";
    closeStickerPanel();
    pendingAi = "";
    pendingMe = "";
    hideTyping();
    pendingNodes.clear();
    drawnIds.clear();
    unitCache = [];
    lastId = 0;
    oldestId = 0; noOlder = false; loadingOlder = false; olderBuf = null;
    lastSeenSent = 0;
    lastStamp = null;
    callBox.hidden = true;
    callSaid.textContent = "";
    for (const n of body.querySelectorAll(".msg, .review")) n.remove();
    syncCallBtn();
  }

  // ── 发送 ─────────────────────────────────────────────────────────────
  async function sendMessage(text) {
    const u = unit;
    if (!u) return;
    const clientId = crypto.randomUUID();
    const node = addBubble("me", text, Date.now(), { clientId });
    pendingNodes.set(clientId, node);
    try {
      await postMessage(u, text, clientId, node);
      window.dispatchEvent(new CustomEvent("fc:sent"));
    } catch (e) {
      if (e.status === 401) return;
      node.classList.add("msg--fail");
      setChatState(e.message || "发送失败");
    }
  }

  function closeStickerPanel() {
    if (!stickerPanel) return;
    stickerPanel.hidden = true;
    stickerBtn?.setAttribute("aria-expanded", "false");
    stickerBtn?.classList.remove("is-open");
  }

  async function toggleStickerPanel() {
    if (!stickerPanel) return;
    if (!stickerPanel.hidden) { closeStickerPanel(); return; }
    try {
      if (!stickerSet) {
        const { data } = await api("/stickers", { timeout: 10000, retries: 1 });
        if (!Array.isArray(data?.stickers)) throw new Error("表情数据格式不对");
        stickerSet = data.stickers;
      }
      if (stickerGrid) {
        stickerGrid.replaceChildren();
        for (const s of stickerSet) {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "sticker-btn";
          b.setAttribute("aria-label", s.text);
          const img = document.createElement("img");
          img.src = `/media/sticker_${encodeURIComponent(s.id)}?v=${STICKER_VER}`;
          img.alt = s.text;
          img.loading = "lazy";
          img.decoding = "async";
          b.append(img);
          b.addEventListener("click", () => sendSticker(s.id));
          stickerGrid.append(b);
        }
      }
      stickerPanel.hidden = false;
      stickerBtn?.setAttribute("aria-expanded", "true");
      stickerBtn?.classList.add("is-open");
    } catch (e) {
      if (e.status !== 401) setChatState(e.message || "表情加载失败");
    }
  }

  async function sendSticker(id) {
    const u = unit;
    if (!u) return;
    closeStickerPanel();
    const clientId = crypto.randomUUID();
    const node = addSticker("me", id, Date.now(), { clientId });
    pendingNodes.set(clientId, node);
    try {
      const { data } = await api("/messages", {
        method: "POST",
        body: { unit: u.id, sticker: id, client_id: clientId, tz: new Date().getTimezoneOffset() },
        timeout: 15000,
      });
      node.classList.remove("msg--fail");
      if (data?.id) { settle(clientId, data.id); drawnIds.add(data.id); }
      if (data?.status === "offline") setChatState(STATUS_LABEL.offline, "offline");
      poll();
      refresh();
    } catch (e) {
      if (e.status === 401) return;
      node.classList.add("msg--fail");
      setChatState(e.message || "发送失败");
    }
  }

  stickerBtn?.addEventListener("click", toggleStickerPanel);
  input?.addEventListener("focus", closeStickerPanel);
  body?.addEventListener("click", () => {
    if (stickerPanel && !stickerPanel.hidden) closeStickerPanel();
  });

  async function postMessage(u, text, clientId, node) {
    const { data } = await api("/messages", {
      method: "POST",
      body: { unit: u.id, text, client_id: clientId, tz: new Date().getTimezoneOffset() },
      timeout: 15000,
    });
    node.classList.remove("msg--fail");
    if (data?.id) {
      // 乐观气泡就是这条服务端消息，它已经上屏了：回声别再画一遍。
      settle(clientId, data.id);
      drawnIds.add(data.id);
    }
    if (data?.status === "offline") setChatState(STATUS_LABEL.offline, "offline");
    poll();
    refresh();
  }

  // 红叹号点按重发：同一 client_id，服务端幂等。
  async function retrySend(node) {
    const clientId = node.dataset.clientId;
    if (!clientId || !unit) return;
    node.classList.remove("msg--fail");
    pendingNodes.set(clientId, node);
    try { await postMessage(unit, node.textContent, clientId, node); }
    catch (e) { node.classList.add("msg--fail"); setChatState(e.message || "发送失败"); }
  }

  // ── AudioContext ─────────────────────────────────────────────────────
  function ensureAudio() {
    if (!audioCtx) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      audioCtx = new Ctx();
    }
    if (audioCtx.state === "suspended") audioCtx.resume().catch(() => {});
    return audioCtx;
  }

  function stopPlayback() {
    for (const src of liveSources) { try { src.stop(); } catch {} }
    liveSources = [];
    if (audioCtx) playHead = audioCtx.currentTime;
  }

  function playAudioBase64(b64) {
    if (!b64) return;
    stopRingback();
    if (mode === "call") setCallState(micFailed ? "通话中 · 对方听不到你" : "通话中");
    try {
      const ctx = ensureAudio();
      const bin = atob(b64);
      const samples = bin.length >> 1;
      if (!samples) return;
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const view = new DataView(bytes.buffer);
      const buf = ctx.createBuffer(1, samples, OUT_RATE);
      const ch = buf.getChannelData(0);
      for (let i = 0; i < samples; i++) ch[i] = view.getInt16(i * 2, true) / 32768;
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      const at = Math.max(playHead, ctx.currentTime);
      src.start(at);
      playHead = at + buf.duration;
      liveSources.push(src);
      src.onended = () => { liveSources = liveSources.filter((s) => s !== src); };
    } catch (e) {
      noteError(`播放失败：${e.message}`);
    }
  }

  function base64FromUint8(arr) {
    let s = "";
    for (let i = 0; i < arr.length; i += 0x8000) {
      s += String.fromCharCode.apply(null, arr.subarray(i, i + 0x8000));
    }
    return btoa(s);
  }

  function float32ToPcm16Bytes(f32) {
    const out = new Uint8Array(f32.length * 2);
    const view = new DataView(out.buffer);
    for (let i = 0; i < f32.length; i++) {
      let s = f32[i];
      if (s > 1) s = 1;
      if (s < -1) s = -1;
      view.setInt16(i * 2, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
    }
    return out;
  }

  function downsample(f32, inRate, outRate) {
    if (outRate === inRate) return f32;
    const ratio = inRate / outRate;
    const outLen = Math.floor(f32.length / ratio);
    const out = new Float32Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const pos = i * ratio;
      const i0 = Math.floor(pos);
      const i1 = Math.min(i0 + 1, f32.length - 1);
      const frac = pos - i0;
      out[i] = f32[i0] * (1 - frac) + f32[i1] * frac;
    }
    return out;
  }

  async function startMic() {
    if (micActive || micReady) return;
    try {
      if (!navigator.mediaDevices) {
        throw new Error("Mic is blocked outside HTTPS, browsers won't allow it");
      }
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      micStream = stream;
      const ctx = ensureAudio();
      micSrc = ctx.createMediaStreamSource(stream);
      micProc = ctx.createScriptProcessor(4096, 1, 1);
      micProc.onaudioprocess = (e) => {
        if (!micActive || !ws || ws.readyState !== WebSocket.OPEN) return;
        const input = e.inputBuffer.getChannelData(0);
        const pcm = float32ToPcm16Bytes(downsample(input, ctx.sampleRate, MIC_RATE));
        ws.send(JSON.stringify({
          realtimeInput: { audio: { data: base64FromUint8(pcm), mimeType: `audio/pcm;rate=${MIC_RATE}` } },
        }));
      };
      micSink = ctx.createGain();
      micSink.gain.value = 0;
      micSink.connect(ctx.destination);
      micSrc.connect(micProc);
      micProc.connect(micSink);
      micReady = true;
    } catch (err) {
      console.warn("麦克风无法打开:", err);
      micFailed = true;
      callSaid.textContent = `麦克风不可用，对方听不到你：${err.message}`;
    }
  }

  function stopMic() {
    micActive = false;
    for (const node of [micProc, micSrc, micSink]) {
      if (node) { try { node.disconnect(); } catch {} }
    }
    micProc = micSrc = micSink = null;
    if (micStream) { micStream.getTracks().forEach((t) => t.stop()); micStream = null; }
    micReady = false;
  }

  function enableMic() {
    if (micReady) { micActive = !micMuted; return; }
    startMic().then(() => { if (micReady) micActive = !micMuted; });
  }

  let micMuted = false;
  function setMute(on) {
    micMuted = on;
    if (micStream) for (const t of micStream.getAudioTracks()) t.enabled = !on;
    micActive = micReady && !on;
    if (muteBtn) {
      muteBtn.setAttribute("aria-pressed", String(on));
      muteBtn.textContent = on ? "取消静音" : "静音";
    }
  }

  function openClassCall(u, unitId) {
    startCall(unitId, u);
  }

  // ── 通话 ─────────────────────────────────────────────────────────────
  let callRec = null;
  let connectTimer = 0;
  let micFailed = false;
  let ringback = null;
  // 通话计时：只在这条 interval 里更新，接通才显示，挂断自然隐藏。
  setInterval(() => {
    if (!callTimerEl) return;
    const on = mode === "call" && callRec?.connected;
    callTimerEl.hidden = !on;
    if (on) callTimerEl.textContent = fmtDur(Date.now() - (callRec.connectedAt || callRec.start));
  }, 1000);
  let ringbackUrl = null;
  setTimeout(() => {
    fetch("assets/DialMusic.m4a")
      .then((r) => (r.ok ? r.blob() : null))
      .then((blob) => { if (blob) ringbackUrl = URL.createObjectURL(blob); })
      .catch(() => {});
  }, 3000);

  function startRingback() {
    stopRingback();
    ringback = new Audio(ringbackUrl || "assets/DialMusic.m4a");
    ringback.loop = true;
    ringback.volume = 0.55;
    ringback.play().catch(() => {});
  }
  function stopRingback() {
    if (!ringback) return;
    ringback.pause();
    ringback.currentTime = 0;
    ringback = null;
  }

  // 接通超时兜底：不设的话连不上时铃声永远循环，用户只能杀 App。
  function armConnectTimeout(chatUnit) {
    clearConnectTimeout();
    connectTimer = setTimeout(() => {
      connectTimer = 0;
      if (!callRec || callRec.chatUnit !== chatUnit || callRec.connected) return;
      abortCall(chatUnit, "无法接通，请稍后重试");
    }, 20000);
  }
  function clearConnectTimeout() { if (connectTimer) clearTimeout(connectTimer); connectTimer = 0; }

  function startCall(classUnit = null, person = null) {
    const who = person || unit;
    if (!who || mode !== "text" || ws) return;
    if (classUnit) document.querySelector("#class-topic-body .class-fail")?.remove();
    ensureAudio();
    startRingback();
    mode = "call";
    syncCallBtn();
    callRec = {
      id: `c_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      unit: classUnit || who.id,
      chatUnit: who.id,
      practice: !!classUnit,
      name: who.name,
      avatar: who.avatar,
      start: Date.now(),
      connected: false,
      turns: [],
    };
    callBox.hidden = false;
    callAvImg.src = who.avatar;
    callAvImg.style.removeProperty("--fx");
    callAv.style.removeProperty("--av");
    callNameEl.textContent = classUnit ? `${who.name} · Class` : who.name;
    callSaid.textContent = "";
    micFailed = false;
    setMute(false);
    setCallState("连接中…");
    enableMic();
    connect();
  }

  function hangUp() {
    flushPending();
    stopMic();
    stopPlayback();
    stopRingback();
    callBox.hidden = true;
    callSaid.textContent = "";
    mode = "text";
    clearConnectTimeout();
    syncCallBtn();
    finalizeCall();
    showStatus();
    if (ws) { try { ws.close(); } catch {} }
  }

  function finalizeCall() {
    const rec = callRec;
    callRec = null;
    if (!rec || !rec.connected) return null;
    rec.dur = Math.max(0, Date.now() - rec.start);
    const id = saveCall(rec);
    const text = `${rec.practice ? "Class call" : "Voice call"} · ${fmtDur(rec.dur)}`;
    if (rec.practice) openCall?.(id);
    if (!rec.chatUnit?.startsWith("persona-")) return id;
    api("/transcript", {
      method: "POST",
      body: {
        unit: rec.chatUnit, turns: rec.turns, practice: rec.practice,
        call: { id, text, dur: rec.dur },
      },
      timeout: 15000,
    }).then(() => { if (!rec.practice) poll(); }).catch(() => {});
    return id;
  }

  function addCallLine(item) {
    const node = document.createElement("button");
    node.type = "button";
    node.className = "msg msg--call";
    node.textContent = callName(item.text) || `${item.practice ? "课堂通话" : "语音通话"} · ${fmtDur(item.dur)}`;
    node.dataset.id = item.id || "";
    if (item.id) node.addEventListener("click", () => openCall?.(item.id));
    addNode(node);
    if (!olderBuf) scrollDown(true);
    return node;
  }

  function addReviewCard(text) {
    const card = document.createElement("div");
    card.className = "review";
    const label = document.createElement("p");
    label.className = "review__label";
    label.textContent = "点评";
    const t = document.createElement("p");
    t.className = "review__text";
    t.textContent = text;
    card.append(label, t);
    addNode(card);
    if (!olderBuf) scrollDown(true);
    return card;
  }

  function send(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
  }

  function classFailNote(text, upgrade) {
    const host = document.getElementById("class-topic-body");
    if (!host) return;
    host.querySelector(".class-fail")?.remove();
    const node = document.createElement(upgrade ? "button" : "p");
    node.className = (upgrade ? "msg msg--quota" : "class-empty") + " class-fail";
    node.textContent = upgrade ? "本月的通话额度已用完，点这里开通 Plus" : text;
    if (upgrade) node.addEventListener("click", () => window.dispatchEvent(new CustomEvent("fc:go-me")));
    host.append(node);
  }

  function abortCall(u, msg, upgrade) {
    if (!callRec || u !== callRec.chatUnit) return;
    const practice = callRec.practice;
    const connected = callRec.connected;
    stopMic();
    stopPlayback();
    stopRingback();
    clearConnectTimeout();
    mode = "text";
    syncCallBtn();
    flushPending();
    finalizeCall();
    if (practice && !connected) {
      callBox.hidden = true;
      callSaid.textContent = "";
      classFailNote(msg, upgrade);
    } else {
      callBox.hidden = true;
      callSaid.textContent = "";
      setChatState(msg);
    }
    const sock = ws;
    ws = null;
    if (sock) { try { sock.close(); } catch {} }
  }

  async function connect() {
    const u = callRec?.chatUnit;
    if (!u) return;
    const seq = ++connectSeq;
    const practice = callRec.practice;
    const target = callRec.unit;
    setChatState("连接中…");
    armConnectTimeout(u);
    let token;
    try {
      const { data } = await api("/token", {
        method: "POST",
        body: { unit: target, tz: new Date().getTimezoneOffset(), practice },
        timeout: 10000,
        retries: 1,
        retryDelay: 800,
      });
      if (!data?.token) throw new Error("没有拿到语音凭证");
      token = data.token;
    } catch (e) {
      if (seq !== connectSeq || callRec?.chatUnit !== u) return;
      const why = [e.message, e.name && e.name !== "Error" ? `(${e.name})` : "",
        e.cause ? `[${e.cause}]` : ""].filter(Boolean).join(" ");
      abortCall(u, why, e.status === 403);
      if (e.status === 403) window.dispatchEvent(new CustomEvent("fc:stats-refresh"));
      if (e.status === 403 && target.startsWith("persona-") && !body.querySelector(".msg--quota")) {
        const note = document.createElement("button");
        note.className = "msg msg--quota";
        note.textContent = "本月的通话额度已用完，点这里开通 Plus";
        note.addEventListener("click", () => window.dispatchEvent(new CustomEvent("fc:go-me")));
        body.append(note);
        scrollDown(true);
      }
      return;
    }
    if (seq !== connectSeq || callRec?.chatUnit !== u || mode !== "call") return;

    const sock = new WebSocket(`${WS_BASE}?access_token=${token}`);
    sock.binaryType = "arraybuffer";
    ws = sock;
    sock.onopen = () => sock.send(JSON.stringify({ setup: { model: "models/gemini-3.8-live" } }));
    sock.onmessage = (e) => { if (ws === sock) onMessage(e); };
    sock.onerror = () => { if (ws === sock && callRec?.chatUnit === u) abortCall(u, "连接错误"); };
    sock.onclose = () => { if (ws === sock) onClose(u); };
  }

  function onClose(u) {
    const active = !!callRec && u === callRec.chatUnit;
    // 接通前被断开：自动重拨一次再放弃（接通后断线不假装能恢复上下文）。
    if (active && mode === "call" && !callRec.connected && !callRec.retried) {
      callRec.retried = true;
      ws = null;
      setCallState("重新连接中…");
      connect();
      return;
    }
    const practice = active && callRec.practice;
    const connected = active && callRec.connected;
    stopMic();
    stopPlayback();
    stopRingback();
    flushPending();
    ws = null;
    const wasCall = mode === "call";
    clearConnectTimeout();
    mode = "text";
    syncCallBtn();
    callBox.hidden = true;
    callSaid.textContent = "";
    if (active && wasCall) finalizeCall();
    showStatus();
    if (active && wasCall) setChatState("通话中断");
    if (practice && wasCall && !connected) classFailNote("语音连接在接通前断开了。");
    if (!practice) poll();
  }

  function mergeChunk(buf, line) {
    if (!buf) return line;
    if (line.includes(buf)) return line;
    if (buf.includes(line)) return buf;
    return buf + line;
  }

  function flushPending() {
    hideTyping();
    if (!callRec) { pendingMe = ""; pendingAi = ""; return; }
    const now = Date.now();
    if (pendingMe) {
      const text = clean(pendingMe);
      pendingMe = "";
      if (text) callRec.turns.push({ who: "me", text, t: now });
    }
    if (pendingAi) {
      const text = clean(pendingAi);
      pendingAi = "";
      if (text) callRec.turns.push({ who: "ai", text, t: now + 1 });
    }
  }

  async function onMessage(e) {
    const raw = typeof e.data === "string" ? e.data : new TextDecoder().decode(e.data);
    if (!raw.trim().startsWith("{")) return;
    let d;
    try { d = JSON.parse(raw); } catch { return; }
    if (d.error) { hideTyping(); noteError(`出错：${d.error.message || d.error}`); return; }

    if (d.setupComplete) {
      clearConnectTimeout();
      syncCallBtn();
      if (callRec) { callRec.connected = true; callRec.connectedAt = Date.now(); }
      if (mode === "call") {
        setCallState("已接通，等对方开口…");
        send({ realtimeInput: { text: "Hello?" } });
        send({ realtimeInput: { activityEnd: {} } });
      }
      return;
    }

    const sc = d.serverContent || {};
    if (sc.interrupted) { stopPlayback(); flushPending(); }

    const mine = sc.inputTranscription?.text;
    if (mine) pendingMe = mergeChunk(pendingMe, mine);
    const line = sc.outputTranscription?.text;
    if (line) pendingAi = mergeChunk(pendingAi, line);

    if (mode === "call") {
      const turnParts = sc.modelTurn?.parts;
      if (turnParts && Array.isArray(turnParts)) {
        for (const p of turnParts) {
          if (p.inlineData && p.inlineData.data) playAudioBase64(p.inlineData.data);
        }
      }
    }

    if (sc.turnComplete) {
      flushPending();
      showStatus();
    }
  }

  function noteError(text) {
    if (mode === "call") callSaid.textContent = text;
    else setChatState(text);
  }

  // ── 语音条：按住录音、松开发送、上滑取消 ─────────────────────────────
  const blobToDataURL = (blob) => new Promise((done, fail) => {
    const fr = new FileReader();
    fr.onload = () => done(fr.result);
    fr.onerror = () => fail(fr.error);
    fr.readAsDataURL(blob);
  });

  function pcmToWav(chunks, rate) {
    const dataLen = chunks.reduce((n, c) => n + c.length, 0);
    const buf = new ArrayBuffer(44 + dataLen);
    const dv = new DataView(buf);
    const w = (o, s) => { for (let i = 0; i < s.length; i++) dv.setUint8(o + i, s.charCodeAt(i)); };
    w(0, "RIFF"); dv.setUint32(4, 36 + dataLen, true); w(8, "WAVEfmt ");
    dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
    dv.setUint32(24, rate, true); dv.setUint32(28, rate * 2, true);
    dv.setUint16(32, 2, true); dv.setUint16(34, 16, true); w(36, "data");
    dv.setUint32(40, dataLen, true);
    let off = 44;
    for (const c of chunks) { new Uint8Array(buf, off, c.length).set(c); off += c.length; }
    return new Blob([buf], { type: "audio/wav" });
  }

  async function startVoice() {
    if (recActive || mode !== "text" || !unit) return;
    if (!navigator.mediaDevices) { hideRec(); setChatState("麦克风不可用"); return; }
    showRec();
    try {
      recStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
    } catch {
      hideRec(); setChatState("麦克风不可用"); return;
    }
    micGranted = true;
    refreshMicNudge();
    const ctx = ensureAudio();
    recPcm = []; recCancel = false; recStart = Date.now();
    recSrc = ctx.createMediaStreamSource(recStream);
    recProc = ctx.createScriptProcessor(4096, 1, 1);
    recProc.onaudioprocess = (e) => {
      if (!recActive) return;
      const input = e.inputBuffer.getChannelData(0);
      recPcm.push(float32ToPcm16Bytes(downsample(input, ctx.sampleRate, REC_RATE)));
    };
    recSink = ctx.createGain();
    recSink.gain.value = 0;
    recActive = true;
    recSrc.connect(recProc);
    recProc.connect(recSink);
    recSink.connect(ctx.destination);
    if (!recHeld) { stopVoice(true); return; }
    recTimer = setInterval(() => {
      const sec = Math.floor((Date.now() - recStart) / 1000);
      if (recTimeEl) recTimeEl.textContent = fmtDur(sec * 1000);
      if (recHintEl) recHintEl.textContent = recCancel ? REC_HINT_CANCEL : REC_HINT;
      if (sec >= 60) stopVoice(false);
    }, 250);
  }

  function stopVoice(cancel) {
    if (!recActive) return;
    recCancel = cancel;
    recActive = false;
    clearInterval(recTimer); recTimer = 0;
    const stream = recStream; recStream = null;
    if (stream) stream.getTracks().forEach((t) => t.stop());
    for (const n of [recProc, recSrc, recSink]) { if (n) { try { n.disconnect(); } catch {} } }
    recProc = recSrc = recSink = null;
    finishVoice();
  }

  async function finishVoice() {
    hideRec();
    const chunks = recPcm; recPcm = [];
    const samples = chunks.reduce((n, c) => n + c.length, 0) / 2;
    const realDur = Math.round((samples / REC_RATE) * 1000);
    if (recCancel) { recCancel = false; showStatus(); return; }
    const blob = pcmToWav(chunks, REC_RATE);
    if (!blob.size || realDur < 400) { setChatState("太短了"); return; }
    await sendVoice(blob, realDur);
  }

  async function sendVoice(blob, dur) {
    const u = unit;
    if (!u) return;
    setChatState("发送语音中…");
    try {
      const data = await blobToDataURL(blob);
      const { data: out } = await api("/voice", {
        method: "POST",
        body: { unit: u.id, client_id: crypto.randomUUID(),
          mime: blob.type, dur, tz: new Date().getTimezoneOffset(), data },
        timeout: 30000,
      });
      if (out?.status === "offline") setChatState(STATUS_LABEL.offline, "offline");
      poll(); refresh();
      window.dispatchEvent(new CustomEvent("fc:sent"));
    } catch (e) {
      if (e.status !== 401) setChatState(e.message || "语音发送失败");
    }
  }

  // ── 交互 ─────────────────────────────────────────────────────────────
  backBtn.addEventListener("click", () => back?.());
  callBtn.addEventListener("click", () => startCall());
  callEnd.addEventListener("click", hangUp);
  muteBtn?.addEventListener("click", () => setMute(!micMuted));

  voiceBtn?.addEventListener("click", () => { if (mode !== "text") return; setVoiceMode(!voiceMode); });

  micEnable?.addEventListener("click", primeMic);
  micClose?.addEventListener("click", () => {
    try { sessionStorage.setItem(MIC_HIDE, "1"); } catch {}
    if (micNudge) micNudge.hidden = true;
  });
  refreshMicNudge();

  if (holdBtn) {
    holdBtn.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      if (mode !== "text" || !unit || recActive) return;
      recHeld = true;
      recStartY = e.clientY;
      try { holdBtn.setPointerCapture(e.pointerId); } catch {}
      startVoice();
    });
    holdBtn.addEventListener("pointermove", (e) => {
      if (!recActive) return;
      const up = recStartY - e.clientY;
      if (up > 60 && !recCancel) { recCancel = true; if (recHintEl) recHintEl.textContent = REC_HINT_CANCEL; }
      else if (up <= 60 && recCancel) { recCancel = false; if (recHintEl) recHintEl.textContent = REC_HINT; }
    });
    holdBtn.addEventListener("pointerup", () => { recHeld = false; if (recActive) stopVoice(recCancel); });
    holdBtn.addEventListener("pointercancel", () => { recHeld = false; if (recActive) stopVoice(true); });
    holdBtn.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  const fitInput = () => {
    input.style.height = "auto";
    input.style.height = `${input.scrollHeight}px`;
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      bar.requestSubmit();
    }
  });
  input.addEventListener("input", () => {
    sendBtn.disabled = !input.value.trim();
    fitInput();
  });

  body.addEventListener("click", (e) => {
    const fail = e.target.closest?.(".msg--fail");
    if (fail) retrySend(fail);
  });
  body.addEventListener("scroll", () => {
    if (!scrollLock && body.scrollTop < 60) loadOlder();
  });

  bar.addEventListener("submit", (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    fitInput();
    sendBtn.disabled = true;
    if (mode === "call") {
      const t = Date.now();
      if (callRec) callRec.turns.push({ who: "me", text, t });
      send({ realtimeInput: { text } });
      return;
    }
    sendMessage(text);
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") { stopPoll(); return; }
    if (unit) startPoll();
    refresh();
  });
  window.addEventListener("pageshow", () => {
    if (unit) startPoll();
    refresh();
  });
  window.addEventListener("fc:net", (e) => {
    if (!e.detail?.online) {
      if (!isBrowserOnline()) stopPoll();
      return;
    }
    refresh();
    if (unit) startPoll();
  });

  return {
    close: teardown,
    refresh,
    refreshStatuses: refresh,
    open: openChat,
    openClassCall,
    setUser,
  };
}
