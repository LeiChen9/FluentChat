import { initChat } from "./live.js?v=20261218-02";
import { loadContacts } from "./personas.js?v=20261218-01";
import { initCalls, setCallsUser } from "./calls.js?v=20261218-01";
import { initClass } from "./class.js?v=20261218-01";
import { initMoments } from "./moments.js?v=20261218-02";
import { maybeShowIntro } from "./intro.js?v=13";
import { isIOSTab } from "./platform.js?v=2";
import { api, setAuthed, setUnauthorizedHandler, isOnline } from "./net.js?v=2";
// 四个主 tab + 三个子页（聊天 / 通话详情 / 课堂）。
const VIEWS = ["chats", "class", "class-topic", "calls", "moments", "me", "chat", "call"];
// 子页 push 进去后底部仍然亮着所属的 tab。
const TAB_OF = { chat: "chats", call: "calls", class: "chats", "class-topic": "chats" };

const tabs = [...document.querySelectorAll(".tab")];
const tabbar = document.querySelector(".tabbar");
const stage = document.querySelector(".stage");

let current = "chats";
let returnTo = "chats"; // 通话详情从哪个页面来，返回就回哪
// initChat 要引用 showView，showView 又要反过来在离开对话页时调它的 close，
// 所以先给个占位，initChat 跑完再换成真身。两边都是点击时才执行，没影响。
let leaveChat = () => {};
const moments = initMoments();

function showView(name) {
  if (name === "call" && current !== "call") returnTo = current;
  // 只在回根页面时关聊天；从聊天 push 到通话详情要保留现场。
  if (current === "chat" && ["chats", "class", "calls", "moments", "me"].includes(name)) leaveChat();
  current = name;

  for (const key of VIEWS) {
    const view = document.getElementById(`view-${key}`);
    const on = key === name;
    view.hidden = !on;
    view.classList.toggle("is-active", on);
  }
  // 对话/通话详情/课堂全屏：底部栏也收起来，不然输入框下面还垫一层 safe-area，
  // iPhone 上会多出一条空白。
  tabbar.hidden = name === "chat" || name === "call" || name === "class" || name === "class-topic";

  const tabFor = TAB_OF[name] ?? name;
  for (const tab of tabs) {
    const on = tab.dataset.view === tabFor;
    tab.setAttribute("aria-selected", String(on));
  }
  if (!signedInUser) return;
  // 每次进 Calls 重画列表（点评可能刚在后台生成完）
  if (name === "calls") calls.refresh();
  if (name === "class") fionaClass.refresh();
  if (name === "moments") moments.refresh();
  if (name === "me") paintStats();
  if (name === "chats") chat.refresh();
}

const calls = initCalls({
  show: () => showView("call"),
  back: () => showView(returnTo),
});

const chat = initChat({
  show: () => showView("chat"),
  back: () => showView("chats"),
  // Chat 里的通话记录行 → 跳到 Calls 的对应详情
  openCall: (id) => calls.open(id),
  // Fiona's Class 服务号入口 → 全屏课堂页
  openClass: () => showView("class"),
});
leaveChat = () => chat.close();

const fionaClass = initClass({
  back: () => showView("chats"),
  backTopic: () => showView("class"),
  showTopic: () => showView("class-topic"),
  call: (unitId) => {
    const fiona = findPersona?.("persona-Fiona");
    if (fiona) chat.openClassCall(fiona, unitId);
  },
});

// ── 朋友圈：read 自 contacts 数据目录，代码只做渲染 ──
let findPersona = null;

// ── 认证：/me 查 cookie 会话；未登录在覆盖层完成登录/注册；会话失效原地重登 ──
// 离线 ≠ 未登录：网络失败时沿用上次身份；服务端明确未登录才清掉旧身份。
const USER_KEY = "fluentchat:user";
const lastUser = () => { try { return localStorage.getItem(USER_KEY) || ""; } catch { return ""; } };
const rememberUser = (u) => {
  try { if (u) localStorage.setItem(USER_KEY, u); else localStorage.removeItem(USER_KEY); } catch {}
};

let authBox, authErr, authUser, authPass, authCode, authPrimary, authGhost, authForgot;
let authMode = "login";
let authBound = false;
let authResolve = null;
let authFlow = false;
let signedInUser = "";
let heartbeatTimer = 0;

