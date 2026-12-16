import { isStandalone, isIOSTab } from "./platform.js?v=1";

const KEY = "fluentchat:intro:v1";

const SLIDES = [
  {
    en: "Chat with your virtual friends.",
    zh: "在日常闲聊里，从磕磕绊绊，到说得流利。",
    art: `<img class="intro__icon" src="assets/FluentChat.png" alt="">`,
  },
  {
    en: "Leo texts first.",
    zh: "不用你先开口，Leo 会主动来找你。",
    art: `<div class="intro__push"><span class="intro__push-app">FluentChat · 现在</span><b>Leo</b><p>Yo — you around? just saw something weird.</p></div>`,
  },
  {
    en: "Talk, then get a little better.",
    zh: "随便聊，聊完有几句话点评，慢慢就好一点。",
    art: `<div class="intro__talk"><div class="intro__talk-row"><img class="intro__av-lg" src="assets/contacts/sam/avatar.png" alt=""><span><b>Sam</b><i>语音通话 · 00:42</i></span></div><div class="intro__review"><p class="intro__review-label">点评</p><p class="intro__review-text">清楚自然。下次试试 “I take the bus to work”。</p></div></div>`,
  },
  {
    en: "Talk with friends. Practise with Fiona's Class.",
    zh: "想随便聊就找朋友；想练一个话题，就上 Fiona 的五分钟小课。",
    art: `<div class="intro__class"><img class="intro__av-lg" src="assets/contacts/Fiona/avatar.png" alt=""><div class="intro__rows"><span><b>Meet Me</b><i>5 分钟 · 语音</i></span><span><b>At Work</b><i>5 分钟 · 语音</i></span></div></div>`,
  },
];

const installSlide = (zh, art) => ({ en: "Put Leo on your Home Screen.", zh, art });
const INSTALL = installSlide(
  "点「分享」→「添加到主屏幕」→ 从图标打开。通知只有在主屏里才有。",
  `<div class="intro__push"><span class="intro__push-app">Safari</span><b>分享 → 添加到主屏幕</b><p>Leo 的锁屏消息需要主屏 web app。</p></div>`);
const ANDROID_INSTALL = installSlide(
  "装成 App，Leo 的通知才收得到。",
  `<div class="intro__push" data-install role="button" tabindex="0"><span class="intro__push-app">FluentChat</span><b>安装到主屏幕</b><p>点这里，几秒钟装好。</p></div>`);

let deferredPrompt = null;
globalThis.addEventListener?.("beforeinstallprompt", (e) => { e.preventDefault(); deferredPrompt = e; });
const canInstall = () => !!deferredPrompt && /android/i.test(navigator.userAgent) && !isStandalone();

export function maybeShowIntro() {
  try { if (localStorage.getItem(KEY)) return Promise.resolve(); } catch {}
  // 已装主屏：只给一屏概览，不重复整段引导；标签页里在末尾补一页安装提示。
  const slides = isStandalone() ? SLIDES.slice(0, 1)
    : canInstall() ? [...SLIDES, ANDROID_INSTALL]
    : isIOSTab() ? [...SLIDES, INSTALL]
    : SLIDES;
  return new Promise((resolve) => {
    const root = document.createElement("section");
    root.className = "intro";
    root.setAttribute("role", "dialog");
    root.setAttribute("aria-label", "Welcome");
    root.innerHTML = `
      <button class="intro__skip" type="button">跳过</button>
      <div class="intro__body">
        ${slides.map((s, i) => `
          <div class="intro__slide${i === 0 ? " is-active intro__slide--cover" : ""}">
            ${s.art}
            <h2 class="intro__en">${s.en}</h2>
            <p class="intro__zh">${s.zh}</p>
          </div>`).join("")}
      </div>
      <div class="intro__foot">
        <div class="intro__dots" aria-hidden="true">${slides.map((_, i) => `<i class="${i === 0 ? "is-on" : ""}"></i>`).join("")}</div>
        <p class="intro__hint"></p>
      </div>`;
    document.body.append(root);

    let i = 0;
    const slideEls = [...root.querySelectorAll(".intro__slide")];
    const dots = [...root.querySelectorAll(".intro__dots i")];
    const hint = root.querySelector(".intro__hint");

    const go = (n) => {
      i = n;
      slideEls.forEach((s, k) => {
        s.classList.toggle("is-active", k === i);
        s.setAttribute("aria-hidden", String(k !== i));
      });
      dots.forEach((d, k) => d.classList.toggle("is-on", k === i));
      hint.textContent = i === slides.length - 1 ? "轻点开始" : "左右滑动或轻点";
    };
    go(0);

    const finish = () => {
      try { localStorage.setItem(KEY, "1"); } catch {}
      root.remove();
      resolve();
    };
    const next = () => { if (i < slides.length - 1) go(i + 1); else finish(); };
    const prev = () => { if (i > 0) go(i - 1); };
    const install = async () => {
      const p = deferredPrompt;
      if (!p) return next();
      p.prompt();
      try { await p.userChoice; } catch {}
      deferredPrompt = null;
      finish();
    };

    let swiped = false;
    let x0 = 0;
    root.addEventListener("touchstart", (e) => { x0 = e.touches[0].clientX; }, { passive: true });
    root.addEventListener("touchend", (e) => {
      const dx = e.changedTouches[0].clientX - x0;
      if (Math.abs(dx) < 40) return;
      swiped = true;
      setTimeout(() => { swiped = false; }, 400);
      if (dx < 0) next(); else prev();
    });
    root.addEventListener("click", (e) => {
      if (swiped) { swiped = false; return; }
      if (e.target.closest(".intro__skip")) return finish();
      if (e.target.closest("[data-install]")) return install();
      next();
    });
  });
}
