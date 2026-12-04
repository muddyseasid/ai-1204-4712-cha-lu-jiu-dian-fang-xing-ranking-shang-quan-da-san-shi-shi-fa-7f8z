# 模块契约与接口规范（SPEC）

## 1. 流水线拓扑与依赖边界

本项目采用单向无环图（DAG）模块组织方式，跨模块调用严格限制为公开门面（`__init__.py`、`contracts.py`、`service.py`），禁止直接导入其他模块的内部算法实现文件：

```text
core.stay_ledger (SQLite WAL 账本)
       ▲
       │
M1 itinerary_norm
       │ (NormalizedItinerary)
       ▼
M2 rate_freshness
       │ (RateFreshnessBatch)
       ▼
M3 booking_scorer
       │ (BookingScoreBatch)
       ▼
M4 calibration_head
       │ (CalibrationBatch)
       ▼
M5 district_spread
       │ (DistrictSpreadResult)
       ▼
M6 policy_capper
       │ (PolicyCappingResult)
       ▼
M7 stay_reconciler ──▶ SQLite WAL reconciliation_receipts
```

## 2. 核心数据契约

### M1 `itinerary_norm`

- `ItineraryRequest`：`request_id`, `traveler_id`, `employee_grade`, `city_code`, `city_tier`, `target_district`, `check_in`, `check_out`, `rooms_needed`, `requested_slots`, `request_ts`
- `NormalizedItinerary`：包含半开夜间列表 `night_spans`（长度 `nights_count`）、`grade_cap_cny`、严格 Point-in-Time 聚合后的 `TravelerHistoryProfile` 以及诊断状态 `ItineraryDiagnostic`

### M2 `rate_freshness`

- `RawRoomOffer`：酒店与房型标识、所属连锁集团 `chain_group`、商圈 `district`、价位档 `tier`、每晚报价 `nightly_rate`、实时可售房量 `available_rooms`、半开有效期 `[valid_from, valid_until)`、观测时间戳 `observed_at` 与 `quote_ttl_sec`
- `RateFreshnessBatch`：包含 `rate_revision`、有效候选 `fresh_candidates`（携带衰减后 `freshness_score` 与 Welford `rate_z_score`）、过滤明细 `dropped_offers` 以及 `WelfordRateDistribution`

### M3 `booking_scorer`

- `ScoredHotelOffer`：携带自归一化 IPS 去偏转化率 `ips_debiased_conv`、价位契合分 `rate_value_score`、行程相关分 `relevance_score`、各通道名次 `channel_ranks`、融合得分 `rrf_score` 以及待校准 `raw_booking_logit`
- `BookingScoreBatch`：保证单条请求与批处理请求的逐项分数与名次完全一致

### M4 `calibration_head`

- `CalibratedOffer`：`uncalibrated_prob`、`calibrated_prob`、`temperature_used`、`ood_rejected`、`ood_reasons`
- `CalibrationBatch`：显式分离 `eligible_offers` 与 `ood_rejected_offers`，并可携带温度拟合报告 `CalibrationFitReport`（含校准前后 ECE 与 NLL）

### M5 `district_spread`

- `DiversifiedOffer`：`rank_position`、`mmr_score`、`window_max_similarity`、`diversity_relaxed`
- `DiversityMetrics`：`distinct_chains`、`distinct_districts`、`chain_coverage_ratio`、`district_entropy`、`max_consecutive_chain`、`relaxed_slots`
- `SpreadConfig.max_hotel_in_window`（默认 1）：同一物理酒店 `hotel_id` 在滑窗内允许出现的最大房型数，即「单店只留一间、同店多房型不连占」的硬约束；库存稀疏无法满足时与品牌/商圈上限一同进入放宽分支并标记

### M6 `policy_capper`

- `TravelPolicyRule`：`rule_id`, `rule_type`, `scope_type`, `scope_value`, `action`, `priority`, `cap_override`, `reason`
- `RuleDecision`：`allowed`, `verdict`, `winning_rule_id`, `winning_priority`, `effective_cap_cny`, `matched_rule_ids`, `advisories`, `boost_applied`
- `AllocatedHotelSlot`：在档位与决策之外新增 `spread_relaxed`（滑窗打散放宽展位）与 `single_hotel_relaxed`（单店只留一间放宽展位），放宽展位在最终榜单显式标出
- `FinalSpreadGuard`：差标补位落定后的最终榜单守卫审计，含 `same_hotel_streak_guarded`、`max_consecutive_hotel`、`single_hotel_relaxed_slots`、`spread_relaxed_slots`、`quota_priority_relaxations`、基于最终榜单重算的 `final_metrics` 与 `relaxation_reasons`
- `PolicyCappingResult`：`policy_version`, `requested_total_slots`, `target_tier_slots`（严格满足总和守恒）, `actual_tier_slots`, `allocated_slots`, `blocked_decisions`, `final_spread_guard`