function renderAuth() {
  authErr.textContent = "";
  authUser.readOnly = authMode === "reset";
  authPass.hidden = authMode === "recover";
  authPass.required = authMode !== "recover";
  authCode.hidden = authMode !== "reset";
  authCode.required = authMode === "reset";
  authForgot.hidden = authMode !== "login";
  authGhost.textContent = authMode === "register" ? "登录" : authMode === "login" ? "注册" : "返回登录";
  authPrimary.textContent = { login: "登录", register: "注册", recover: "发送验证码", reset: "设置新密码" }[authMode];
  authUser.placeholder = authMode === "register" ? "邮箱" : "邮箱或用户名";
  authPass.placeholder = authMode === "reset" ? "新密码" : "密码";
  authPass.autocomplete = authMode === "reset" ? "new-password" : "current-password";
}

function bindAuth() {
  if (authBound) return;
  authBound = true;
  authBox = document.getElementById("auth");
  authErr = document.getElementById("auth-err");
  authUser = document.getElementById("auth-user");
  authPass = document.getElementById("auth-pass");
  authCode = document.getElementById("auth-code");
  authPrimary = document.getElementById("auth-primary");
  authGhost = document.getElementById("auth-reg");
  authForgot = document.getElementById("auth-forgot");
  document.getElementById("auth-form").addEventListener("submit", (e) => { e.preventDefault(); submitAuth(); });
  authGhost.addEventListener("click", () => {
    authMode = authMode === "register" ? "login" : authMode === "login" ? "register" : "login";
    renderAuth();
  });
  authForgot.addEventListener("click", () => { authMode = "recover"; renderAuth(); });
}

async function submitAuth() {
  authErr.textContent = "……"; // 请求在途先给个动静：R2 读写要 1-2 秒，别让人以为死了
  authPrimary.disabled = authGhost.disabled = true;
  const username = authUser.value.trim();
  const password = authPass.value;
  try {
    if (authMode === "login" || authMode === "register") {
      const mode = authMode;
      const { data } = await api(`/${mode}`, { method: "POST", body: { username, password } });
      const fresh = mode === "register";
      authBox.hidden = true;
      authMode = "login";
      const done = authResolve;
      authResolve = null;
      done?.({ user: data?.user || username, fresh });
    } else if (authMode === "recover") {
      await api("/recover", { method: "POST", body: { username } });
      authMode = "reset";
      renderAuth();
      authErr.textContent = "如果这个邮箱可用，验证码已发出";
    } else {
      await api("/reset", { method: "POST", body: { username, code: authCode.value.trim(), password } });
      authMode = "login";
      authPass.value = authCode.value = "";
      renderAuth();
      authErr.textContent = "密码已更新，请登录";
    }
  } catch (e) {
    authErr.textContent = e.message || "请求失败";
  } finally {
    authPrimary.disabled = authGhost.disabled = false;
  }
}

function showAuth(notice = "") {
  bindAuth();
  renderAuth();
  if (notice) authErr.textContent = notice;
  authBox.hidden = false;
  return new Promise((done) => { authResolve = done; });
}

function setOffline(on) {
  const n = document.getElementById("offline-nudge");
  if (n) n.hidden = !on;
}

function stopHeartbeat() {
  if (heartbeatTimer) clearInterval(heartbeatTimer);
  heartbeatTimer = 0;
}

function leaveApp() {
  signedInUser = "";
  setAuthed(false);
  stopHeartbeat();
  try { chat.close(); } catch {}
  try { showView("chats"); } catch {}
}

async function enterApp(user, fresh = false, skipRefresh = false) {
  signedInUser = user;
  setAuthed(true);
  setOffline(!isOnline());
  chat.setUser(user);
  setCallsUser(user);
  paintProfile(user);
  paintStats();
  startHeartbeat();
  if (!skipRefresh) await chat.refresh().catch(() => {});
  if (fresh && "Notification" in window) notifSheet.hidden = false;
}

async function promptLogin(notice = "") {
  if (authFlow) return;
  authFlow = true;
  leaveApp();
  const auth = await showAuth(notice);
  authFlow = false;
  rememberUser(auth.user);
  await enterApp(auth.user, auth.fresh);
}

setUnauthorizedHandler(() => { promptLogin("登录已过期，请重新登录"); });

