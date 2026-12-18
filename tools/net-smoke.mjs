// 网络层单测：401 门控、重试、超时、在线状态恢复。
// 跑法：node tools/net-smoke.mjs（最后一行打印 NET SMOKE PASS）
const assert = (cond, msg) => { if (!cond) throw new Error(msg); };

const listeners = {};
const events = [];
globalThis.window = {
  addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
  dispatchEvent(e) { events.push(e.detail); },
};
Object.defineProperty(globalThis, "navigator", { value: { onLine: true }, configurable: true });

const res = (status, body) => ({
  status,
  ok: status >= 200 && status < 300,
  text: async () => (typeof body === "string" ? body : JSON.stringify(body)),
});

const { api, setAuthed, setUnauthorizedHandler, NetError, isOnline, isBrowserOnline } =
  await import(new URL("../site/js/net.js?v=net-smoke", import.meta.url).href);

let unauth = 0;
setUnauthorizedHandler(() => { unauth += 1; });
setAuthed(true);
globalThis.fetch = async () => res(401, { error: "expired" });
for (let i = 0; i < 2; i++) {
  let err = null;
  try { await api("/private", { retries: 2 }); } catch (e) { err = e; }
  assert(err instanceof NetError, "401 should throw NetError");
  assert(err.status === 401, "401 status should survive");
}
assert(unauth === 1, `401 handler should run once, got ${unauth}`);
setAuthed(false);
try { await api("/login"); } catch {}
assert(unauth === 1, "anonymous 401 must not trigger session-expiry handler");

let attempts = 0;
globalThis.fetch = async () => {
  attempts += 1;
  if (attempts < 3) throw new TypeError("network down");
  return res(200, { ok: true });
};
const out = await api("/retry", { retries: 2, retryDelay: 1 });
assert(attempts === 3, `expected 3 attempts, got ${attempts}`);
assert(out.data.ok === true, "retry should return parsed data");

setAuthed(true);
let resolveOld;
globalThis.fetch = (url) => {
  if (url === "/old") {
    return new Promise((resolve) => {
      resolveOld = () => resolve(res(401, { error: "old session" }));
    });
  }
  return Promise.resolve(res(401, { error: "expired" }));
};
const old = api("/old").catch((e) => e);
await api("/new").catch(() => {});
const afterExpiry = unauth;
setAuthed(true); // simulated successful re-login
resolveOld();
const oldErr = await old;
assert(oldErr.status === 401, "stale request should still reject");
assert(unauth === afterExpiry, "stale 401 must not expire the new session");

globalThis.fetch = (url, opts) => new Promise((_, reject) => {
  opts.signal.addEventListener("abort", () => {
    reject(Object.assign(new Error("aborted"), { name: "AbortError" }));
  }, { once: true });
});
let timeoutErr = null;
try { await api("/slow", { timeout: 20 }); } catch (e) { timeoutErr = e; }
assert(timeoutErr instanceof NetError && timeoutErr.offline, "timeout should be an offline NetError");
assert(!isOnline(), "timeout should mark request reachability offline");
assert(isBrowserOnline(), "a request timeout must not pretend the browser is offline");

for (const fn of listeners.online || []) fn();
assert(isOnline(), "online event should restore request reachability");
assert(events.some((d) => d?.online === true), "online recovery should emit fc:net");

console.log("NET SMOKE PASS");
process.exit(0);
