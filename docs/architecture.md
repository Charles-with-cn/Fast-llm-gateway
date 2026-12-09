# Fast-llm-Gateway 架构文档

## 1. 项目概述

Fast-llm-Gateway 是一个基于 **FastAPI + Pydantic** 构建的 OpenAI Compatible LLM 网关。对外提供统一的 OpenAI 兼容接口（Chat Completions + Responses 双形态），对内通过配置文件接入多个 OpenAI-compatible Provider，提供模型别名、重试、fallback、流式输出、四层调用成功校验、统一执行器（普通/流式/结构化）、Prompt 模板管理、调用审计与指标持久化、鉴权、限流、健康检查与管理接口。

**核心设计原则：**

1. **拒绝透传，拒绝编译式兼容**——不做透明代理，不模拟供应商不具备的能力，不支持明确拒绝
2. **Adapter 只适配协议，不制定业务策略**——重试、fallback、超时、审计全部归 Gateway
3. **Router 只判断"能不能用"，不判断"够不够好"**——上线判定由 Eval 离线完成，结论写进配置
4. **Eval 与 Gateway 之间只存在数据契约，不存在运行时耦合**
5. **统一执行器**——普通输出 / Streaming / Structured Output 共享同一条调用链，差异只在结果消费与验证阶段
6. **Prompt 是行为契约，不是字符串仓库**——模板、Schema、工具契约、预算、Eval 引用绑定为不可变 Bundle
7. **Gateway 是无状态请求级代理**——Run 生命周期、断线重放、任务持久化属于 Harness 域

## 2. 技术栈与工程规范

| 层面 | 选型 |
|---|---|
| Web 框架 | FastAPI（async） |
| 数据校验 | Pydantic（`extra="forbid"`） |
| HTTP 客户端 | httpx（async，SDK 层 max_retries=0） |
| 模板引擎 | Jinja2（SandboxedEnvironment + StrictUndefined） |
| Schema 校验 | jsonschema（业务输出 Schema 运行时校验） |
| Token 估算 | tiktoken（可选，缺失降级启发式） |
| 持久化 | PostgreSQL（asyncpg + SQLAlchemy 2.0 async） |
| 迁移 | Alembic |
| 配置 | config.yaml + .env，**重启生效**（启动校验失败拒绝启动） |
| 依赖管理 | pyproject.toml 单一来源（PEP 621），.venv 虚拟环境隔离 |

## 3. 目录结构（11 包）

```
Fast-llm-Gateway/
├── pyproject.toml                     # 依赖与元信息（唯一依赖来源）
├── .env.example
├── config/
│   ├── config.yaml                    # Provider/端点/别名/能力/权重/健康阈值
│   └── prompts/                       # Prompt Bundle 库（文件为唯一真相源）
│       ├── .manifest.json             # content_hash 基线（不可变校验）
│       └── {name}/{version}/          # 业务模板由使用方添加，本仓库不含业务模板
│           ├── bundle.yaml
│           └── *.jinja2
├── deploy/
│   └── docker-compose.yml
├── docs/
│   └── architecture.md
├── scripts/
├── src/fast_llm_gateway/
│   ├── main.py                        # 入口：request_id 中间件 + 异常处理器 + 路由
│   ├── api/
│   │   ├── deps.py                    # get_gateway / get_prompt_registry 装配
│   │   ├── errors.py                  # 三级漏斗异常处理器
│   │   ├── normalizers/
│   │   │   ├── chat_completions.py    # 规范化 + Prompt 模式展开 + SSE 编码
│   │   │   └── responses.py
│   │   └── routes/
│   │       ├── chat.py / responses.py / models.py
│   │       ├── health.py
│   │       └── admin.py               # GET /admin/prompts 等
│   ├── schemas/                       # 纯外部协议，禁止 import domain
│   │   ├── openai.py                  # 含 PromptRef，messages/prompt 二选一
│   │   ├── responses.py / audit.py / prompt.py
│   ├── domain/                        # 纯内部语言，禁止 import schemas
│   │   ├── messages.py                # 双形态领域模型
│   │   ├── events.py                  # 标准事件流 + TerminalState + Notice
│   │   ├── errors.py                  # 错误协议
│   │   └── capabilities.py            # 能力矩阵（含 streaming）
│   ├── core/
│   │   ├── config.py                  # 配置模型、加载、校验、policy_version、RepairCfg
│   │   └── logging.py
│   ├── providers/
│   │   ├── base.py                    # ModelAdapter 协议 + collect
│   │   ├── openai_compatible.py       # 动态流式（SSE / 非流式事件合成）
│   │   └── registry.py                # 端点注册表
│   ├── gateway/
│   │   ├── router.py / retry.py / fallback.py
│   │   ├── streaming.py               # 首 chunk 闸门 + 终态机 + 取消传播
│   │   ├── health.py                  # 滑动窗口 + 熔断状态机
│   │   ├── engine.py                  # 编排 + 结构化校验与修复 + Trace 隔离
│   │   └── token_estimator.py         # tiktoken/启发式估算，×1.1 守门
│   ├── validation/                    # 四层校验管线（L3 分类在 Adapter；L4 规则引擎已落地）
│   ├── prompts/
│   │   ├── bundle.py                  # Bundle 元数据模型
│   │   ├── manager.py                 # Registry、content_hash、不可变校验
│   │   └── renderer.py                # Jinja2 沙箱严格渲染
│   ├── middleware/
│   │   ├── auth.py / rate_limit.py
│   ├── audit/
│   │   └── logger.py
│   └── storage/                       # PostgreSQL（待落地）
└── tests/
```