window.addEventListener("fc:net", (e) => {
  const on = !!e.detail?.online;
  setOffline(!on);
  if (authBox && authErr && !authBox.hidden) {
    if (!on) authErr.textContent = "当前离线，联网后再登录";
    else if (authErr.textContent.startsWith("当前离线")) authErr.textContent = "";
  }
  if (!on || !signedInUser) return;
  chat.refresh();
  try {
    if (current === "moments") moments.refresh();
    if (current === "calls") calls.refresh();
    if (current === "class") fionaClass.refresh();
    if (current === "me") paintStats();
  } catch {}
});

// 登录只挡"云侧"的活（资料、镜像）。本地联系人零网络，先画出来，
// 别让首屏干等一次 /me 往返。没登录的话覆盖层随后盖上。
async function boot() {
  loadPeople();
  const statusP = api("/me", { retries: 1, timeout: 10000 })
    .then(({ data }) => ({ user: data?.user || "" }))
    .catch((e) => ({ offline: e?.offline === true, status: e?.status || 0 }));
  // 已登录时与 /me 并行预热会话列表；未登录的 401 被网络层静默，不会触发重登循环。
  const refreshP = chat.refresh().catch(() => false);
  const status = await statusP;
  setOffline(!!status.offline);
  let user = status.user || "";
  let fresh = false;
  if (user) {
    rememberUser(user);
    const warm = await refreshP;
    await enterApp(user, false, warm);
    return;
  }
  if (status.offline) {
    user = lastUser();
    if (user) {
      await enterApp(user, false, true);
      return;
    }
  } else {
    const explicit = !status.status || status.status === 401;
    if (explicit) rememberUser(""); // 服务端明确未登录才清掉旧身份
    if (explicit) await maybeShowIntro(); // 先认识产品，再登录
  }
  const notice = status.offline ? "当前离线，联网后再登录"
    : status.status && status.status !== 401 ? "服务暂时不可用，请稍后重试" : "";
  const auth = await showAuth(notice);
  user = auth.user;
  fresh = auth.fresh;
  rememberUser(user);
  await enterApp(user, fresh);
}

// ── 在场：可见页每 60s /ping；退后台/关页立刻 /away。服务端据此决定
// 消息落库后是“同屏”还是“推横幅”，不再用租约猜。──
const DEV_ID = (() => {
  try {
    let id = localStorage.getItem("fluentchat:device");
    if (!id) localStorage.setItem("fluentchat:device", id = crypto.randomUUID());
    return id;
  } catch { return "anon"; }
})();

function ping() {
  if (!signedInUser) return;
  api("/ping", { method: "POST", body: { d: DEV_ID }, keepalive: true, timeout: 8000 }).catch(() => {});
}
function away() {
  if (!signedInUser) return;
  if (navigator.sendBeacon) {
    navigator.sendBeacon("/away", new Blob([JSON.stringify({ d: DEV_ID })], { type: "application/json" }));
  } else {
    api("/away", { method: "POST", body: { d: DEV_ID }, keepalive: true, timeout: 8000 }).catch(() => {});
  }
}
function startHeartbeat() {
  stopHeartbeat();
  ping();
  heartbeatTimer = setInterval(() => { if (document.visibilityState === "visible") ping(); }, 60_000);
}

document.addEventListener("visibilitychange", () => {
  if (!signedInUser) return;
  if (document.visibilityState === "hidden") away();
  else ping();
});
window.addEventListener("pageshow", () => { if (signedInUser) ping(); });
window.addEventListener("pagehide", () => { if (signedInUser) away(); });

// ── Me 页个人资料：用户名 + 头像（点行 → 选图 → 压成 128px webp dataURL 上传）──
function paintProfile(name) {
  document.getElementById("me-user").textContent = name;
  const meAv = document.getElementById("me-avatar");
  if (meAv) meAv.dataset.initial = (name || "?").trim().charAt(0).toUpperCase();
  api("/profile", { timeout: 10000, retries: 1 }).then(({ data: d }) => {
    if (d?.user && d.user !== name) document.getElementById("me-user").textContent = d.user;
    const av = document.querySelector("#me-avatar img");
    if (d?.avatar) { av.src = d.avatar; av.hidden = false; meAv?.classList.add("has-photo"); }
  }).catch(() => {});
}

