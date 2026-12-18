// 朋友圈：global canon + 当前用户 overlay；文字、点赞、评论都在这里。
import { el } from "./dom.js?v=1";
import { loadContacts } from "./personas.js?v=20261218-01";
import { fmtRowTime } from "./time.js?v=1";
import { api, isBrowserOnline } from "./net.js?v=2";

const DEFAULT_AVATAR = "assets/npc-cat.webp";

export function initMoments() {
  const list = document.getElementById("moment-list");
  const form = document.getElementById("moment-form");
  const input = document.getElementById("moment-input");
  const send = document.getElementById("moment-send");
  const openBtn = document.getElementById("moment-compose-open");
  const cancelBtn = document.getElementById("moment-compose-cancel");
  const coverAvatar = document.getElementById("moment-me-av");
  const coverName = document.getElementById("moment-me-name");
  let peoplePromise = null;
  let viewer = { name: "You", avatar: DEFAULT_AVATAR };
  let loading = false;
  let failures = 0;
  let pollTimer = 0;
  let lastPublished = 0;
  let lightbox = null;
  let lbImages = [];
  let lbIndex = 0;
  let lbSwiped = false;
  function showLightboxImage() {
    lightbox.querySelector(".moment-lightbox__img").src =
      `/media/${encodeURIComponent(lbImages[lbIndex])}`;
  }
  function moveLightbox(delta) {
    if (lbImages.length < 2) return;
    lbIndex = (lbIndex + delta + lbImages.length) % lbImages.length;
    showLightboxImage();
  }
  function openLightbox(images, index) {
    lbImages = images;
    lbIndex = index;
    if (!lightbox) {
      lightbox = el("div", "moment-lightbox");
      const big = el("img", "moment-lightbox__img");
      let touchX = 0;
      lightbox.addEventListener("touchstart", (e) => {
        touchX = e.changedTouches?.[0]?.clientX ?? 0;
      }, { passive: true });
      lightbox.addEventListener("touchend", (e) => {
        const dx = (e.changedTouches?.[0]?.clientX ?? touchX) - touchX;
        if (Math.abs(dx) > 40) {
          lbSwiped = true;
          setTimeout(() => { lbSwiped = false; }, 300);
          moveLightbox(dx < 0 ? 1 : -1);
        }
      }, { passive: true });
      lightbox.append(big);
      lightbox.addEventListener("click", () => {
        if (!lbSwiped) lightbox.hidden = true;
      });
      document.body.append(lightbox);
      document.addEventListener("keydown", (e) => {
        if (lightbox.hidden) return;
        if (e.key === "Escape") lightbox.hidden = true;
        if (e.key === "ArrowLeft") moveLightbox(-1);
        if (e.key === "ArrowRight") moveLightbox(1);
      });
    }
    showLightboxImage();
    lightbox.hidden = false;
  }
  const moreBtn = document.createElement("button");
  moreBtn.className = "moment-more";
  moreBtn.textContent = "加载更多";
  moreBtn.hidden = true;

  async function refresh() {
    if (!list || loading) return;
    if (!isBrowserOnline()) return;
    loading = true;
    try {
      const [{ data }, people] = await Promise.all([
        api("/moments", { cache: "no-store", timeout: 12000, retries: 1 }),
        (peoplePromise ??= loadContacts()).catch(() => []),
      ]);
      if (!data || !Array.isArray(data.moments)) throw new Error("动态数据格式不对");
      failures = 0;
      if (data.viewer) {
        viewer = { ...data.viewer, avatar: data.viewer.avatar || DEFAULT_AVATAR };
        renderCover();
      }

      // 重渲染前收起草稿，画完再放回，避免把正在写的评论冲掉。
      const drafts = new Map();
      for (const c of list.querySelectorAll(".moment")) {
        const i = c.querySelector(".moment__reply-input");
        if (i?.value.trim()) drafts.set(c.dataset.id, i.value);
      }
      list.replaceChildren();
      const byUnit = new Map((people || []).map((p) => [p.id, p]));
      const rows = data.moments;
      if (!rows.length) {
        list.append(el("p", "moment-empty", "今天很安静。"));
        moreBtn.hidden = true;
        return;
      }
      for (const m of rows) list.append(card(m, byUnit));
      for (const c of list.querySelectorAll(".moment")) {
        const v = drafts.get(c.dataset.id);
        if (!v) continue;
        const r = c.querySelector(".moment__reply"), i = c.querySelector(".moment__reply-input");
        if (r && i) { r.hidden = false; i.value = v; }
      }
      lastPublished = rows[rows.length - 1].published_at || 0;
      moreBtn.hidden = rows.length < 20;
      if (!moreBtn.parentElement) list.parentNode?.insertBefore?.(moreBtn, list.nextSibling);
    } catch (e) {
      if (e.status === 401) return;
      failures += 1;
      if (!list.children.length) {
        list.replaceChildren(el("p", "moment-empty", "加载失败，稍后再试。"));
      }
    } finally {
      loading = false;
    }
  }

  function author(unit, byUnit) {
    if (unit === "me") return viewer;
    return byUnit.get(unit) || { name: unit, avatar: "" };
  }

  function renderCover() {
    if (coverName) coverName.textContent = viewer.name;
    if (coverAvatar) coverAvatar.src = viewer.avatar || DEFAULT_AVATAR;
  }

  openBtn?.addEventListener("click", () => {
    if (!form) return;
    form.hidden = false;
    input?.focus();
  });
  cancelBtn?.addEventListener("click", () => {
    if (form) form.hidden = true;
  });
  renderCover();
  moreBtn.addEventListener("click", async () => {
    if (loading || !lastPublished) return;
    loading = true;
    moreBtn.disabled = true;
    moreBtn.textContent = "加载中…";
    try {
      const { data } = await api(`/moments?before=${lastPublished}&limit=20`, {
        cache: "no-store", timeout: 12000, retries: 1,
      });
      if (!data || !Array.isArray(data.moments)) throw new Error("动态数据格式不对");
      const rows = data.moments;
      const people = await (peoplePromise ??= loadContacts()).catch(() => []);
      const byUnit = new Map((people || []).map((p) => [p.id, p]));
      for (const m of rows) list.append(card(m, byUnit));
      if (rows.length) lastPublished = rows[rows.length - 1].published_at || lastPublished;
      moreBtn.hidden = rows.length < 20;
    } catch (e) {
      if (e.status !== 401) notify(e.message || "加载失败");
    } finally {
      loading = false;
      moreBtn.disabled = false;
      moreBtn.textContent = "加载更多";
    }
  });

  function card(m, byUnit) {
    const p = author(m.unit, byUnit);
    const node = el("article", "moment");
    node.dataset.id = m.id;
    node.append(avatar(p), body(m, byUnit, p));
    return node;
  }

  function body(m, byUnit, p) {
    const box = el("div", "moment__body");
    box.append(
      el("b", "moment__name", p.name),
      el("p", "moment__text", m.text),
    );
    const images = Array.isArray(m.images) ? m.images.slice(0, 4) : [];
    if (images.length) {
      const grid = el("div", "moment__images");
      grid.dataset.count = String(images.length);
      images.forEach((id, idx) => {
        const img = el("img", "moment__img");
        img.src = `/media/${encodeURIComponent(id)}`;
        img.alt = "";
        img.loading = "lazy";
        img.addEventListener("click", () => openLightbox(images, idx));
        grid.append(img);
      });
      box.append(grid);
    }

    const reactions = Array.isArray(m.reactions) ? m.reactions : [];
    const likes = reactions.filter((r) => r.kind === "like");
    const comments = reactions.filter((r) => r.kind === "comment");

    const foot = el("div", "moment__foot");
    const time = el("i", "moment__time", fmtRowTime(m.published_at));
    time.dateTime = new Date(m.published_at).toISOString();

    const like = el("button", "moment__like", m.liked ? "♥" : "♡");
    like.type = "button";
    like.setAttribute("aria-label", m.liked ? "Unlike" : "Like");
    like.setAttribute("aria-pressed", String(!!m.liked));
    like.addEventListener("click", async () => {
      like.disabled = true;
      try {
        await sendJson(`/moments/${encodeURIComponent(m.id)}/like`, {});
        await refresh();
      } catch (e) {
        if (e.status !== 401) notify(e.message || "点赞失败");
      } finally { like.disabled = false; }
    });

    const toggle = el("button", "moment__act", "评论");
    toggle.type = "button";
    const actions = el("div", "moment__actions");
    actions.append(like, toggle);
    foot.append(time, actions);

    const inter = el("div", "moment__inter");
    if (likes.length) {
      const names = likes.slice(0, 6).map((r) => author(r.actor, byUnit).name);
      inter.append(el("p", "moment__likes", `♥ ${names.join("，")}`));
    }
    if (comments.length) {
      const lines = el("div", "moment__comments");
      for (const r of comments) {
        const row = el("div", "moment__comment");
        row.append(el("b", "", author(r.actor, byUnit).name), el("span", "", r.text));
        lines.append(row);
      }
      inter.append(lines);
    }
    inter.hidden = !likes.length && !comments.length;

    const reply = el("form", "moment__reply");
    reply.hidden = true;
    const replyInput = el("input", "moment__reply-input");
    replyInput.type = "text";
    replyInput.placeholder = "写条评论…";
    replyInput.maxLength = 500;
    const replySend = el("button", "moment__reply-send", "发送");
    replySend.type = "submit";
    reply.append(replyInput, replySend);
    reply.addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = replyInput.value.trim();
      if (!text) return;
      replySend.disabled = true;
      try {
        await sendJson(`/moments/${encodeURIComponent(m.id)}/comment`, { text });
        replyInput.value = "";
        reply.hidden = true;
        await refresh();
      } catch (e) {
        replySend.disabled = false;
        if (e.status !== 401) notify(e.message || "评论失败");
      }
    });
    toggle.addEventListener("click", () => {
      reply.hidden = !reply.hidden;
      if (!reply.hidden) replyInput.focus();
    });

    box.append(foot, inter, reply);
    return box;
  }

  function notify(text) {
    const n = el("p", "moment-empty moment-notice", text);
    list.prepend(n);
    setTimeout(() => n.remove(), 4000);
  }

  async function sendJson(url, payload) {
    const { data } = await api(url, { method: "POST", body: payload, timeout: 15000 });
    return data;
  }

  form?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    send.disabled = true;
    try {
      await sendJson("/moments", { text });
      input.value = "";
      if (form) form.hidden = true;
      send.disabled = false;
      await refresh();
    } catch (e) {
      send.disabled = false;
      if (e.status !== 401) notify(e.message || "发布失败");
    }
  });

  function schedulePoll(delay = 20000) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      const view = document.getElementById("view-moments");
      const active = document.visibilityState === "visible" && view && !view.hidden;
      const editing = (form && !form.hidden) || document.activeElement?.closest?.(".moment__reply");
      const offline = !isBrowserOnline();
      if (active && !editing && !offline && !loading) await refresh();
      schedulePoll(failures ? Math.min(120000, 20000 * 2 ** Math.min(failures - 1, 3)) : 20000);
    }, delay);
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    const view = document.getElementById("view-moments");
    if (view && !view.hidden) refresh();
  });
  schedulePoll();

  return { refresh };
}

function avatar(p) {
  if (p.avatar) {
    const img = el("img", "moment__av");
    img.src = p.avatar;
    img.alt = "";
    img.loading = "lazy";
    return img;
  }
  return el("span", "moment__av moment__av--letter", (p.name || "?").slice(0, 1).toUpperCase());
}
