// Fiona's Class：读 /practice/plan，把 12 个 Unit 当作她课堂里的主题。
import { el } from "./dom.js?v=1";
import { api } from "./net.js?v=2";

const CHAPTERS = {
  survival: { label: "从这里开始", level: "A2" },
  expression: { label: "工作实战", level: "B1" },
};

export function initClass({ back, backTopic, showTopic, call }) {
  const body = document.getElementById("class-body");
  const backBtn = document.getElementById("class-back");
  const topicBody = document.getElementById("class-topic-body");
  const topicKicker = document.getElementById("class-topic-kicker");
  const topicBack = document.getElementById("class-topic-back");
  const topicCall = document.getElementById("class-topic-call");
  backBtn?.addEventListener("click", back);
  topicBack?.addEventListener("click", backTopic);
  let topic = null;

  topicCall?.addEventListener("click", () => { if (topic) call(topic.id); });

  async function refresh() {
    try {
      const { data } = await api("/practice/plan", { timeout: 12000, retries: 1 });
      if (!data || typeof data !== "object") throw new Error("课堂数据格式不对");
      render(data);
    } catch (e) {
      if (e.status === 401) return;
      if (body.children.length) return; // 失败保留已经画好的课程内容，下次再刷新
      body.replaceChildren();
      body.append(el("p", "class-empty", `课堂加载失败：${e.message || "网络不可用"}`));
    }
  }

  function render(data) {
    body.replaceChildren();

    const intro = el("section", "class-intro");
    intro.append(
      el("p", "class-intro__label", "From Fiona"),
      el("p", "class-intro__text", data.intro
        || "I'm an English teacher. Pick a topic and we'll talk for five minutes."),
      el("p", "class-intro__sign", data.last?.title
        ? `上次：${data.last.title} — Fiona` : "— Fiona"),
    );

    const topics = el("div", "class-topics");
    const units = data.units || [];
    for (const [chapter, meta] of Object.entries(CHAPTERS)) {
      const group = units.filter((u) => u.chapter === chapter);
      if (!group.length) continue;
      topics.append(el("h2", "class-section", meta.label));
      for (const u of group) topics.append(topicRow(u));
    }
    body.append(intro, topics);
  }

  function topicRow(u) {
    const btn = el("button", "class-topic");
    btn.type = "button";
    const text = el("span", "class-topic__text");
    text.append(el("b", "", u.title), el("i", "", u.can_do));
    const chev = el("span", "class-topic__chev", "›");
    chev.setAttribute("aria-hidden", "true");
    const meta = u.n >= 1 ? `5 分钟 · 练过 ${u.n} 次` : "5 分钟 · 语音";
    btn.append(text, el("span", "class-topic__meta", meta), chev);
    btn.addEventListener("click", () => openTopic(u));
    return btn;
  }

  function openTopic(u) {
    topic = u;
    const level = CHAPTERS[u.chapter]?.level || "A2";
    topicKicker.textContent = `第 ${lessonNo(u.id)} 课 · ${level} · 5 分钟`;
    topicBody.replaceChildren();
    topicBody.dataset.chapter = u.chapter || "expression";

    const lesson = u.lesson || {};
    const outcomes = lesson.outcomes || [];
    const questions = lesson.questions || [];
    const phrases = lesson.phrases || [];

    const hero = el("section", "class-topic-hero");
    const meta = el("div", "class-topic-hero__top");
    meta.append(
      el("p", "class-topic-hero__label", "今天的场景"),
      el("span", "class-topic-hero__badge", `${level} · 5 min`),
    );
    hero.append(
      meta,
      el("h1", "class-topic-hero__title", u.title),
      el("p", "class-topic-hero__scene", lesson.scene || u.can_do),
    );

    if (outcomes.length) {
      const list = el("ul", "class-topic-outcomes");
      for (const outcome of outcomes) {
        const li = el("li");
        const check = el("span", "class-topic-check", "✓");
        check.setAttribute("aria-hidden", "true");
        li.append(check, el("span", "", outcome));
        list.append(li);
      }
      hero.append(el("p", "class-topic-outcomes-label", "这节课你能做到"), list);
    }
    topicBody.append(hero);

    if (questions.length) {
      const sec = section("Fiona 会这样问", "?");
      const list = el("ol", "class-questions");
      for (const [i, question] of questions.entries()) {
        const li = el("li");
        li.append(el("span", "class-question__no", String(i + 1)), el("span", "", question));
        list.append(li);
      }
      sec.append(list);
      topicBody.append(sec);
    }

    if (phrases.length) {
      const sec = section("可以借用的表达", "“");
      const list = el("div", "class-phrase-list");
      for (const phrase of phrases) {
        const card = el("article", "class-phrase");
        card.append(el("b", "class-phrase__text", phrase.text));
        if (phrase.note) card.append(el("p", "class-phrase__note", phrase.note));
        if (phrase.example) {
          card.append(el("p", "class-phrase__example", `“${phrase.example}”`));
        }
        list.append(card);
      }
      sec.append(list);
      topicBody.append(sec);
    }

    if (lesson.challenge || lesson.prep) {
      const card = el("section", "class-topic-challenge");
      if (lesson.challenge) {
        card.append(
          el("p", "class-topic-challenge__label", "你的 5 分钟挑战"),
          el("p", "class-topic-challenge__text", lesson.challenge),
        );
      }
      if (lesson.prep) {
        const prep = el("div", "class-topic-challenge__prep");
        prep.append(el("span", "", "打电话前"), el("p", "", lesson.prep));
        card.append(prep);
      }
      topicBody.append(card);
    }

    showTopic();
  }

  function section(title, mark) {
    const node = el("section", "class-topic-section");
    const head = el("div", "class-topic-section__head");
    const icon = el("span", "class-topic-section__mark", mark);
    icon.setAttribute("aria-hidden", "true");
    head.append(icon, el("h2", "", title));
    node.append(head);
    return node;
  }

  return { refresh };
}

function lessonNo(id) {
  return String(id).replace("unit-", "");
}