// Me 页数据卡：本月消息/通话/语音来自 /me/stats；额度条随 plan 走
function paintMe(d) {
  const hero = document.getElementById("me-hero");
  const list = document.getElementById("me-abilities");
  const abilities = Array.isArray(d.abilities) ? d.abilities : [];
  if (list) {
    list.replaceChildren();
    if (abilities.length) {
      hero?.classList.remove("me-hero--start");
      for (const a of abilities) {
        const li = document.createElement("li");
        li.textContent = a;
        list.append(li);
      }
    } else {
      hero?.classList.add("me-hero--start");
      const li = document.createElement("li");
      li.textContent = "第一段对话只差 5 分钟。";
      list.append(li);
    }
  }
  const journey = document.getElementById("me-journey");
  if (journey) {
    journey.hidden = abilities.length === 0;
    const stage = d.stage || "";
    journey.querySelectorAll(".me-journey__node").forEach((el) => {
      el.classList.toggle("is-on",
        stage === "For work" || (stage === "Start here" && el.dataset.stage === "start"));
    });
  }
  const next = document.getElementById("me-next");
  if (next) next.hidden = !d.next;
  const nt = document.getElementById("me-next-title");
  if (nt) nt.textContent = d.next || "";
  const nc = document.getElementById("me-next-can");
  if (nc) {
    const can = (d.next_can_do || "").replace(/\.$/, "");
    nc.textContent = can ? `You'll be able to ${can.charAt(0).toLowerCase()}${can.slice(1)}.` : "";
  }
}

async function paintStats() {
  if (!signedInUser) return;
  try {
    const { data: raw } = await api("/me/stats", { timeout: 10000, retries: 1 });
    if (raw?.error) return;
    const d = raw || {};
    paintMe(d);
    const cta = document.getElementById("sub-cta");
    if (cta) cta.dataset.plan = d.plan || "free";
    const subline = document.getElementById("sub-line");
    if (subline) subline.textContent = d.plan === "plus"
      ? "生效中 · 90 分钟语音 + 文字无限"
      : "免费版 · 语音有限，文字无限";
    const label = document.getElementById("sub-cta-label");
    if (label) label.textContent = d.plan === "plus" ? "管理" : "升级";
    const bar = document.getElementById("sub-bar");
    const fill = bar?.firstElementChild;
    if (fill && d.cap) {
      const voice = d.voice || 0;
      fill.style.width = Math.min(100, Math.round((voice / d.cap) * 100)) + "%";
      bar.classList.toggle("is-full", voice >= d.cap);
    }
  } catch {}
}

