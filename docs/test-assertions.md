# 测试断言清单

用途：网关测试套件的断言登记与覆盖统计管理。新增/修改测试方法时须同步登记本表，保持文档与代码一一对应。

运行方式：`.venv\Scripts\python.exe -m pytest tests/ -v`（离线运行：MockTransport/FakeAdapter 零真实网络，假时钟零真实等待，零真实 API Key）。

当前规模：39 个测试文件，246 个测试方法，全部通过。

| 编号 | 测试文件 | 测试方法 | 测试内容 | 断言点 |
|---|---|---|---|---|
| 1 | tests/contract/test_openai_adapter.py | test_text_delta_normalization | 普通文本 SSE delta 归一化 | ContentDelta 文本为 ["你","好"] 且顺序一致；末尾 Done(finish_reason="stop") |
| 2 | tests/contract/test_openai_adapter.py | test_finish_reason_mapping | finish_reason 归一化映射 | function_call→tool_calls；未知值→stop |
| 3 | tests/contract/test_openai_adapter.py | test_usage_present | 末包 usage 提取 | UsageEvent 恰好 1 个；prompt/completion/total=100/50/150；cached_tokens=20；reasoning_tokens=10 |
| 4 | tests/contract/test_openai_adapter.py | test_usage_absent | 无 usage 场景 | 事件流中无 UsageEvent |
| 5 | tests/contract/test_openai_adapter.py | test_rate_limit_429 | 429 错误映射与信息分级 | code=RATE_LIMITED；retry_after=2.0；layer=PROVIDER；message 为固定文案且不含供应商原文；detail 含 status=429 |
| 6 | tests/contract/test_openai_adapter.py | test_auth_401 | 401 错误映射 | code=AUTH_FAILED；message 为固定最小文案且不含供应商原文 |
| 7 | tests/contract/test_openai_adapter.py | test_provider_5xx | 500 错误映射 | code=PROVIDER_5XX |
| 8 | tests/contract/test_openai_adapter.py | test_timeout_mapped | 传输超时映射 | httpx.ReadTimeout → code=TIMEOUT、layer=TRANSPORT |
| 9 | tests/contract/test_openai_adapter.py | test_non_stream_synthesis | 非流式端点事件合成 | 上游请求 stream=False 且无 stream_options；事件序列类型为 MessageStart/ContentDelta/UsageEvent/Done；文本正确 |
| 10 | tests/contract/test_openai_adapter.py | test_provider_request_id | 供应商请求 ID 透传 | MessageStart.provider_request_id == 响应头 x-request-id |
| 11 | tests/contract/test_openai_adapter.py | test_token_param_mapping | token 参数名映射 | 请求体含 max_completion_tokens=100；不含 max_tokens/max_output_tokens |
| 12 | tests/contract/test_openai_adapter.py | test_utf8_across_chunks | 多字节字符跨 chunk 解码 | 聚合文本 "你好世界" 无乱码 |
| 13 | tests/unit/test_router.py | test_capability_filter_rejects | 能力过滤 | 缺 tools 端点被剔除；rejected step=capability 且 reason 含 tools；ordered 仅剩有能力端点 |
| 14 | tests/unit/test_router.py | test_scoring_order | 评分排序 | ordered 降序；首元素为高优先级低成本端点；score A > score B |
| 15 | tests/unit/test_router.py | test_tie_break_stable | 同分稳定决胜 | 同分时 ordered 保持配置顺序 [fake-a, fake-b] |
| 16 | tests/unit/test_router.py | test_circuit_open_filtered | 熔断策略过滤 | 熔断端点被剔除；rejected step=policy、reason=circuit_open |
| 17 | tests/unit/test_router.py | test_policy_version_recorded | 决策版本记录 | decision.policy_version == 配置 sha256 版本 |
| 18 | tests/unit/test_router.py | test_no_eligible_raises | 全拒（策略原因） | 抛 ALL_PROVIDERS_EXHAUSTED；detail.rejected 含全部 2 条明细 |
| 19 | tests/unit/test_router.py | test_unknown_alias | 未知别名 | 抛 UNKNOWN_MODEL_ALIAS |
| 20 | tests/unit/test_health.py | test_circuit_opens_after_threshold | 熔断阈值 | 4 次失败不熔断；第 5 次失败熔断；allow_request=False |
| 21 | tests/unit/test_health.py | test_cooldown_to_half_open | 冷却转半开 | 冷却 31s 后 status 自动转 HALF_OPEN |
| 22 | tests/unit/test_health.py | test_half_open_probe_success | 探测成功恢复 | 半开放行探测；探测成功回 HEALTHY |
| 23 | tests/unit/test_health.py | test_half_open_probe_failure | 探测失败重熔 | 探测失败回 CIRCUIT_OPEN；冷却重新计时（29s 时仍未恢复） |
| 24 | tests/unit/test_health.py | test_window_slides | 滑动窗口 | 窗口只统计最近 N 次：5 成功后 5 失败 → score=0.0 |
| 25 | tests/unit/test_health.py | test_score_default_without_samples | 无样本健康分 | 新端点 score=1.0 |
| 26 | tests/unit/test_retry_budget.py | test_non_retryable_single_call | 不可重试错误 | adapter 只被调用 1 次 |
| 27 | tests/unit/test_retry_budget.py | test_429_retry_within_budget | 429 预算内重试 | 调用 2 次成功；假 sleep 记录 == [2.0]（尊重 Retry-After） |
| 28 | tests/unit/test_retry_budget.py | test_backoff_exceeds_budget_stops | 退避超预算终止 | 退避序列 == [0.5]；fake-a 仅调用 2 次；fallback 到 fake-b 成功 |
| 29 | tests/unit/test_retry_budget.py | test_sdk_retry_disabled | 传输层无重试防回归 | client._transport 就是注入的 MockTransport（无重试包装） |
| 30 | tests/unit/test_retry_budget.py | test_attempts_recorded | 尝试逐次记录 | repo.attempts 数 == adapter 真实调用数（3）；attempt_no=[1,2,3]；失败跳记 layer_failed，成功跳为 None |
| 31 | tests/unit/test_retry_budget.py | test_fallback_exhausts_chain | 链耗尽 | 抛 ALL_PROVIDERS_EXHAUSTED；detail.fallback_chain == 完整双端点轨迹 |
| 32 | tests/unit/test_admission.py | test_global_limit | 全局并发上限 | 第 2 个获取抛 CONCURRENCY_LIMIT；detail.layer_hit=global |
| 33 | tests/unit/test_admission.py | test_tenant_rpm | 租户令牌桶 | 桶耗尽抛 CONCURRENCY_LIMIT；layer_hit=tenant_rpm |
| 34 | tests/unit/test_admission.py | test_provider_concurrency | 供应商并发上限 | 槽满抛 CONCURRENCY_LIMIT；layer_hit=provider_concurrency |
| 35 | tests/unit/test_admission.py | test_model_tpm | 模型 TPM 窗口 | 累计估算超限抛 CONCURRENCY_LIMIT；layer_hit=model_tpm |
| 36 | tests/unit/test_admission.py | test_release_restores_capacity | 释放语义 | release 后可再次获取；重复 release 幂等不报错 |
| 37 | tests/unit/test_admission.py | test_provider_only_acquire_no_double_count | 供应商槽独立计数 | acquire_provider 不占全局/租户配额；全局满时供应商槽仍可获取 |
| 38 | tests/unit/test_idempotency.py | test_replay_completed | 完成重放 | 同键同指纹返回同一记录、is_owner=False、status=completed、响应一致 |
| 39 | tests/unit/test_idempotency.py | test_conflict_409 | 指纹冲突 | 同键异指纹抛 IDEMPOTENCY_CONFLICT |
| 40 | tests/unit/test_idempotency.py | test_stream_key_rejected | 流式拒绝幂等键 | 抛 IDEMPOTENCY_STREAM_UNSUPPORTED |
| 41 | tests/unit/test_idempotency.py | test_single_flight_waits | 在途 single-flight | 非 owner 等待 waiter；complete 后等待者拿到同一响应 |
| 42 | tests/unit/test_idempotency.py | test_fail_releases_waiter | 失败释放等待者 | fail 后 status=failed；waiter 已完成且携带 DomainError |
| 43 | tests/unit/test_prompt_registry.py | test_load_bundles | 注册表加载 | basic@v1 与 structured@v1 均注册；每条带 content_hash |
| 44 | tests/unit/test_prompt_registry.py | test_underscore_dirs_skipped | 下划线目录跳过 | _demo/v1 不注册，注册表为空 |
| 45 | tests/unit/test_prompt_registry.py | test_immutable_hash_reject | 不可变校验 | 同版内容变更后重载抛 ValueError（manifest 机制） |
| 46 | tests/unit/test_prompt_registry.py | test_variables_missing_rejected | 缺必填变量 | 抛 PROMPT_VARIABLE_INVALID |
| 47 | tests/unit/test_prompt_registry.py | test_variables_overlength_rejected | 变量超长 | 超 maxLength 抛 PROMPT_VARIABLE_INVALID |
| 48 | tests/unit/test_prompt_registry.py | test_prompt_not_found | 未命中 | 抛 PROMPT_NOT_FOUND |
| 49 | tests/unit/test_renderer.py | test_strict_undefined_fails | 严格未定义 | 缺变量渲染抛 PROMPT_VARIABLE_INVALID |
| 50 | tests/unit/test_renderer.py | test_sandbox_blocks_attribute_access | 沙箱隔离 | 属性穿越（__class__.__mro__）被禁止并翻译为 PROMPT_VARIABLE_INVALID |
| 51 | tests/unit/test_renderer.py | test_variable_and_condition_render | 正常渲染 | 变量替换与条件分支结果正确；角色顺序保持 |
| 52 | tests/unit/test_cost.py | test_price_selected_by_date | 按日取价 | 2025-06 取 2025-01-01 条目；2026-02 取 2026-01-01 条目；早于全部条目返回 None |
| 53 | tests/unit/test_cost.py | test_cached_tokens_priced_separately | 缓存单独计价 | 常规输入/缓存/输出三项分项数值正确；total 为三项之和 |
| 54 | tests/unit/test_cost.py | test_no_price_returns_none | 无价不阻塞 | 无价格表或无用量均返回 None |
| 55 | tests/unit/test_cost.py | test_price_version_recorded | 价格版本冻结 | cost.price_version == "2026-01-01" |
| 56 | tests/unit/test_errors.py | test_http_map_complete | 映射完整性 | 所有 ErrorCode 成员都在 ERROR_HTTP_MAP 中且 (status, type) 合法 |
| 57 | tests/unit/test_errors.py | test_detail_not_in_client_body | 信息分级 | to_openai_body 不含 detail 内容 |
| 58 | tests/unit/test_errors.py | test_retryable_fallbackable_semantics | 集合语义 | TIMEOUT/RATE_LIMITED 可重试；AUTH_FAILED/L3 可 fallback 不可重试；SCHEMA_VIOLATION/INVALID_REQUEST 两者皆不可；RETRYABLE ⊆ FALLBACKABLE |
| 59 | tests/streaming/test_gate_stream.py | test_first_delta_triggers_ttft | TTFT 打点 | 首个业务 delta 触发 on_ttft 恰好 1 次 |
| 60 | tests/streaming/test_gate_stream.py | test_event_order_preserved | 顺序保持 | 事件类型序列与源一致；终态 COMPLETED |
| 61 | tests/streaming/test_gate_stream.py | test_client_disconnect_cancels | 取消传播 | GeneratorExit → 终态 CANCELLED；上游 aclose 被调用 |
| 62 | tests/streaming/test_gate_stream.py | test_terminal_unique | 终态唯一 | 二次/三次 transition 返回 False；状态保持首次写入 |
| 63 | tests/streaming/test_gate_stream.py | test_no_retry_after_first_chunk | 首 chunk 后不重试 | 中途失败产出 ErrorEvent 终止；adapter 只调用 1 次 |
| 64 | tests/streaming/test_gate_stream.py | test_backpressure_pull_based | 拉取背压 | 逐条拉取时生产者不超前产出（计数 == 已拉取数） |
| 65 | tests/streaming/test_gate_stream.py | test_usage_collected_once | 聚合 usage | collect 结果 usage 只计一次且数值正确 |
| 66 | tests/streaming/test_gate_stream.py | test_ttft_timeout_raises | TTFT 超时 | 首 delta 超 ttft_timeout 抛 TIMEOUT |
| 67 | tests/structured/test_structured_output.py | test_valid_json_passes | 合法 JSON | 本地校验返回 None（通过） |
| 68 | tests/structured/test_structured_output.py | test_fenced_json_extracted | fence 提取 | ```json 围栏剥离后校验通过；非 fence 原样返回 |
| 69 | tests/structured/test_structured_output.py | test_invalid_json_triggers_repair | 语法错误修复 | 非流式经 _repair_loop 修复；adapter 调用 2 次；最终内容合法 |
| 70 | tests/structured/test_structured_output.py | test_type_error_triggers_repair | 类型错误检出 | 校验返回非 None 错误摘要 |
| 71 | tests/structured/test_structured_output.py | test_missing_field_triggers_repair | 缺字段检出 | 校验返回含字段名的错误摘要 |
| 72 | tests/structured/test_structured_output.py | test_extra_field_respects_schema | 额外字段语义 | additionalProperties:false → 失败；未声明 → 放行 |
| 73 | tests/structured/test_structured_output.py | test_repair_once_succeeds | 修复一次成功 | 第二次调用 request_id 带 -repair-1 后缀；结果通过校验 |
| 74 | tests/structured/test_structured_output.py | test_repair_exhausted_fails | 修复耗尽 | 抛 SCHEMA_VIOLATION；调用 3 次（原始+2 修复）；不退回未校验内容 |
| 75 | tests/structured/test_structured_output.py | test_stream_notice_then_repair | 流式修复通知 | 事件序列含 Notice(reason=schema_repair) 且其后出现修复后的完整文本增量 |
| 76 | tests/observability/test_trace.py | test_success_trace_complete | 成功 Trace 九维度 | 关联标识/路由/用量/延迟/可靠性/终态/错误/成本/决策记录全部字段正确 |
| 77 | tests/observability/test_trace.py | test_retry_trace_complete | 重试 Trace | 重试成功 Trace 完整；attempts=2；retry_count=1 |
| 78 | tests/observability/test_trace.py | test_fallback_trace_complete | fallback Trace | 两端点各一份 Trace；失败份记 error_code；成功份 resolved_model 为第二端点、fallback_chain 完整 |
| 79 | tests/observability/test_trace.py | test_failure_trace_exists | 失败 Trace | 最终失败仍落 Trace；error_code=auth_failed；terminal_state=failed；error_http_status=502 |
| 80 | tests/observability/test_trace.py | test_requested_and_resolved_recorded | 双模型记录 | requested_model=agent-fast；resolved_model=fake-a/model-x |
| 81 | tests/observability/test_trace.py | test_cost_frozen_with_price_version | 成本冻结 | cost.price_version="2026-01-01"；total_cost>0 |
| 82 | tests/observability/test_trace.py | test_no_secret_in_logs | 密钥不泄露 | caplog 中不含 API Key 与 Bearer 明文 |
| 83 | tests/observability/test_trace.py | test_metrics_label_whitelist | 标签白名单 | 四个指标的标签集合均为白名单字段 |
| 84 | tests/integration/test_chat_api.py | test_chat_non_stream_200 | 非流式全链路 | 200；content 正确；model=resolved_model；usage 正确 |
| 85 | tests/integration/test_chat_api.py | test_chat_stream_sse | 流式 SSE | 200；含 chat.completion.chunk 与文本增量；以 data: [DONE] 结束 |
| 86 | tests/integration/test_chat_api.py | test_unsupported_params_listed | 不支持字段 | 400；code=unsupported_parameter；unsupported_params 含 logprobs |
| 87 | tests/integration/test_chat_api.py | test_capability_gap_400 | 能力缺口 | 400；code=unsupported_capability |
| 88 | tests/integration/test_chat_api.py | test_prompt_messages_conflict_400 | 双内容源冲突 | 400；code=prompt_conflict |
| 89 | tests/integration/test_chat_api.py | test_idempotent_replay | 幂等重放 | 同键同指纹第二次返回同一响应；adapter 调用次数不增加（==1） |
| 90 | tests/integration/test_chat_api.py | test_idempotent_conflict_409 | 幂等冲突 | 同键异指纹 409；code=idempotency_conflict |
| 91 | tests/integration/test_chat_api.py | test_rate_limit_429 | 许可限流 | 429；code=concurrency_limit；响应头 Retry-After=1.0 |
| 92 | tests/integration/test_chat_api.py | test_auth_401 | 鉴权失败 | 配置 Key 后无 Authorization → 401；code=invalid_api_key |
| 93 | tests/integration/test_chat_api.py | test_models_list | 模型列表 | GET /v1/models 返回 200 且 object=list |
| 94 | tests/unit/test_l3_classification.py | test_missing_choices_classified | 缺 choices 分类 | code=MISSING_CHOICES；layer=PROTOCOL；stage=VALIDATE_OUTPUT；原始摘要进 detail；retryable=False、fallbackable=True；message 无原文 |
| 95 | tests/unit/test_l3_classification.py | test_unknown_event_classified | 未知事件分类 | code=UNKNOWN_EVENT；layer=PROTOCOL；stage=GENERATION；事件摘要进 detail；message 无原文 |
| 96 | tests/unit/test_l3_classification.py | test_malformed_chunk_classified | 畸形 chunk 分类 | code=MALFORMED_CHUNK；layer=PROTOCOL；stage=GENERATION；原始行进 detail；message 无原文 |
| 97 | tests/unit/test_validation_rules.py | test_regex_pass_and_fail | regex 通过/违规 | "123" 通过；"abc" 违规 |
| 98 | tests/unit/test_validation_rules.py | test_regex_fullmatch_semantics | regex 全串匹配 | "12a"/"abc123" 部分匹配均记违规 |
| 99 | tests/unit/test_validation_rules.py | test_regex_with_path_extraction | regex 路径提取 | {"score":"85"} 通过；{"score":"abc"} 违规 |
| 100 | tests/unit/test_validation_rules.py | test_enum_pass_and_fail | enum 通过/违规 | 值在 values 内通过、不在违规 |
| 101 | tests/unit/test_validation_rules.py | test_closed_enum_strict_rejection | closed_enum 严格相等 | " positive " 通过（strip）；"positive extra"/"unknown" 违规 |
| 102 | tests/unit/test_validation_rules.py | test_business_rule_range | range 操作符 | 区间内通过；越界违规；非数值违规且摘要含 "not numeric" |
| 103 | tests/unit/test_validation_rules.py | test_business_rule_compare | compare 操作符 | gte 满足通过、不满足违规 |
| 104 | tests/unit/test_validation_rules.py | test_business_rule_cross_field | cross_field 操作符 | a>b 通过；a<b 违规 |
| 105 | tests/unit/test_validation_manager.py | test_load_and_register | 加载注册 | get 命中；content_hash 16 位；hashes() 正确 |
| 106 | tests/unit/test_validation_manager.py | test_dir_name_mismatch_rejected | 目录名一致性 | rules.yaml name 与目录不一致抛 ValueError（"不一致"） |
| 107 | tests/unit/test_validation_manager.py | test_duplicate_registration_rejected | 重复注册拒绝 | 同 name+version 二次注册抛 ValueError（"重复注册"） |
| 108 | tests/unit/test_validation_manager.py | test_underscore_dirs_skipped | 下划线跳过 | _demo/v1 不注册，hashes() 为空 |
| 109 | tests/unit/test_validation_manager.py | test_immutable_hash_rejected | hash 不可变 | 同版内容变更后重载抛 ValueError（"不可变"） |
| 110 | tests/unit/test_validation_manager.py | test_unknown_operator_rejected_at_load | 未知操作符 fail-fast | compare op=between 加载期抛 ValueError（"未知比较操作符"） |
| 111 | tests/unit/test_validation_manager.py | test_missing_directory_returns_empty | 目录不存在 | 返回空注册表，hashes() 为空 |
| 112 | tests/unit/test_semantic_validator.py | test_multi_rule_aggregation | 多规则聚合 | "MAYBE" 触发 2 条违规（verdict_enum/verdict_with_score）；ruleset 标签匹配 name@version#16hex |
| 113 | tests/unit/test_semantic_validator.py | test_extraction_failure_recorded_as_violation | 提取失败记违规 | path 未命中 → 1 条违规且摘要含 "rule execution failed"，不抛出 |
| 114 | tests/unit/test_semantic_validator.py | test_truncate_raises_business_rule_violation | truncate 触发语义错误 | code=BUSINESS_RULE_VIOLATION；layer=SEMANTIC；retryable/fallbackable=False；message 无明细；Trace 含 semantic_ruleset 与违规摘要 |
| 115 | tests/integration/test_semantic_rules.py | test_audit_only_passes_with_violation_logged | audit_only 放行 | 200 且内容原样返回；Trace 含规则集引用与 verdict_with_score 违规摘要 |
| 116 | tests/integration/test_semantic_rules.py | test_truncate_returns_422 | truncate 拒绝 | 422；code=business_rule_violation；响应体不含输出原文 |
| 117 | tests/integration/test_semantic_rules.py | test_stream_truncate_emits_error_event | 流式 truncate 终止 | SSE 含 business_rule_violation 错误事件；adapter 仅调用 1 次（不重试） |
| 118 | tests/unit/test_responses_encoder.py | test_full_frame_sequence | 帧序列快照 | 9 帧完整序列（created→item.added→part.added→delta×2→text.done→part.done→item.done→completed）；delta 与聚合 text 正确；completed 含 id/status/model |
| 119 | tests/unit/test_responses_encoder.py | test_usage_cached_into_completed | usage 缓存并入 | UsageEvent 不单独发帧；completed.usage 数值与 cached/reasoning 细目完整 |
| 120 | tests/unit/test_responses_encoder.py | test_tool_call_delta_frame | 工具调用增量帧 | function_call_arguments.delta 帧 item_id/output_index/delta 关联正确 |
| 121 | tests/unit/test_responses_encoder.py | test_notice_comment_line | Notice 注释行 | 恰好 1 行 ": " 前缀注释；payload 含 reason/attempt |
| 122 | tests/unit/test_responses_encoder.py | test_error_event_minimal_message | ErrorEvent 信息分级 | failed 帧为末帧（终止）；error 仅 code+message 两键，detail 不外发；status=failed |
| 123 | tests/unit/test_responses_encoder.py | test_from_domain_matches_completed_structure | 结构一致性 | from_domain 与 completed 帧 response 在 id/object/status/model/output/usage 六字段一致 |
| 124 | tests/integration/test_responses_api.py | test_responses_stream_sse | 流式端到端 | 200；SSE 含 created/output_text.delta/completed 与输出文本 |
| 125 | tests/integration/test_responses_api.py | test_responses_non_stream_json | 非流式 JSON | status=completed；model=resolved；output[0].content[0].text 正确；usage 细目完整 |
| 126 | tests/integration/test_responses_api.py | test_capability_gap_bridged | api_shape 桥接（契约更新） | 别名链仅 chat 端点：Responses 请求桥接成功 200（原断言 400 unsupported_capability），上游收到 ChatRequest |
| 127 | tests/integration/test_responses_api.py | test_unsupported_params_listed | 不支持字段 | 400 unsupported_parameter；store/background 全量列出 |
| 128 | tests/integration/test_responses_api.py | test_idempotent_replay | 幂等重放 | 同键同指纹两次响应一致；adapter 仅调用 1 次 |
| 129 | tests/integration/test_responses_api.py | test_idempotent_conflict_409 | 幂等冲突 | 同键异指纹 409 idempotency_conflict |
| 130 | tests/integration/test_responses_api.py | test_stream_with_idempotency_key_400 | 流式带键拒绝 | 400 idempotency_stream_unsupported |
| 131 | tests/unit/test_storage_wiring.py | test_no_database_url_memory_mode | 无 DATABASE_URL 降级 | get_session_factory() 为 None；gateway 审计 repo 为 None |
| 132 | tests/unit/test_storage_wiring.py | test_database_url_pg_mode | 有 DATABASE_URL 装配 | 会话工厂非 None；gateway 审计 repo 为 PgAuditRepo（不发起真实连接） |
| 133 | tests/unit/test_storage_wiring.py | test_tenant_identity_wired_to_admission | 租户身份接线 | engine.chat(tenant_key="key:7") 后许可控制含该租户桶 |
| 134 | tests/unit/test_auth_db_mode.py | test_db_key_hit_200_and_tenant_wired | DB 命中放行 | 有效 Key 200；request.state 租户身份 key:{id} 生效于许可控制 |
| 135 | tests/unit/test_auth_db_mode.py | test_missing_key_401 | 无 Key 拒绝 | DB 模式无 Authorization → 401 invalid_api_key |
| 136 | tests/unit/test_auth_db_mode.py | test_unknown_key_401 | 哈希未命中 | 错误 Key → 401 |
| 137 | tests/unit/test_auth_db_mode.py | test_inactive_key_401 | 停用拒绝 | is_active=False → 401 |
| 138 | tests/unit/test_admin_keys.py | test_create_returns_plaintext_once | 明文仅首次 | 201 返回 gw- 前缀明文；库中只存 sha256 哈希且不含明文 |
| 139 | tests/unit/test_admin_keys.py | test_list_excludes_hash | 列表不含哈希 | 列表项字段集合为 {id,name,rate_limit,is_active} |
| 140 | tests/unit/test_admin_keys.py | test_deactivate_takes_effect | 停用生效 | deactivate 返回 is_active=False；DB 模式 lookup 拒绝该 Key |
| 141 | tests/unit/test_admin_keys.py | test_admin_disabled_404 | 接口关闭 | 未配置 GATEWAY_ADMIN_KEY → 404 |
| 142 | tests/unit/test_admin_keys.py | test_wrong_admin_key_401 | 引导 Key 校验 | X-Admin-Key 不匹配 → 401 |
| 143 | tests/unit/test_pg_idempotency.py | test_replay_completed | PG 重放 | 同键同指纹重放响应与 provider_request_id；is_owner=False |
| 144 | tests/unit/test_pg_idempotency.py | test_conflict_409 | PG 冲突 | 同键异指纹 409 |
| 145 | tests/unit/test_pg_idempotency.py | test_stream_key_rejected | PG 流式拒绝 | 流式带键 400 IDEMPOTENCY_STREAM_UNSUPPORTED |
| 146 | tests/unit/test_pg_idempotency.py | test_single_flight_waits_for_owner | PG single-flight | 非 owner 轮询等待，owner 完成后重放同一响应 |
| 147 | tests/unit/test_pg_idempotency.py | test_failed_releases_retry | PG 失败释放 | owner 行 failed 后同键删旧行重新成为 owner |
| 148 | tests/unit/test_pg_idempotency.py | test_expired_lazy_cleanup | TTL 惰性清理 | 过期行读取时删除，过期键按新键注册 |
| 149 | tests/unit/test_health_probe.py | test_probe_success_recovers_from_open | 探测成功恢复 | 熔断中 record_probe(True) → HEALTHY；allow_request=True；last_probe_ok=True |
| 150 | tests/unit/test_health_probe.py | test_probe_failure_resets_cooldown | 探测失败重置冷却 | 失败回执后仍熔断；重置后 29s 仍熔断、满 30s 转半开 |
| 151 | tests/unit/test_health_probe.py | test_probe_metadata_recorded | 探测元数据 | last_probe_at/last_probe_ok 随回执更新、无探测为 None；探测不进滑窗（score 口径不变） |
| 152 | tests/unit/test_prober.py | test_no_open_circuits_zero_requests | 空转零请求 | 无熔断端点 tick 后 HTTP 请求数 == 0 |
| 153 | tests/unit/test_prober.py | test_probe_success_closes_circuit | 探测成功关闸 | 2xx 后 allow_request=True；请求 URL 为 {base_url}/models 且带 Bearer 头 |
| 154 | tests/unit/test_prober.py | test_probe_failure_keeps_open | 探测失败保持 | 503 后仍 CIRCUIT_OPEN；last_probe_ok=False |
| 155 | tests/unit/test_prober.py | test_probe_timeout_goes_failure_path | 探测超时路径 | ReadTimeout → 失败路径保持熔断 |
| 156 | tests/unit/test_prober.py | test_healthy_endpoint_never_probed | 健康端点零探测 | 无熔断时健康 provider 零探测调用 |
| 157 | tests/unit/test_prober.py | test_run_loop_ticks_per_interval | 主循环间隔 | 3 次 tick；假 sleep 序列 == 3 个 interval；取消退出 |
| 158 | tests/unit/test_prober.py | test_probe_disabled_by_default | 默认关闭 | ProbeCfg/HealthCfg.probe 的 enabled 默认 False |
| 159 | tests/unit/test_prober.py | test_probe_produces_no_audit | 资源边界 | 探测后审计 repo 三类记录全空 |
| 160 | tests/integration/test_health_api.py | test_providers_snapshot_structure | 快照结构 | 成功调用后端点 healthy/score=1.0；探测元数据为 null |
| 161 | tests/integration/test_health_api.py | test_providers_snapshot_reflects_circuit | 熔断反映 | 连续失败后双端点 status=circuit_open、score=0.0 |
| 162 | tests/unit/test_dotenv_loading.py | test_env_file_loaded | .env 加载生效 | tmp .env 写入后 load_dotenv 返回 True 且变量进入 os.environ |
| 163 | tests/unit/test_dotenv_loading.py | test_real_env_takes_precedence | 真实 env 优先 | 同名变量已存在时 .env 值不覆盖（override=False） |
| 164 | tests/unit/test_dotenv_loading.py | test_missing_env_file_silent | 缺文件静默 | load_dotenv 返回 False 不报错，变量不注入 |
| 165 | tests/unit/test_admin_keys.py | test_admin_bypasses_bearer_in_db_mode | 管理面独立引导 | DB 模式空表（无任何合法 Bearer）时仅凭 X-Admin-Key 创建首把 Key 返回 201 |
| 166 | tests/unit/test_models_api.py | test_models_lists_aliases | 别名列举 | 200；object=list；data 两条 id 正确；object=model、owned_by=fast-llm-gateway、created 为 int |
| 167 | tests/unit/test_models_api.py | test_models_hides_upstream | 上游信息隐藏 | 响应文本不含上游真实模型名（glm-4.6/k3.1-pro）与供应商名（openai/moonshot） |
| 168 | tests/unit/test_model_guard.py | test_empty_model_rejected_l1 | 空 model L1 拒绝 | 400 invalid_request_error 且 params 含 model |
| 169 | tests/unit/test_model_guard.py | test_unknown_alias_stream_normal_error | 未知别名流式正常异常 | 非 200 JSON 错误体（非 ASGI 裸崩），code=unknown_model_alias |
| 171 | tests/unit/test_model_guard.py | test_to_sse_catches_domain_error | to_sse DomainError 兜底 | 输出含 event: error 帧且以 data: [DONE] 结尾 |
| 172 | tests/unit/test_stream_escapes.py | test_protocol_error_normalized_to_domain_error | 传输异常归一化 | LocalProtocolError → DomainError(CONNECT_ERROR, TRANSPORT)，非裸异常穿透 |
| 173 | tests/unit/test_stream_escapes.py | test_missing_api_key_named_in_error | 空 Key 前置报错 | DomainError(AUTH_FAILED) 且 message 含缺失环境变量名 |
| 174 | tests/unit/test_stream_escapes.py | test_gate_stream_normalizes_foreign_exception | gate_stream 防御层 | 首事件前裸异常→DomainError 上抛不占终态；首事件后→ErrorEvent+FAILED |
| 175 | tests/unit/test_stream_escapes.py | test_end_to_end_exhaustion_emits_sse_error | 端到端耗尽留痕 | 重试/fallback 全失败后 attempts≥2 + SSE error 帧 + [DONE] |
| 176 | tests/unit/test_model_guard.py | test_domain_error_handler_logs_detail | detail 进日志不进客户端 | warning 记录含 detail= 与 last_error 根因；响应体不含 detail |
| 177 | tests/unit/test_model_guard.py | test_attempt_record_carries_error_message | AttemptRecord 根因留痕 | 失败跳 error_message 带根因文本；超长消息截断 500 字符 |
| 178 | tests/unit/test_model_guard.py | test_attempt_error_detail_json_truncated | AttemptRecord detail 留痕 | error_detail 为 err.detail 的 JSON（含上游 body）；超长截断 1000 |
| 179 | tests/unit/test_model_guard.py | test_trace_error_detail_with_code | Trace detail 与错误码同存 | 失败端点 TraceRecord.error_code + error_detail（含上游 body）同时写入 |
| 180 | tests/unit/test_model_guard.py | test_attempt_failure_warning_logs_detail | 每跳失败 warning 带 detail | caplog 捕获 attempt failed 记录，含 code/provider/上游根因 |
| 181 | tests/unit/test_model_guard.py | test_exhausted_error_carries_last_detail | 耗尽错误携带原始 detail | ALL_PROVIDERS_EXHAUSTED 的 detail.last_error.detail == 最后一跳 err.detail |
| 182 | tests/unit/test_reasoning_stream.py | test_adapter_parses_reasoning_chunk | 思维链 chunk 解析 | reasoning_content → ReasoningDelta 先于 ContentDelta 产出（先想后答序） |
| 183 | tests/unit/test_reasoning_stream.py | test_to_sse_encodes_reasoning_delta | 思维链出站编码 | delta.reasoning_content 携带文本且 content 为 null |
| 184 | tests/unit/test_reasoning_stream.py | test_gate_stream_reasoning_counts_as_alive | 思维链=存活信号 | 首个 ReasoningDelta 打点 TTFT 并锁端点，后续失败转 ErrorEvent+FAILED |
| 185 | tests/unit/test_reasoning_stream.py | test_collect_ignores_reasoning | 聚合忽略思维链 | collect 结果 content 只含回答文本 |
| 186 | tests/unit/test_reasoning_stream.py | test_reasoning_config_field_removed | reasoning 死字段清理 | YAML 残留 extra=ignore 静默丢弃；Capabilities 无 reasoning 属性 |
| 187 | tests/unit/test_reasoning_stream.py | test_trace_records_reasoning_separately | 思维链独立落 traces | reasoning_content 为聚合思维链、content 仅含回答（互不混入） |
| 188 | tests/unit/test_reasoning_stream.py | test_reasoning_content_store_none | none 档同等生效 | store_content=none 时 reasoning_content 与 content 均为 None |
| 189 | tests/unit/test_reasoning_stream.py | test_reasoning_content_masked | masked 档脱敏 | 思维链中 sk-* 被脱敏为 *** 且原串不出现 |
| 190 | tests/unit/test_responses_adapter.py | test_full_text_lifecycle | 文本生命周期映射 | created→MessageStart、delta×2→ContentDelta、completed→UsageEvent+Done(stop) |
| 191 | tests/unit/test_responses_adapter.py | test_reasoning_summary_delta | 思维链主通道 | reasoning_summary_text.delta → ReasoningDelta |
| 192 | tests/unit/test_responses_adapter.py | test_function_call_two_phase | 工具调用两阶段关联 | added 登记 + arguments.delta 按 item_id 回填；index=output_index；finish=tool_calls |
| 193 | tests/unit/test_responses_adapter.py | test_incomplete_maps_length | incomplete 映射 | max_output_tokens → Done(length) + UsageEvent |
| 194 | tests/unit/test_responses_adapter.py | test_failed_maps_rate_limit | failed 错误映射 | rate_limit_exceeded → RATE_LIMITED，原始错误进 detail |
| 195 | tests/unit/test_responses_adapter.py | test_unknown_events_ignored | 非封闭集合 | 未知 type 与无 type 行静默忽略，主流程不受影响 |
| 196 | tests/unit/test_responses_adapter.py | test_usage_mapping | usage 映射 | input/output/total + cached/reasoning 四值正确 |
| 197 | tests/unit/test_responses_adapter.py | test_once_fallback_synthesis | 非流式兜底合成 | reasoning/message/function_call items → ReasoningDelta/ContentDelta/ToolCallDelta 序列 |
| 198 | tests/unit/test_responses_adapter.py | test_engine_responses_end_to_end | 引擎端到端 | Responses 能力端点 engine.responses() 聚合 AssistantResult（content/usage 正确） |
| 199 | tests/structured/test_structured_output.py | test_json_object_invalid_rejected | json_object 非法 JSON 拒绝 | parse-only 校验失败进修复，耗尽抛 schema_violation |
| 200 | tests/structured/test_structured_output.py | test_json_object_empty_rejected | json_object 空正文拒绝 | 空白正文校验失败进修复，耗尽抛 schema_violation |
| 201 | tests/structured/test_structured_output.py | test_stream_fenced_json_normalized | 流式交付规范化 | Notice(output_normalized) + 规范化 ContentDelta（无围栏），终态 completed |
| 202 | tests/structured/test_structured_output.py | test_nonstream_fenced_json_normalized | 非流式交付规范化 | 正文为规范化 JSON（无围栏），Adapter 仅调用 1 次（不进修复） |
| 203 | tests/structured/test_structured_output.py | test_clean_json_untouched | 干净 JSON 零扰动 | 无 Notice，流式/非流式正文原样交付 |
| 204 | tests/unit/test_stream_escapes.py | test_truncated_after_content_emits_error_event | 断流已流出口径 | 无 Done 耗尽 → ErrorEvent(upstream_truncated) + 终态 failed |
| 205 | tests/unit/test_stream_escapes.py | test_truncated_before_content_raises_retryable | 断流未流出口径 | UPSTREAM_TRUNCATED 上抛且 retryable=True，不占终态 |
| 206 | tests/unit/test_stream_escapes.py | test_done_marker_synthesizes_terminal | [DONE] 合成终结事件 | 无 finish chunk 时合成 Done(stop)，终态 COMPLETED 不误判断流 |
| 207 | tests/unit/test_tpm_admission.py | test_tpm_third_acquire_rejected | TPM 窗口超限拒绝 | 40/40/40 第三次 acquire 抛 CONCURRENCY_LIMIT 且 layer_hit=model_tpm |
| 208 | tests/unit/test_tpm_admission.py | test_tpm_per_alias_isolated | 模型独立限流 | 别名 A 撞 TPM 后别名 B 正常 acquire |
| 209 | tests/unit/test_tpm_admission.py | test_tpm_window_slides | TPM 窗口滑动 | 推进 61s 后旧记录滑出，可再 acquire |
| 210 | tests/unit/test_tpm_admission.py | test_reconcile_tpm_replaces_estimate | TPM 对账回填 | reconcile 后该笔估算变实际值；未知 call_id/别名静默跳过 |
| 211 | tests/unit/test_tpm_admission.py | test_engine_wires_estimate_and_reconcile | 引擎 TPM 接线 | acquire 带非零 estimated_tokens+call_id；UsageEvent 触发 reconcile 传 total_tokens |
| 212 | tests/unit/test_tpm_admission.py | test_tenant_rpm_lazy_hot_update | RPM 懒式热更新 | 覆盖变更原地更新速率/容量，令牌钳制不清零；改回默认同理生效 |
| 213 | tests/unit/test_tpm_admission.py | test_tenant_rpm_unchanged_no_update | RPM 未变零更新 | 连续 acquire 不触发 update：桶对象同一、令牌正常消耗、无重建 |
| 214 | tests/unit/test_rejection_and_trace.py | test_rejected_429_writes_trace | 许可拒绝审计留痕 | RPM 拒绝 → REJECTED trace（无端点、error_code=concurrency_limit、HTTP 429、usage NULL） |
| 215 | tests/unit/test_rejection_and_trace.py | test_fallback_success_rejected_then_final | 主 429 备成功双 trace | 主 failed（rate_limited、usage NULL）+ 备 completed；无端点级 rejected |
| 216 | tests/unit/test_rejection_and_trace.py | test_transport_error_no_fallback_no_rejected | 单端点传输错单 trace | 仅 1 条 failed trace（非 rejected），error_detail 无残留 |
| 217 | tests/unit/test_rejection_and_trace.py | test_failed_trace_total_ms_positive | 失败 trace 兜底打点 | 失败路径 total_ms > 0（done=终结时刻），终态 failed |
| 218 | tests/unit/test_rejection_and_trace.py | test_nonstream_write_once_failed_then_repair | 非流式 write-once | 首轮 (failed,failed) + 修复轮 (completed,passed)，修复成功交付 |
| 219 | tests/unit/test_rejection_and_trace.py | test_nonstream_repair_exhausted_write_once | 修复耗尽逐轮留痕 | 原始+2 修复共 3 次调用、3 条 (failed,failed) trace，零重复成功记录 |
| 220 | tests/unit/test_rejection_and_trace.py | test_upstream_4xx_code_and_http_map | UPSTREAM_4XX 契约 | HTTP 400/invalid_request_error、不重试不 fallback、文案与 detail 透传 |
| 221 | tests/unit/test_responses_encoder.py | test_reasoning_full_frame_sequence | 思维链流全序列 | created → reasoning added/part added/delta×2 → part done/item done（全文）→ message added(index=1)/part added/delta → 收尾四帧 → completed.output=[reasoning(全文), message]，reasoning id={rid}-rs |
| 222 | tests/unit/test_responses_encoder.py | test_no_reasoning_regression | 无思维链回归 | message item index=0，帧序列与修复前一致（仅开启帧推迟到首个 ContentDelta），completed.output 仅 message |
| 223 | tests/unit/test_responses_encoder.py | test_reasoning_only_no_content | 仅思维链无正文 | reasoning 于 Done 处收尾（全文）+ 空 message item 开闭 + completed 形状完整 |
| 224 | tests/unit/test_responses_encoder.py | test_interleaved_content_before_reasoning | 交错免疫 | ContentDelta 先于 ReasoningDelta：message 开 index=0、reasoning 懒开启 index=1，各帧 output_index 一致，completed.output=[reasoning, message] |
| 225 | tests/unit/test_protocol_bridge.py | test_chat_to_responses_bridge | chat→responses 桥接 | responses-only 端点收到翻译后 ResponsesRequest（messages→input、instructions=None、参数直映、request_id 保留） |
| 226 | tests/unit/test_protocol_bridge.py | test_responses_to_chat_bridge | responses→chat 桥接 | chat-only 端点收到 ChatRequest（instructions→system 前置、input 列表直映） |
| 227 | tests/unit/test_protocol_bridge.py | test_native_preferred_over_bridge | 原生优先 | 双协议端点 chat 请求走 chat_stream，responses_stream 零调用 |
| 228 | tests/unit/test_protocol_bridge.py | test_api_shape_no_longer_hard_reject | api_shape 门控解除 | 仅 responses 端点正常路由 chat 请求；tools 真缺口仍拒（ALL_PROVIDERS_EXHAUSTED，回归） |
| 229 | tests/unit/test_protocol_bridge.py | test_str_input_bridged_to_user_message | str input 桥接 | input:str → messages=[user]，instructions→system 前置；反向 messages 直映不拆 instructions |
| 230 | tests/unit/test_protocol_bridge.py | test_bridged_streaming_end_to_end | 桥接流式端到端 | chat 流式 → responses-only 端点 → SSE 完整（chunk + [DONE] 终结） |
| 231 | tests/integration/test_responses_api.py | test_text_format_json_object_accepted | text.format 放行 | json_object 档不再 L1 拒绝，200 出参 |
| 232 | tests/integration/test_responses_api.py | test_text_format_json_schema_requires_name_and_schema | json_schema 必填校验 | 缺 name/schema → 400 |
| 233 | tests/unit/test_responses_structured.py | test_text_format_domain_mapping | 领域映射 | 扁平 text.format → 嵌套 ResponseFormat（name/schema/strict/description 入 dict）；text 档不产出 |
| 234 | tests/unit/test_responses_structured.py | test_adapter_payload_text_format_flat | adapter 载荷 | text.format 扁平结构，name 缺省 output、strict 透传、json_object 仅 type |
| 235 | tests/integration/test_responses_api.py | test_text_format_capability_gate | 结构化能力门 | json_schema=none + json_object → 400；json_schema 档非 NATIVE → 400 |
| 236 | tests/unit/test_responses_structured.py | test_responses_write_once_failed_trace | responses write-once | 非流式非法 JSON → trace failed/failed + SCHEMA_VIOLATION（repair 关） |
| 237 | tests/unit/test_responses_structured.py | test_responses_repair_connected | responses 修复接通 | 修复成功交付；chat 形态修复请求经桥接回 responses 上游；failed→passed 双 trace |
| 238 | tests/unit/test_responses_structured.py | test_translate_format_roundtrip | 翻译互映 | response_format ↔ text_format 双向桥接往返一致；无格式双向 None |
| 239 | tests/integration/test_front_door_audit.py | test_unknown_alias_rejected_audited | 未知别名留痕 | UNKNOWN_MODEL_ALIAS + 恰 1 条 REJECTED（无端点、400）+ route_decisions 零新增 |
| 240 | tests/integration/test_front_door_audit.py | test_capability_exhausted_rejected_audited | 能力全拒绝留痕 | UNSUPPORTED_CAPABILITY + 1 条 REJECTED + route_decisions 恰 1 条（候选全 capability rejected） |
| 241 | tests/integration/test_front_door_audit.py | test_prompt_not_found_rejection_audited | 模板未注册留痕 | 400 prompt_not_found + 恰 1 条 REJECTED（requested_model 取 body.model） |
| 242 | tests/integration/test_front_door_audit.py | test_prompt_variable_invalid_rejection_audited | 模板变量缺失留痕 | 400 prompt_variable_invalid + 恰 1 条 REJECTED |
| 243 | tests/integration/test_front_door_audit.py | test_prompt_context_exceeded_rejection_audited | 上下文超预算留痕 | handler 级构造 PROMPT_CONTEXT_EXCEEDED → 400 + 恰 1 条 REJECTED |
| 244 | tests/integration/test_front_door_audit.py | test_prompt_conflict_rejection_audited | prompt/messages 冲突留痕 | 400 prompt_conflict + 恰 1 条 REJECTED |
| 245 | tests/integration/test_front_door_audit.py | test_unsupported_params_rejection_audited | L2 词汇拒绝留痕 | 400 unsupported_parameter + 恰 1 条 REJECTED |
| 246 | tests/integration/test_front_door_audit.py | test_l1_and_401_exempt_from_audit | L1/401 豁免钉死 | L1 语法（invalid_request）与 401 鉴权失败均零审计新增 |
| 247 | tests/integration/test_front_door_audit.py | test_audit_failure_isolated | 留痕故障隔离 | 留痕抛错时 400 错误响应仍正常返回 |
