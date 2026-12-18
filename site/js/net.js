// 统一网络层：超时、错误分类、401 统一出口、在线状态。
// 所有业务请求走 api()；未登录/登录接口的 401 不触发会话过期回调。

let authed = false;
let authEpoch = 0;
let onUnauth = null;
let online = typeof navigator === "undefined" ? true : navigator.onLine !== false;
let browserOnline = online;

export class NetError extends Error {
  constructor(message, { status = 0, offline = false, data = null } = {}) {
    super(message);
    this.name = "NetError";
    this.status = status;
    this.offline = offline;
    this.data = data;
  }
}

export function setAuthed(v) {
  const next = !!v;
  if (next === authed) return;
  authed = next;
  authEpoch += 1;
}

export function setUnauthorizedHandler(fn) {
  onUnauth = fn;
}

export function isOnline() {
  return online;
}

export function isBrowserOnline() {
  return browserOnline;
}

function markOnline(v) {
  if (online === v) return;
  online = v;
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("fc:net", { detail: { online } }));
  }
}

if (typeof window !== "undefined") {
  window.addEventListener("online", () => { browserOnline = true; markOnline(true); });
  window.addEventListener("offline", () => { browserOnline = false; markOnline(false); });
}

async function once(path, { method, body, timeout, headers, signal, ...rest }) {
  const epoch = authEpoch;
  const ctl = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; ctl.abort(); }, timeout);
  const onAbort = () => ctl.abort();
  if (signal) {
    if (signal.aborted) ctl.abort();
    else signal.addEventListener("abort", onAbort, { once: true });
  }
  try {
    const init = {
      method,
      credentials: "same-origin",
      headers: {
        ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
        ...(headers || {}),
      },
      ...rest,
      signal: ctl.signal,
    };
    if (body !== undefined) {
      init.body = typeof body === "string" ? body : JSON.stringify(body);
    }
    const res = await fetch(path, init);
    const text = await res.text();
    let data = null;
    if (text) {
      try { data = JSON.parse(text); } catch { data = null; }
    }
    markOnline(true);
    const msg = (data && typeof data === "object" && data.error) || `HTTP ${res.status}`;
    if (res.status === 401 && authed && epoch === authEpoch) {
      authed = false;
      authEpoch += 1;
      try { onUnauth?.(); } catch {}
      throw new NetError(msg, { status: 401, data });
    }
    if (!res.ok) throw new NetError(msg, { status: res.status, data });
    return { status: res.status, ok: true, data, text };
  } catch (e) {
    if (e instanceof NetError) throw e;
    if (signal?.aborted && !timedOut) throw new NetError("请求已取消", { offline: false });
    throw new NetError(timedOut ? "请求超时，请稍后重试" : "网络不可用，请检查连接", { offline: true });
  } finally {
    clearTimeout(timer);
    if (signal) signal.removeEventListener("abort", onAbort);
  }
}

export async function api(path, opts = {}) {
  const {
    method = "GET",
    body,
    timeout = 12000,
    retries = 0,
    retryDelay = 400,
    headers,
    signal,
    ...rest
  } = opts;
  const upper = String(method).toUpperCase();
  const attempts = 1 + Math.max(0, Number(retries) || 0);
  let last;
  for (let i = 0; i < attempts; i++) {
    try {
      return await once(path, { method: upper, body, timeout, headers, signal, ...rest });
    } catch (e) {
      last = e;
      const retry = e instanceof NetError && (e.offline || e.status >= 500) && i < attempts - 1;
      if (!retry) break;
      await new Promise((r) => setTimeout(r, retryDelay * (i + 1)));
    }
  }
  if (last instanceof NetError && last.offline) markOnline(false);
  throw last;
}