async function setupProfileUI() {
  const avatar = document.getElementById("me-avatar");
  const fileEl = document.getElementById("avatar-file");
  const errEl = document.getElementById("profile-err");
  // 只有点头像圆圈才开选图器；整行不再绑点击（之前点哪里都弹选图,太吓人）
  avatar.addEventListener("click", () => fileEl.click());
  fileEl.addEventListener("change", async () => {
    const file = fileEl.files[0];
    fileEl.value = ""; // 允许重复选同一张图
    if (!file) return;
    errEl.hidden = true;
    try {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.src = url;
      await img.decode();
      URL.revokeObjectURL(url);
      const SIDE = 128;
      const crop = Math.min(img.naturalWidth, img.naturalHeight);
      const canvas = new OffscreenCanvas(SIDE, SIDE);
      canvas.getContext("2d").drawImage(
        img,
        (img.naturalWidth - crop) / 2, (img.naturalHeight - crop) / 2, crop, crop,
        0, 0, SIDE, SIDE,
      );
      const blob = await canvas.convertToBlob({ type: "image/webp", quality: 0.85 })
        .catch(() => canvas.convertToBlob({ type: "image/png" }));
      const b64 = await new Promise((done) => {
        const fr = new FileReader();
        fr.onload = () => done(fr.result);
        fr.readAsDataURL(blob);
      });
      await api("/avatar", { method: "PUT", body: { data: b64 }, timeout: 20000 });
      const av = document.querySelector("#me-avatar img");
      av.src = b64;
      av.hidden = false;
      document.getElementById("me-avatar")?.classList.add("has-photo");
    } catch (e) {
      errEl.hidden = false;
      errEl.textContent = e.message || String(e);
    }
  });

  // 登出：清会话 cookie 后原地回到登录层；失败时保留当前界面并提示。
  document.getElementById("logout-row").addEventListener("click", async () => {
    errEl.hidden = true;
    try {
      await api("/logout", { method: "POST", timeout: 10000 });
    } catch (e) {
      errEl.hidden = false;
      errEl.textContent = e.message || "退出失败";
      return;
    }
    rememberUser("");
    await promptLogin("");
  });
}
// ── Chats 下拉刷新：滚到顶再下拉，整页跟手下拽，松手转圈刷新 ──
function initPullRefresh(view, run) {
  const ptr = document.createElement("div");
  ptr.className = "ptr";
  stage.appendChild(ptr);
  // 内容包一层：.view 的入场动画也用 transform，且动画优先级高于内联样式，
  // 直接位移 view 会被 viewIn 盖掉 —— 位移放在包装层上。
  const wrap = document.createElement("div");
  wrap.className = "pullwrap";
  for (const c of [...view.children]) wrap.appendChild(c);
  view.append(wrap);
  const THRESHOLD = 56, MAX = 110;
  let startY = 0, dist = 0, pulling = false, busy = false;
  const paint = () => {
    wrap.style.transition = "none";
    wrap.style.transform = dist ? `translateY(${dist}px)` : "";
    ptr.style.opacity = dist > 4 ? "1" : "0";
    ptr.style.transform = `rotate(${dist * 3}deg)`;
  };
  const settle = (to, ms) => {
    wrap.style.transition = `transform ${ms}ms var(--soft)`;
    wrap.style.transform = to ? `translateY(${to}px)` : "";
  };
  const reset = () => {
    pulling = false; dist = 0;
    ptr.classList.remove("ptr--spin");
    settle(0, 200);
    ptr.style.opacity = "0";
    ptr.style.transform = "rotate(0deg)";
  };
  view.addEventListener("touchstart", (e) => {
    if (busy || view.scrollTop > 0 || e.touches.length !== 1) return;
    startY = e.touches[0].clientY;
    pulling = true;
    dist = 0;
  }, { passive: true });
  view.addEventListener("touchmove", (e) => {
    if (!pulling || busy) return;
    const dy = e.touches[0].clientY - startY;
    if (dy <= 0 || view.scrollTop > 0) { reset(); return; }
    e.preventDefault();
    dist = Math.min(MAX, dy);
    paint();
  }, { passive: false });
  view.addEventListener("touchend", async () => {
    if (!pulling || busy) return;
    pulling = false;
    if (dist < THRESHOLD) { reset(); return; }
    busy = true;
    settle(THRESHOLD, 160); // 内容停在阈值处，spinner 转起来
    ptr.style.opacity = "1";
    ptr.classList.add("ptr--spin");
    try { await run(); } catch {}
    ptr.classList.remove("ptr--spin");
    ptr.style.opacity = "0";
    ptr.style.transform = "rotate(0deg)";
    settle(0, 220);
    busy = false; dist = 0;
  });
  view.addEventListener("touchcancel", () => { if (!busy) reset(); });
}

initPullRefresh(document.getElementById("view-chats"), async () => {
  await chat.refresh();
  ping();
});

boot().then(openFromPush);
setupProfileUI();

document.getElementById("sub-cta")?.addEventListener("click", async (e) => {
  e.stopPropagation();
  const plus = document.getElementById("sub-cta")?.dataset.plan === "plus";
  try {
    const { data: r } = await api("/me/plan", {
      method: "POST", body: { plan: plus ? "free" : "plus" }, timeout: 12000,
    });
    if (r?.plan) paintStats();
  } catch {}
});

document.getElementById("me-next-go")?.addEventListener("click", () => showView("class"));
window.addEventListener("fc:go-me", () => showView("me"));
window.addEventListener("fc:stats-refresh", () => { try { paintStats(); } catch {} });

// 冷启动点通知：SW 带 ?unit= 打开，等联系人就绪后直接进对话
function openFromPush() {
  const unit = typeof location !== "undefined" && new URLSearchParams(location.search).get("unit");
  if (!unit) return;
  let tries = 0;
  const tryOpen = () => {
    const p = findPersona && findPersona(unit);
    if (p) {
      history.replaceState(null, "", "/");
      chat.open(p, { networkFirst: true });
      return;
    }
    if (++tries < 150) setTimeout(tryOpen, 200);
  };
  tryOpen();
}

