# 1.4.1 — 2026-10-15

- 接入裕瑞账户今日与近 7 天 Token 汇总，不统计费用。
- 查询失败保留原日期旧值；凭据只存本机，不进入缓存或仓库。

# Changelog

## 1.4.0 — 2026-09-26

- Add configurable monthly billing-cycle analytics with main/subagent attribution and per-model reasoning-effort breakdowns.
- Estimate Standard API-equivalent token costs using verified rates; retain unknown prices and distinguish partial projections from full-cycle forecasts.
- Add daily cost trends, recent-hour usage pace, an optional comparison budget, searchable/filterable tables, and CSV/JSON exports of the current selection.
- Deduplicate response and cumulative usage events, exclude inherited agent history, and preserve missing cache/model metadata as unknown.
- Document local-log coverage, non-billing estimates, pricing sources, and independently implemented interaction references; add cycle, attribution, pricing, and forecast tests.

## 1.3.2 — 2026-09-20

- Keep today's local token counter visible and updating even when an official daily total is delayed or cached.
- Display the official reported total separately with a delay notice; preserve official totals in the seven-day chart.
- Show separate quota and local read times, updating the local timestamp after each token scan.
- Add Windows GUI regression coverage for growing local totals, stale official totals, midnight, missing logs, partial reads, and zero usage.

## 1.3.1 — 2026-09-15

- Fix a native Windows crash when choosing an IQ category: update scores in place and preserve the menu across account refreshes.
- Keep UI cleanup on the main thread when quitting during background reads.
- Cancel closed details/trend window timers and release their callbacks on the UI thread.
- Add synthetic Windows GUI regressions for native menu selection, dialog cleanup, and exit during pending reads.

## 1.3.0 — 2026-09-14

- Prefer official Codex daily token totals and preserve service date labels.
- Keep current-day local estimates visibly separate and exclude them from official totals.
- Show unavailable historical days explicitly; retain stale official data without affecting quota reads.
- Keep cache-hit rates and DeepSeek token details scoped to local logs.

## 1.2.0 — 2026-09-14

- Add separate seven-day local token charts for Codex and DeepSeek, with midnight rollover and live updates.
- Add optional Windows low-quota notifications with persistent deduplication and stale-data guards.
- Show local daily cache-hit percentage beside Codex and DeepSeek token totals and in usage details.
- Use all input tokens as the denominator; show unknown for zero input or incomplete data.

## 1.1.0 — 2026-09-14

- Read-only Codex reset-credit count and expiry details.
- Local daily Codex and DeepSeek/Claude Code token counters, refreshed every ten seconds.
- Input, output and included cache-hit breakdown in a live details window.
- Incremental log reading with duplicate handling and local-midnight rollover.
- Explicit local-only scope and unavailable/partial data states.

## 1.0.0 — 2026-09-14

- Windows tray panel with manual and five-minute automatic refresh.
- Codex account quota and local reset countdown.
- DeepSeek API balance using existing Claude Code configuration.
- Codex Radar scores for Astra, Sol, Terra and Luna, with three benchmark views.
- Explicit stale-data states, local caching, and always-on-top mode.
