// Persona 好友加载器：聊天列表、联系人、朋友圈都从 contacts 目录取头像和名字。
// 加一个人 = site/assets/contacts/<id>/ 放 avatar + contact.json，
// 另外 prompts/personas/ 加 persona-<id>.md，worker.py 白名单加 "persona-<id>"。
//
// contact.json：一人一份画像 JSON（name/status/preview/time/avatar + base/burst/hours/glow）。

const IDS = ["leo", "chole", "sam", "Fiona"];
const DIR = "assets/contacts/";
const CACHE_KEY = "crowd";
const DEFAULTS = { leo: "Leo", chole: "Chole", sam: "Sam", Fiona: "Fiona" };
const AVATAR_EXT = { chole: "jpg" };
let contactsPromise = null;

function cachedContact(id) {
  try {
    const arr = JSON.parse(localStorage.getItem(CACHE_KEY) || "[]");
    return Array.isArray(arr) ? arr.find((p) => p && p.id === `persona-${id}`) || null : null;
  } catch { return null; }
}

async function fetchContact(id, dir) {
  const cached = cachedContact(id);
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 5000);
  try {
    const res = await fetch(dir + "contact.json", { signal: ctl.signal });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = JSON.parse(await res.text());
    return { ...(cached || {}), ...(data && typeof data === "object" ? data : {}) };
  } catch {
    return cached || { name: DEFAULTS[id] || id };
  } finally {
    clearTimeout(timer);
  }
}

// 顺序按 IDS；缺文件不中断，只少一个字段。网络失败用上次缓存/默认名兜底。
export function loadContacts() {
  // 并行抓取：之前 for-await 串行，4 个请求排队，慢网下首屏黑屏好些秒；
  // Promise.all 一轮 RTT 就齐。缓存 promise，避免多个入口重复拉。
  return contactsPromise ??= Promise.all(IDS.map(async (id) => {
    const dir = `${DIR}${id}/`;
    const p = await fetchContact(id, dir);
    p.id = `persona-${id}`;
    p.avatar = p.avatar || `${dir}avatar.${AVATAR_EXT[id] || "png"}`;
    return p;
  })).then((list) => {
    try { localStorage.setItem(CACHE_KEY, JSON.stringify(list)); } catch {}
    return list;
  });
}
