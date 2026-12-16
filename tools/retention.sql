-- 只读留存/激活指标。用法：wrangler d1 execute fluentchat --remote --json --command "$(grep -v '^--' tools/retention.sql)"
-- 天按 UTC+8 切：date(t/1000+28800,'unixepoch')。测试号过滤：排除 fctest_/probe_/cron_probe。
-- 1) cohort 留存：cohort=prefs.created_at 注册日；d1/d7=之后仍活跃的比例
WITH u AS (SELECT user, date(COALESCE(NULLIF(created_at,0), t0)/1000+28800,'unixepoch') d0
           FROM (SELECT p.user, p.created_at,
                        (SELECT MIN(t) FROM messages m WHERE m.user=p.user) t0
                 FROM prefs p)
           WHERE user NOT LIKE 'fctest_%' AND user NOT LIKE 'probe_%' AND user NOT LIKE 'cron_%'),
     a AS (SELECT DISTINCT user, date(t/1000+28800,'unixepoch') d FROM messages)
SELECT u.d0 cohort, COUNT(DISTINCT u.user) users,
  ROUND(1.0*COUNT(DISTINCT CASE WHEN a.d>u.d0 THEN a.user END)/COUNT(DISTINCT u.user),2) d1,
  ROUND(1.0*COUNT(DISTINCT CASE WHEN a.d>=date(u.d0,'+7 day') THEN a.user END)/COUNT(DISTINCT u.user),2) d7
FROM u LEFT JOIN a USING(user) GROUP BY u.d0 ORDER BY u.d0 DESC LIMIT 30;

-- 2) 激活漏斗：开口过 / 通话过 / 语音分钟 / 收到过主动消息
WITH me AS (SELECT user FROM messages WHERE role='me' AND hidden=0 GROUP BY user),
     call AS (SELECT user, SUM(dur) dur FROM messages WHERE kind='call' GROUP BY user),
     pro AS (SELECT DISTINCT user FROM jobs WHERE kind='proactive' AND state='done')
SELECT (SELECT COUNT(*) FROM me) texters, (SELECT COUNT(*) FROM call) callers,
       (SELECT COALESCE(SUM(dur),0)/60000 FROM call) call_min, (SELECT COUNT(*) FROM pro) proactive_users;

-- 3) 每日主动消息数
SELECT date(created_at/1000+28800,'unixepoch') day, COUNT(*) proactive
FROM jobs WHERE kind='proactive' AND state='done' GROUP BY day ORDER BY day DESC LIMIT 30;

-- 4) 每日开口数与人次
SELECT date(t/1000+28800,'unixepoch') day, COUNT(*) me_msgs, COUNT(DISTINCT user) users
FROM messages WHERE role='me' AND hidden=0 GROUP BY day ORDER BY day DESC LIMIT 30;