## 4. OpenAI Compatible API 设计

### 4.1 API Schema

- Chat Completions + Responses 双形态兼容；抽象实体不透传；拒绝编译式兼容
- 请求支持两种模式（二选一，同传 400 `prompt_conflict`）：
  - **Messages API**：直接传 messages
  - **Prompt API**：传 `prompt: {name, version, variables}`，网关展开为消息

### 4.2 三级校验漏斗

| 级别 | 内容 | 失败行为 |
|---|---|---|
| L1 语法 | Pydantic 解析（`extra="forbid"`） | 400，OpenAI 兼容错误体 |
| L2 词汇 | 不支持字段检测 | 400，全量列出 unsupported_params |
| L3 能力 | 规范化结果 × 端点能力矩阵 | 400 `unsupported_capability`，不发上游请求 |

### 4.3 响应与错误

- resolved_model（`{provider}/{upstream_model}`）入 body `model` 字段；requested_model 走响应头 `X-Gateway-Requested-Model` + 审计
- 错误即协议：`DomainError(layer, code)` → OpenAI 兼容错误格式映射表
- **流式约束：首个 chunk 发出后禁止重试/fallback**，发送 error 事件再终止流

### 4.4 Responses 形态出站编码（已落地）

`api/normalizers/responses.py` 与 chat_completions 同构（`to_sse` 状态机 + `from_domain`），事件映射规格：

| 领域事件 | Responses SSE 帧 |
|---|---|
| MessageStart | `response.created` → `response.output_item.added` → `response.content_part.added` |
| ReasoningDelta | `output_item.added(type=reasoning)` → `reasoning_summary_part.added` → `reasoning_summary_text.delta`；首个内容事件时 `part.done` + `item.done` 收尾 |
| ContentDelta | `response.output_text.delta` |
| ToolCallDelta | `response.function_call_arguments.delta`（item_id 关联） |
| UsageEvent | 不发帧，缓存并入 `response.completed` 的 usage（含 cached/reasoning 细目） |
| Notice | SSE 注释行 `: {...}`（SDK 无感，与 chat 同约定） |
| ErrorEvent | `response.failed`（message 最小文案，detail 不外发）后终止 |
| Done | `response.output_text.done` → `response.content_part.done` → `response.output_item.done` → `response.completed` |

非流式：`from_domain` 聚合结果 → 完整 response 对象（与 completed 帧内结构一致）；幂等处理镜像 chat（非流式 Idempotency-Key 重放/409，流式带键 400）。