### M7 `stay_reconciler`

- `ReconciliationReceipt`：`receipt_id`, `policy_version`, `rate_revision`, `quota_conserved`, `passed_all_checks`, `findings`, `diff`（与历史回执的版本与上下榜对比）, `digest`（SHA-256 校验摘要）, `final_slate_audit`
- `FinalSlateAudit`：**按最终榜单结果重算**的商圈熵值 `district_entropy`、品牌覆盖 `chain_coverage_ratio`、商圈/品牌/酒店去重数、同店连排 `max_consecutive_hotel` 与 `same_hotel_streak_guarded`、档位核验 `tier_verified`（实际档位计数与目标配额一致性）及两类放宽展位计数

## 3. HTTP API 规范

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/healthz` | 返回服务健康状态与 SQLite WAL 账本当前策略版本、房态修订号 |
| `GET` | `/routes` | 返回全部已注册路由列表 |
| `GET` | `/api/policy/active` | 返回当前生效策略版本与全部规则 |
| `POST` | `/api/policy/update` | 发布新版本企业差旅策略并设为生效状态 |
| `POST` | `/api/rates/update` | 批量写入实时房态/房价快照并递增 `rate_revision` |
| `POST` | `/api/rank` | 支持单条 `{"request": ...}` 或批量 `{"requests": [...]}` 精排与对账 |
| `GET` | `/api/reconcile/receipts` | 按时间倒序查询持久化对账回执（支持 `limit` 参数） |

## 4. 补位后最终榜单打散与业务取舍

差旅排序先做商圈/品牌打散，再由差标剔除禁订超标房源并补档位配额；差标拦截与提权补位会让同品牌、同商圈、同店房型挤成连排。系统按以下规则收口：

1. **单店只留一间**：M5 滑窗与 M6 配额选房均以 `hotel_id` 去重，同一酒店默认只保留一间，避免单店刷屏并藏掉低价/异店备选。
2. **补位后再打散**：M6 在档位配额补齐后，对**最终榜单成员**（不增删 offer）执行一次约束感知 MMR 重排，守住同店多房型不得连占前列。
3. **放宽展位标出**：库存稀疏无法满足滑窗硬上限时放宽约束，对应展位写入 `spread_relaxed` / `single_hotel_relaxed`，并在 `FinalSpreadGuard.relaxation_reasons` 与对账 findings 留痕。
4. **冲突取舍（业务条件优先）**：当补齐档位配额与守住打散冲突时，**优先保证档位配额守恒**，其次放宽打散/单店约束；此时同店连排降级为 `SAME_HOTEL_STREAK_RELAXED`（WARN，不阻断 `passed_all_checks`），无记录的意外连排才报 `SAME_HOTEL_STREAK_VIOLATION`（ERROR）。
5. **对账按最终榜单重算**：回执的商圈熵值、品牌覆盖、同店连排与档位核验全部基于最终榜单而非 M5 中间序，并纳入 SHA-256 摘要与 SQLite WAL 持久化。

## 5. 退化与异常兜底策略

1. **非正入住窗**：`check_out <= check_in` 时标记 `valid_stay_window=False`，下游不推荐任何不合法房型并输出可读对账告警。
2. **未来日志混入**：`booked_at > request_ts` 的订房记录在特征提取前彻底过滤，并计入 `future_records_excluded`。
3. **全同价零方差**：Welford 标准差 `<= 1e-12` 时返回 `rate_z_score=0.0` 与 `zero_variance_guarded=True`，杜绝除零与 `NaN`。
4. **OOD 异常报价与未知房型**：在校准层显式标记 `ood_rejected=True` 并移出候选池，确保不进入最终推荐坑位。
5. **稀疏同集团/同店库存**：滑窗 MMR 与最终榜单守卫在无可选异集团/异店候选时自动放宽窗口硬上限并记录 `diversity_relaxed` / `spread_relaxed`，避免错误丢弃合法合规房型。