function loadPeople() {
  const build = (people) => {
    findPersona = (unit) => people.find((p) => p.id === unit) || null;
  };

  // 缓存优先：上次建好的整队人马直接开画，冷启动不再盯着空黑屏
  let cached = null;
  try { cached = JSON.parse(localStorage.getItem("crowd") || "null"); } catch {}
  if (Array.isArray(cached) && cached.length) build(cached);
  loadContacts().then((people) => {
    try { localStorage.setItem("crowd", JSON.stringify(people)); } catch {}
    build(people); // 网络版追上来为准
  });
}

for (const tab of tabs) {
  tab.addEventListener("click", () => showView(tab.dataset.view));
}

// ── Web Push 订阅（Me 页按钮）：注册 SW → 授权 → 拿公钥 → 订阅登记 ──
// iOS 备注：16.4+ 要求先「添加到主屏幕」再授权，普通标签页里 requestPermission 不给弹。
const pushBtn = document.getElementById("push-enable");
const pushNote = document.getElementById("push-note");
const pushErr = document.getElementById("push-err");
const setNote = (t) => { pushNote.textContent = t; };
const setErr = (t) => {
  if (!t) { pushErr.hidden = true; return; }
  pushErr.hidden = false;
  pushErr.textContent = t;
};

let swP = null;
function registerSW() {
  if (!("serviceWorker" in navigator)) return Promise.resolve(null);
  if (!swP) {
    swP = navigator.serviceWorker.register("sw.js?v=20261218-02")
      .catch(() => { swP = null; return null; });
  }
  return swP;
}

function initPushUI() {
  const sw = registerSW(); // 静态资源离线缓存不依赖通知权限
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) { setNote("此浏览器不支持推送"); pushBtn.disabled = true; return; }
  if (isIOSTab()) { setNote("先添加到主屏幕，再回来打开"); pushBtn.disabled = true; return; }
  sw.then((reg) => reg?.pushManager.getSubscription()).then((sub) => {
    if (sub) setNote("之前已订阅 — 点一下与服务器重新同步");
    // 无订阅时默认文案保留，由用户按下按钮来真开
  }).catch(() => setNote("此浏览器不支持推送"));
}

// 横幅开不开、开什么样式，和 iOS 消息通知一样三档。行点击先出选择层，
// 真正的权限请求推迟到用户选定非 Off 档的那刻（iOS 主屏 web app 的规矩）。
async function ensurePush() {
  setErr("");
  try {
    setNote("订阅中…");
    const reg = await registerSW();
    if (!reg) throw new Error("此浏览器不支持推送");
    await navigator.serviceWorker.ready;
    const perm = await Notification.requestPermission();
    if (perm !== "granted") { setNote(perm === "denied" ? "已被拒绝 — 请在系统设置里开启" : "还没授权 — 再试一次"); return false; }
    const { text: key } = await api("/push/pubkey", { timeout: 15000, retries: 1 });
    if (!key) throw new Error("推送公钥为空");
    const applicationServerKey = Uint8Array.from(
      atob((key + "=".repeat(4 - (key.length % 4) % 4)).replace(/-/g, "+").replace(/_/g, "/")),
      (c) => c.charCodeAt(0),
    );
    let sub = await reg.pushManager.getSubscription();
    if (sub) {
      const currentKey = sub.options.applicationServerKey;
      const sameKey = currentKey && new Uint8Array(currentKey).every(
        (byte, i) => byte === applicationServerKey[i],
      ) && currentKey.byteLength === applicationServerKey.byteLength;
      if (!sameKey) {
        await sub.unsubscribe();
        sub = null;
      }
    }
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey });
    // Safari 某些版本 sub.toJSON() 缺失/返回 undefined，显式 stringify + 手工兜底
    const b64u = (ab) => btoa(String.fromCharCode(...new Uint8Array(ab))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    const json = sub.toJSON?.();
    const subJson = (json && Object.keys(json).length)
      ? json
      : { endpoint: sub.endpoint, keys: { p256dh: b64u(sub.getKey("p256dh")), auth: b64u(sub.getKey("auth")) } };
    await api("/push/subscribe", { method: "POST", body: { ...subJson, d: DEV_ID }, timeout: 20000 });
    return true;
  } catch (e) {
    setErr(`[${new Date().toLocaleTimeString()}] ${e.message}`);
    return false;
  }
}

