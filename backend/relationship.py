"""关系模型：从真实互动推出阶段，只升不降。

信号都是可数的事实（消息、通话、活跃天数、共同经历），不衡量"语言能力"，
所以不存在"宣称你会了"的问题。阶段先驱动朋友的行为，是否显示由上层决定。

里程碑绑共同经历（events），不绑消息条数：刷 500 句 "hi" 不该变成朋友。
"""

import math

# (键, 最低分, 最少活跃天数, 必须发生的共同经历)
STAGES = (
    ("new", 0.00, 0, ()),
    ("familiar", 0.25, 2, ()),
    ("close", 0.50, 7, ("call",)),
    ("old_friend", 0.72, 30, ("call",)),
)

# 饱和尺度：到这个量级才接近满分，之后收益递减
TEXTS_SCALE = 120
CALLS_SCALE = 6
DAYS_SCALE = 30
EVENTS_SCALE = 4


def score(texts=0, calls=0, days=0, events=0):
    sat = lambda n, k: 1 - math.exp(-max(0, n) / k)
    return (0.50 * sat(texts, TEXTS_SCALE)
            + 0.20 * sat(calls, CALLS_SCALE)
            + 0.20 * sat(days, DAYS_SCALE)
            + 0.10 * min(1.0, max(0, events) / EVENTS_SCALE))


def _index(texts=0, calls=0, days=0, events=()):
    ev = set(events)
    s = score(texts, calls, days, len(ev))
    idx = 0
    for i, (_, need, day_need, must) in enumerate(STAGES):
        if s >= need and days >= day_need and set(must) <= ev:
            idx = i
    return idx


def stage(texts=0, calls=0, days=0, events=()):
    return STAGES[_index(texts, calls, days, events)][0]


def derive(texts=0, calls=0, days=0, events=()):
    """给上层用的完整结果：分数、阶段、序号、下一个阶段。"""
    i = _index(texts, calls, days, events)
    return {"score": round(score(texts, calls, days, len(set(events))), 3),
            "stage": STAGES[i][0], "index": i,
            "next": STAGES[i + 1][0] if i + 1 < len(STAGES) else ""}