## 5. 统一执行器：普通输出 / Streaming / Structured Output

### 5.1 单一调用链

三种能力共享：请求规范化、Prompt 解析、路由、超时与取消、错误归一化、Usage 与 Trace、Policy 与租户预算。**差异只出现在结果消费与验证阶段。**客户端形态与上游协议解耦：原生直连，缺形态由桥接层翻译（`gateway/translate.py`）。

```
规范化 → 三级漏斗 → 路由 → Adapter → 标准事件流
                                      ├─ 对外流式：事件流 → SSE 编码
                                      ├─ 对外非流式：collect() 聚合
                                      └─ Structured：+ 本地 Schema 校验 + 有限修复
```

### 5.2 上游流式策略（动态）

- 端点支持流式：`stream: true`，SSE 增量解析
- 不支持流式：非流式请求 + 事件合成（MessageStart + 全量 ContentDelta + Usage + Done）；TTFT≈总延迟
- TTFT 是流式协议下才存在的指标；SSE 解析开销可忽略

### 5.3 流式终态机

唯一终态、原子迁移（`StreamTerminal` 单点 guard）：

| 终态 | 含义 |
|---|---|
| completed | 正常完整结束 |
| failed | L1~L4 任一校验失败 |
| cancelled | 调用方断开或内部超时取消 |

### 5.4 取消语义（Gateway 边界最终版）

Gateway 无 Run 概念（Run/重放/任务持久化归 Harness）：

| 事件 | 行为 |
|---|---|
| 调用方断开 | **同步取消上游调用**（关闭流式连接），终态 cancelled，审计含部分用量 |
| 内部超时 | 取消上游，终态 failed |
| 显式取消 | 无独立端点——调用方断开即取消 |

### 5.5 Structured Output

- **两层保证**：请求带 JSON Schema（供应商约束）+ 返回后 jsonschema 本地校验（L4，供应商保证 ≠ 应用层安全）
- **双形态同口径**：responses 侧 `text.format` 全链（schema 放行/领域映射/能力门/载荷/校验修复，与 chat 同口径）
- **校验档位**：`json_schema` 档全量校验；`json_object` 档 parse-only 校验（合法 JSON 且非空），不存在"声明不校验"的档
- **流式由客户端选择，网关不强制缓冲**；校验在流结束后执行
- **write-once 校验（非流式）**：校验在 `_run` 内完成，校验结论先于 Trace 落库（落库即终态）；失败 raise `SCHEMA_VIOLATION`（detail 携坏输出供修复与取证），由 `chat()` 修复循环接管；流式维持行内修复/ErrorEvent
- **交付规范化**：剥 Markdown 围栏后以规范 JSON 交付——流式发 `Notice(output_normalized)` + 重发规范文本；非流式 `collect()` 识别该 Notice 重置聚合
- **修复（网关自治、有限边界）**：固定模板（仅 Schema + 错误摘要）、新 call_id 关联 parent、共享请求预算、`repair.max_attempts` 上限（默认 2）、修复后重新校验、失败返回 `schema_violation` 明确错误，绝不退回未校验内容
- **断流口径**：无终结事件耗尽 → `UPSTREAM_TRUNCATED`（502，可重试可 fallback）；已流出内容 → ErrorEvent + FAILED；`[DONE]` 无 finish 时合成 `Done("stop")` 防误判
- **通知机制**：流式修复前发 SSE 注释行 `: {"type":"notice","reason":"schema_repair","attempt":N}`，标准 SDK 无感；客户端收到 notice 后丢弃此前累积内容

### 5.6 Trace 异常隔离

审计写入失败降级为 warning，绝不传播到请求链路——成功的调用不得因可观测性故障变 500。

**前置拒绝统一审计**：拒绝审计覆盖路由层（未知别名 / 能力全拒 / 429 许可拒绝）+ normalizer 层（模板四码 / L2 词汇），统一落一条无端点 `rejected` Trace（provider/resolved_model 为空，字段口径一致）；能力全拒时 RouteDecision 一并落库（可解释性不丢）。L1 语法与 401 鉴权维持日志口径、不留痕。normalizer 层留痕挂在 DomainError/校验异常处理器统一兜（白名单触发、body 解析失败自然豁免、全程故障隔离）。

