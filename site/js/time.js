export function fmtRowTime(ts) {
  const d = new Date(ts), now = new Date();
  const gap = Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate())
    - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
  if (gap === 0) return `${d.getHours()}:${String(d.getMinutes()).padStart(2, "0")}`;
  if (gap === 1) return "昨天";
  if (gap > 0 && gap < 7) return `周${"日一二三四五六"[d.getDay()]}`;
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}