const notifSheet = document.getElementById("notif-sheet");
pushBtn.addEventListener("click", () => { notifSheet.hidden = false; });
notifSheet.addEventListener("click", async (e) => {
  const opt = e.target.closest("[data-notif]");
  if (!opt) { // 点空白或 Cancel 收层
    if (e.target === notifSheet || e.target.id === "notif-sheet-close") notifSheet.hidden = true;
    return;
  }
  const notif = opt.dataset.notif;
  opt.disabled = true;
  try {
    // 非 Off 档先确保订阅登记了（已在过早就没副作用）；Off 只要服务端记住选择
    if (notif !== "off" && !(await ensurePush())) return;
    await api("/prefs", { method: "PUT", body: { notif }, timeout: 12000 });
    setNote(notif === "off" ? "关闭"
      : notif === "ticker" ? "已开启 — 只提示来人"
      : "已开启 — 显示消息内容");
    try { localStorage.setItem("fluentchat:keep:v1", "1"); } catch {}
    notifSheet.hidden = true;
    if (notif === "off") hideNudge();
    refreshNudge();
  } catch (err) {
    setErr(`[${new Date().toLocaleTimeString()}] ${err.message}`);
  } finally {
    opt.disabled = false;
  }
});

// ── 聊天列表顶部常驻提醒：push 没真正生效时才出现，点击复用通知三档层 ──
const nudge = document.getElementById("nudge");
const NUDGE_HIDE = "fluentchat:nudge:hide";
const hideNudge = () => {
  try { sessionStorage.setItem(NUDGE_HIDE, "1"); } catch {}
  if (nudge) nudge.hidden = true;
};
async function refreshNudge() {
  if (!nudge) return;
  let on = false;
  try {
    if ("Notification" in window && Notification.permission === "granted") {
      const reg = await registerSW();
      on = !!(reg?.pushManager && await reg.pushManager.getSubscription());
    }
  } catch {}
  let dismissed = false;
  try { dismissed = sessionStorage.getItem(NUDGE_HIDE) === "1"; } catch {}
  nudge.hidden = on || dismissed;
}
if (nudge) {
  document.getElementById("nudge-close").addEventListener("click", hideNudge);
  document.getElementById("nudge-enable").addEventListener("click", () => { notifSheet.hidden = false; });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshNudge(); });
  refreshNudge();
}
// 点击通知后把对应聊天顶上来（sw.js 的 notificationclick postMessage）
navigator.serviceWorker?.addEventListener("message", (e) => {
  if (e.data?.kind === "open-chat" && e.data.unit) {
    const p = findPersona && findPersona(e.data.unit);
    if (p) chat.open(p, { networkFirst: true });
  }
});

// ── 首条消息后一次性提醒：装主屏 + 开通知，Leo 才找得到人 ──
const keepSheet = document.getElementById("keep-sheet");
const keepNote = document.getElementById("keep-note");
const keepClose = document.getElementById("keep-close");
const keepNotif = document.getElementById("keep-notif");
if (keepSheet && keepNote && keepClose && keepNotif) {
  const keepDone = (forever) => {
    try { if (forever) localStorage.setItem("fluentchat:keep:v1", "1"); } catch {}
    keepSheet.hidden = true;
  };
  keepClose.addEventListener("click", () => keepDone(false));
  keepNotif.addEventListener("click", () => {
    keepDone(true);
    notifSheet.hidden = false;
  });
  window.addEventListener("fc:sent", () => {
    try { if (localStorage.getItem("fluentchat:keep:v1")) return; } catch {}
    if (!("Notification" in window) || Notification.permission !== "default") return;
    let n = 0;
    try { n = Number(localStorage.getItem("fluentchat:keep:n") || 0); } catch {}
    if (n >= 2) return;
    try { localStorage.setItem("fluentchat:keep:n", String(n + 1)); } catch {}
    keepNote.textContent = isIOSTab()
      ? "在 Safari 的分享菜单里「添加到主屏幕」，再从图标打开。"
      : "从浏览器菜单「添加到主屏幕」，Leo 才能找到你。";
    keepSheet.hidden = false;
  });
}

initPushUI();
