# 难度曲线设计（Difficulty Curve）

> 状态：已实现（`backend/learner.py` + `worker.py` 的 `level_tick`）。
> 一句话：把「读水平」放后台慢慢估，「说话」每一句按当前档位硬约束；词汇是刀，长度不是。

## 1. 标尺（按中国学习者）

三档，默认最低档：

| 档 | 含义 | 约束方式 |
| --- | --- | --- |
| **K** | 纯小学 | 硬白名单（约 560 小学词 + 人名/数字），禁 slang / idiom / 短语动词；长度不限 |
| **J** | 初中 | 软约束：日常词、简单时态、无 slang/idiom |
| **H** | 高中以上 | 软约束：自然清楚、无 slang/idiom |

水平是**账号全局**的（不分 persona）。

## 2. 读水平（后台慢环 `level_tick`）

- 每条新消息 `ensure_job("ltick:<user>", due=now)`；攒够 `MIN_NEW=3` 条新发言才真的估一次。
- 用一个便宜的 flash 模型读最近 ~20 条用户发言，输出：CEFR 档 + 置信度 + 卡住的词 + 一句建议。
- 映射**故意压低**：A0/A1/A2 → K；B1/B2 → J；C1 → H。
- 合并规则：单次最多移动一档、置信度 <0.5 不动；卡词并入 `recycle`，建议并入 `note`。
- 估完即 `finish`（不再定时空转）；下一条消息再唤醒。状态存 R2 `{user}/learner.json`。

## 3. 说话（每句注入档位规格）

`learner.render(state)` 拼进 persona 的 system prompt（文字聊天和语音通话都走
`_persona_system`）。K 档把整张白名单写进提示：「只能用这些词，词不够就换说法或
用表内词解释」。J/H 只给软约束。

## 4. 硬兜底（只对文字）

回复生成后 `learner.off_list(reply, PRIMARY)` 逐词比对白名单（处理缩写/复数/过去式
等变形，放行人名与数字）。发现超纲词（`grind`/`trim`/`gonna`…）就用
`prompts/simplify.md` 把整句用表内词重写再发，保持原意与原语气。

- 语音是实时音频，无法事后改写，只能靠第 3 步的硬指令约束。

## 5. 对话内即时反应

`prompts/text_style.md` 的「Reading the room」：用户露出没跟上信号（`what?`、答非
所问、长停顿后短句）时，NPC 用自己的话更简单地说一遍；明显懂了就不重复。

## 6. 调参入口

- `backend/learner.py`：`PRIMARY` 词表、CEFR→档位映射、`MIN_NEW`、置信度阈值、
  `render()` 措辞。
- `prompts/learner.md`：分析模型输出格式。
- `prompts/simplify.md`：简化重写指令。

## 7. 已知边界

- 语音无硬兜底（只有提示约束）。
- 慢环有滞后（攒够 3 条 + 下一次 drain），会话内即时适配靠「Reading the room」。
- J/H 软约束，尚无硬词表。