## 6. 四层调用成功校验（validation/，已落地）

| 层 | 内容 | 重试 | Fallback |
|---|---|---|---|
| L1 Transport | DNS、超时、连接中断 | ✅ | 重试耗尽后 ✅ |
| L2 Provider | 429、5xx、认证失败、上游 4xx（UPSTREAM_4XX：归并对外 400，不重试不 fallback；AUTH_FAILED 维持 502） | 429/5xx ✅；认证/上游 4xx ❌ | 认证失败直接 ✅；上游 4xx ❌ |
| L3 Protocol | 缺 choices、未知事件、畸形 chunk | ❌ | ✅ |
| L4 Semantic | Schema 与业务规则 | ❌ | 可配置 |

校验结果同时喂审计与 `gateway/health.py` 状态机。

模块结构：

- `validation/rules/`：四类规则执行器（regex / enum / closed_enum / business_rule），统一 `check(content, rule) -> str | None`；business_rule 为声明式操作符（range / compare / cross_field），禁 eval，操作符合法性加载期 fail-fast
- `validation/manager.py`：规则集注册表（`{root}/{name}/{version}/rules.yaml` 两级目录、`_` 前缀跳过、目录名一致性、`.manifest.json` 不可变比对、启动加载进程内不可变）
- `validation/semantic.py`：语义校验引擎——点分路径提取（非 JSON 全文即值）、单规则异常记违规而非抛出、聚合 `Violation` 明细
- 接线：`AliasCfg.semantic_rules: list[RuleRefCfg]` 绑定规则集；engine 在结构化校验之后、终态迁移之前执行；`on_fail=truncate` → `BUSINESS_RULE_VIOLATION`(422，非流式抛出 / 流式 ErrorEvent 终止），`audit_only` 仅记 Trace 放行；Trace 落 `semantic_ruleset`（name@version#hash）与 `semantic_violations` 两字段

L3 由 Adapter 显式分类产出（`MISSING_CHOICES` / `UNKNOWN_EVENT` / `MALFORMED_CHUNK`，layer=PROTOCOL，原始摘要只进 detail），行为链路复用 FALLBACKABLE 集合。

## 7. 模型路由（gateway/）

### 7.1 四步流水线

① 候选解析（别名 → active 端点链）→ ② 能力过滤（含 context_window × token 估算）→ ③ 策略过滤（预算尽力拦截 + 熔断剔除）→ ④ 评分排序（priority 0.4 / cost 0.3 / health 0.2 / latency 0.1，同分按配置顺序）

### 7.2 健康状态机

滑动窗口（N=50）统计成功率/连续失败/P50 TTFT；连续失败 ≥5 熔断，冷却 30s，半开放行 1 个探测；不设 degraded 态。

**主动探测（HealthProber，默认关闭）**：`health.probe.enabled` 开启后仅熔断期间生效——按 `interval_seconds` 对熔断端点所属 provider 发 `GET {base_url}/models` 探活（零推理费用）；2xx → `record_probe(True)` 直接恢复健康（跳过半开），异常/非 2xx/超时 → `record_probe(False)` 重置冷却计时保持熔断。资源边界：独立 httpx client，不走 Adapter、不占许可控制、不写审计；无熔断端点时 tick 空转零网络请求。探测元数据（last_probe_at/last_probe_ok）经 `/health/providers` 快照暴露。

### 7.3 可解释性

每次决策持久化 `route_decisions`（candidates、rejected[step+reason]、scores、winner、policy_version）——Eval 数据契约。

### 7.4 Fallback 边界

首 Token 前可 fallback；请求预算：总 120s / 单次 60s / TTFT 15s（别名级可配）；链耗尽返回 `all_providers_exhausted` 携带轨迹。禁止场景：请求非法、认证失败、安全拒答绕过、已发文本续写、L4 失败。

## 8. Prompt 模板管理

### 8.1 定位

Prompt 是**行为契约**：模板、输入/输出 Schema、Few-shot、工具契约、Context 预算、Eval 引用绑定为不可变 Bundle。模板库统一在 Gateway（文件），Harness 只传 name/version/variables。

### 8.2 存储与版本

- 目录即注册表：`config/prompts/{name}/{version}/{bundle.yaml, *.jinja2}`；文件为唯一真相源，不建 DB 表
- version 必须显式指定，禁 latest
- content_hash = Bundle 全部文件规范化 sha256；**同版不同 hash 启动拒绝**（`.manifest.json` 基线比对）
- `_` 开头目录为示例/测试，不注册；本仓库不含业务模板

### 8.3 渲染与校验

- Jinja2 `SandboxedEnvironment` + `StrictUndefined`：禁 eval/exec/自定义 filter/属性穿越，仅变量替换与条件分支
- 渲染前输入 Schema 校验（jsonschema）：缺失/超长/类型不符 → 400，不进上游
- Context 预算：`token_estimator` 估算 × 1.1 守门，超限 → 400 `prompt_context_exceeded`

### 8.4 冲突与回填

- 唯一冲突规则：`prompt` + `messages` 同传 → 400
- model 永远由请求提供；Bundle `default_model` 仅参考元数据入 Trace
- Bundle 的 output_schema / tools 在请求未显式提供时回填（驱动 L4）
- Trace 四件套：requested_model、resolved_model、prompt_name@version+hash、渲染后 messages

## 9. 路由与 Eval 的关系

判定在 Gateway 外完成（模型判定为主、人工为辅），结论写配置（端点 `active`）；Eval 读取 `route_decisions`/`call_records` 回放解释；Gateway 不消费 Eval 结果。

## 10. 配置设计（config/config.yaml）

```yaml
providers:
  - name: openai
    base_url: https://api.openai.com/v1
    api_key_env: OPENAI_API_KEY
    timeout: 60
    capabilities:                      # provider 级默认能力
      api_shapes: [chat_completions, responses]
      token_param: max_completion_tokens
      streaming: true                  # False 时 Adapter 走非流式 + 事件合成
    endpoints:
      - model: gpt-4o-mini
        active: true                   # Eval 结论的唯一开关
        priority: 10
        cost: { input_per_1m: 0.15, output_per_1m: 0.60 }
        capabilities: { vision: true, json_schema: native, context_window: 128000 }

aliases:
  agent-default:
    primary: openai/gpt-4o-mini
    fallbacks: []
    retry: { max_attempts: 3, backoff: exponential, base_delay: 0.5, retry_on: [L1, L2] }
    budget: { total_timeout: 120, attempt_timeout: 60, ttft_timeout: 15 }
    routing: { priority: 0.4, cost: 0.3, health: 0.2, latency: 0.1 }
    repair: { enabled: false, max_attempts: 2 }    # 结构化修复，默认关闭
    semantic_rules: []

health: { window_size: 50, failure_threshold: 5, cooldown_seconds: 30, half_open_probes: 1 }

limits:
  global_concurrency: 200
  provider: { <供应商名>: { concurrency: 50 } }
  tenant: { rpm: 60, concurrency: 10 }     # api_keys.rate_limit（DB）按 Key 覆盖 rpm，变更即时生效（懒式热更新）
  model: { <别名>: { tpm: 100000 } }        # 模型级 TPM：准入估算扣减 + usage 对账修正，按别名独立记账
```

启动校验：schema + 引用完整性（端点存在且 active、权重和为 1、Bundle 不可变校验），失败拒绝启动。`policy_version` = 配置 sha256。

## 11. 数据模型（PostgreSQL，已落地）

五表由 Alembic 迁移链（0001 初始 → 0002 表注释 → 0003-0005 增量列）建立（`alembic upgrade head`，URL 只走 `DATABASE_URL` env）：

```
call_records        # 调用 Trace 九维度：call_id(唯一)、run_id/step_id、requested_model、
                    # provider/resolved_model、usage、latency_breakdown、retry_count、
                    # fallback_chain、finish_reason、terminal_state、output_validation、
                    # error_*、error_detail（失败根因结构明细，仅审计）、
                    # reasoning_content（思维链聚合，与 content 平级分离，同受敏感策略处理）、
                    # cost（写入冻结）、content（脱敏后）、semantic_ruleset、semantic_violations
                    # terminal_state：completed/failed/cancelled；审计层另有 rejected 终态
                    # （前置拒绝统一留痕：许可拒绝 429 / 路由层（未知别名、能力全拒）/
                    #  normalizer 层（模板/L2），无端点记录：provider/resolved_model 为空）
call_attempts       # 单次尝试：attempt_no、provider、model、layer_failed、error_code、latency、
                    # error_message（失败根因短文本）、error_detail（结构明细 JSON）、
                    # parent_attempt_id（修复调用关联）
route_decisions     # 决策记录（Eval 数据契约）：candidates、rejected、scores、ordered、policy_version
api_keys            # 调用方凭证（只存哈希）：key_hash(唯一)、name、rate_limit(rpm)、is_active
idempotency_keys    # 幂等键（TTL 24h 惰性清理）：key(唯一)、fingerprint、
                    # status(in_flight/completed/failed)、response、provider_request_id、expires_at
```

存储双模式（`DATABASE_URL` 配置即切换，未配置自动降级）：

| 关注点 | PG 模式 | 降级模式 |
|---|---|---|
| 审计 | `PgAuditRepo` 三写（Trace/尝试/决策） | repo=None，仅日志 |
| 鉴权 | api_keys 表哈希查表 + `is_active` 校验，Key 身份写 `request.state`（`tenant_key=key:{id}`、`tenant_rpm=rate_limit`） | env `GATEWAY_API_KEYS` 哈希集合，未配置全放行 |
| 幂等 | `PgIdempotencyStore`：INSERT 抢唯一键 = owner；冲突后轮询等待重放；failed 删行重试；过期惰性清理 | 内存版 single-flight |

自增主键类型为 `BigInteger().with_variant(Integer, "sqlite")`（SQLite 离线测试兼容）。
`prompt_templates` 表已删除（文件为真相源）。

## 12. API 概览

| 接口 | 说明 |
|---|---|
| `POST /v1/chat/completions` | Messages / Prompt 双模式，支持 stream |
| `POST /v1/responses` | Responses 形态（仅原生支持端点；流式/非流式/幂等均已落地） |
| `GET /v1/models` | active 逻辑模型名 |
| `GET /health` | 进程存活探针 |
| `GET /health/providers` | 端点健康快照（status/score/p50_ttft/探测元数据，已落地） |
| `GET /admin/prompts` | 模板注册表查询（name/version/hash） |
| `GET /admin/audit` / `/admin/metrics` | 审计与统计（待落地） |
| `POST /admin/keys` / `GET /admin/keys` / `POST /admin/keys/{id}/deactivate` | 密钥发放（GATEWAY_ADMIN_KEY 引导，需 DATABASE_URL） |

## 13. 实现阶段待定项

- ~~L4 流后校验失败动作~~（已决）：默认仅记录审计（audit_only），可按规则配置截断（truncate → 422 / 流式 ErrorEvent 终止），见 §6
- ~~限流~~（已落地）：四层许可（全局并发/租户 RPM+并发/供应商并发/模型 TPM 滑动窗口）；TPM 准入估算 + usage 对账；`api_keys.rate_limit` 覆盖懒式热更新（改 DB 免重启）；Redis 留扩展口
- ~~密钥发放~~（已决）：`POST /admin/keys` 创建（明文仅首次返回，库只存 sha256 哈希）、`GET /admin/keys` 列表（不含哈希）、`POST /admin/keys/{id}/deactivate` 停用；`GATEWAY_ADMIN_KEY` 引导，未配置接口关闭（404）
- ~~Responses 形态的响应翻译器补全~~（已决）：出站编码器已落地（to_sse 状态机 + from_domain），事件映射见 §4.4
- 能力声明错误兜底：不做启动探针，由 L2/L3 → 健康状态机自愈
