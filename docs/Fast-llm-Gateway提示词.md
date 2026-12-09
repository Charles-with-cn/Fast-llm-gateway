# Fast\-llm\-Gateway提示词

# Fast\-llm\-Gateway 第一阶段提示词（整理版）

> 说明：基于原始需求整理，包含讨论中确认的细化要求。
> 
> 

---

## 提示词 1：项目功能结构创建

我们现在要设计一个 llm\-gateway 项目，名称叫做：Fast\-llm\-Gateway。

现在先进行项目功能结构的设计，参考需要包括的功能如下：

1. 模型别名设置

2. 重试、fallback、流式输出、调用审计

3. FastAPI 和 Pydantic 构建 OpenAI Compatible API

4. 用配置文件配置多个 OpenAI\-compatible Provider

5. Prompt 模板、变量和版本管理

6. 持久化 Token、Cost、TTFT、Latency、重试、fallback 与错误信息

7. 建立鉴权、基础限流、健康检查和管理接口

约束：

- 采用 Python 语言作为开发语言

- 持久化引擎采用 PostgreSQL

- 先不进行任何内容的实现，仅创建功能目录结构，由我确认后再进行实际的落地

---

## 提示词 2：四层模型调用成功校验

增加设计：至少四层模型调用成功校验：

1. Transport：HTTP 请求完整返回（DNS、超时、连接中断）

2. Provider：供应商接受并执行请求（429、5xx、认证失败）

3. Protocol：响应能映射到内部协议（缺少 choice、未知事件）

4. Semantic：输出满足 Schema 与业务规则（JSON 合法但工具参数越权）

每层需明确：

- 校验内容

- 典型失败

- 是否可重试

- 是否触发 fallback

四层校验维度总览：

基于以上继续设计，并由我确认。

## 提示词 2\.1：四层校验收口设计（L3 显式分类 \+ L4 业务规则引擎）

## 一、背景与能力盘点

系统已支持四层模型调用成功校验（L1 Transport / L2 Provider / L3 Protocol / L4 Semantic，判定归一化为 `DomainError`，驱动重试 / fallback / 审计终态 / 健康状态机）。

现状：

- L1 / L2 已由 Adapter 内联分类实现；

- L4 Schema 校验已由 engine 结构化校验器实现；

- 错误词汇层（Stage / ErrorCode / RETRYABLE / FALLBACKABLE）已完整。

本提示词目标：只补两个能力缺口——L3 显式分类、L4 业务规则引擎。

---

## 二、设计原则

1. 能力视角：系统目标是“支持 4L 调用成功校验”的能力，而非集中式校验管线的结构。只补缺口，不搬移已工作的 L1/L2 分类器，不建 pipeline 汇聚入口。

2. 错误词汇归属：错误定义是系统词汇，留在 `domain/errors.py`；错误归一化是判定动作，发生在判定处。词汇不迁移。

3. 规则是策略资产：业务规则与 Prompt Bundle 同一契约——文件为唯一真相源、`name+version` 显式引用、`content_hash` 同版不可变（启动拒绝）、目录即注册表、`_` 开头目录不注册。

4. 规则只传引用不传内容：配置通过 `RuleRef{name, version}` 引用（与 `PromptRef` 同构），禁止请求体内联规则。

5. `business_rule` 安全边界：仅声明式安全操作符（`range` / `compare` / `cross_field`），禁 `eval`；未知操作符加载期 fail\-fast 拒绝。

6. 响应侧失败语义：

    - 默认仅记录审计（`audit_only`），可配置截断（`truncate`）；

    - 不自动修复——业务语义错误网关不替业务做决定；

    - 流式 `truncate` 降级为 `ErrorEvent` 终止 \+ 终态 `failed`（内容已发不撤回、不重试、不拼接）。

7. L3 行动语义：不可重试、可 fallback（响应无法映射，重发同一 Provider 无意义，换 Provider 可能正常）。

---

## 三、L3 Protocol 显式分类设计

仅在 Adapter 解析路径三处显式产出（词汇层零改动）：

链路自动生效：三个错误码 ∈ `FALLBACKABLE`、∉ `RETRYABLE` → engine 直接 fallback；终态归 `failed_at_L3`；喂健康状态机。

---

## 四、L4 业务规则引擎设计

### 4\.1 模块结构

text

validation/

├── manager\.py      \# RulesetRegistry：\{root\}/\{name\}/\{version\}/rules\.yaml 加载

│                   \# 目录名一致性校验、重复注册拒绝、\_ 跳过、\.manifest\.json 不可变、

│                   \# 规则类型与操作符加载期校验（fail\-fast）、目录不存在空注册表

├── semantic\.py     \# SemanticValidator \+ Violation 契约；\_extract（JSON\+点分路径，失败全文即值）

└── rules/          \# regex（fullmatch 全串匹配）/ enum（白名单）/

\# closed\_enum（全文严格相等，含额外文本即违规）/

\# business\_rule（range / compare / cross\_field 安全求值）

统一执行器签名：`check(content, rule) -> str | None`（违规摘要或 `None`）；单规则执行异常记为违规而非抛出（坏数据本身就是语义违规）。

### 4\.2 接线

- 配置：`RuleRefCfg{name, version}`（与 `PromptRef` 同构）；别名 `semantic_rules: list[RuleRefCfg]`；`validation_path` 默认 `config/validation`。

- 启动：别名引用完整性校验（未命中拒绝启动）；`policy_version = sha256(配置 + 规则集 hash)`。

- 触发点：engine 结构化校验之后、终态迁移之前（非流式与流式共用 `_run` 流结束聚合后挂载点——保证违规写入当次 Trace）。

- 处置：

    - `truncate` → `BUSINESS_RULE_VIOLATION`（`layer=SEMANTIC`，422，不重试不 fallback，明细仅进 `detail`）；

    - `audit_only` → 明细进 Trace 放行。

- Trace：`semantic_ruleset`（`"name@version#hash"`，回答“当时按哪版规则判的”）\+ `semantic_violations`（违规摘要 JSON，只记明细不含原文）。

### 4\.3 业务规则的语义边界

业务规则 = 业务方搭配实际业务产生的个性化语义约束（如“JSON 合法但工具参数越权”）。前三层规则网关通用预制；L4 规则只有业务方能定义，因此必须是可版本化的策略资产而非代码。

---

## 五、验收

- □ 

- 全量测试绿（含 L3 三场景、四规则类型、注册表、执行器、端到端集成用例）。

- □ 

- 断言清单文档同步登记；架构文档 §6 / §13 更新为落地状态。

# OpenAI Compatible API 构建方案

本文定义 OpenAI Compatible API 的 Schema、请求规范化、FastAPI 路由、响应翻译（又称：出站翻译）、协议桥接、Adapter 协议与错误协议。核心目标是：协议分离、能力驱动、契约统一、拒绝透明代理与能力模拟。

## 核心设计原则

- 不允许透明代理：抽象出来的实体不允许透传。

- 拒绝能力模拟（"编译式兼容"的精确化）：不伪造供应商不具备的能力——tools / vision / json_schema 等真能力缺口一律明确拒绝，绝不降级冒充。

- 协议桥接 ≠ 能力模拟：客户端契约与上游协议解耦。端点原生支持客户端契约则直连（原生优先）；不支持则将请求语义等价互译为端点原生协议执行（桥接兜底）——供应商真实执行翻译后的请求，这不是模拟；无语义对应物的参数明确丢弃或拒绝，桥接轨迹入审计。

- 协议分离：API Layer 只翻客户端协议，Adapter 只翻供应商协议，桥接层只做双领域模型互译，内部领域模型（`domain/`）是唯一中间语言。

- 能力驱动翻译：规范化结果 × Provider 能力矩阵 = 确定性翻译函数，真能力缺口一律拒绝。

- Streaming\-first：统一内部标准事件流，非流式是事件流的聚合形态。

- 错误即协议：Router、Loop 和客户端根据稳定语义决策。

- 代码中方法增加一句话描述作用的备注、关键字段增加备注描述作用

## API Schema

- 定义与 OpenAI Chat Completions \+ Responses 双形态兼容的请求/响应 Schema，确保已有 SDK 无缝接入。

- 抽象出来的实体不允许透传，即不允许透明代理模式。

- 客户端任选一个契约即可调用全部模型（统一契约在客户端视角成立，两个公开入口均完整可用）。

- 双形态各自支持结构化输出：chat 为 `response_format`（嵌套结构），responses 为 `text.format`（扁平结构，json_schema 档 name/schema 必填）；两形态词汇边界各自守卫，不互相混用。

## 请求规范化

将外部兼容请求转换为内部领域模型，在 API Layer 边界完成协议分离。

规范化结果 × Provider 能力矩阵 = 确定性翻译函数。能力门控口径：`api_shape` 不再是缺口（缺客户端形态的端点由桥接层翻译）；真能力缺口（tools / vision / json_schema 等）一律拒绝。

### 2\.1 差异维度

| 差异维度 | 示例 |
|---|---|
| API 形态 | Chat Completions / Responses（`api_shapes`：桥接判定输入——原生优先，缺形态桥接翻译，不再硬过滤） |
| Token 参数命名 | `max_tokens` / `max_completion_tokens` / `max_output_tokens` |
| Structured Output | 是否支持原生 JSON Schema，还是只有 JSON Object |
| 工具能力 | 工具调用、并行工具、图像输入 |
| Streaming | 事件顺序、usage 出现位置、finish reason |
| 错误信息 | 错误码、限流头、请求 ID |
| 语义差异 | system message、reasoning 参数、Context Window |

### 2\.2 模型名规则

- `model` 为逻辑模型名，如 `agent-fast`、`agent-default`。

- 实际端点由 Router 和部署配置决定。

### 2\.3 分层职责

- API Layer：只翻客户端协议。

- 桥接层：只做双形态领域模型互译（messages↔input、instructions↔system、response_format↔text.format）。

- Adapter：只翻供应商协议。

- 内部领域模型（`domain/`）：唯一中间语言。

## FastAPI 路由

用 FastAPI 声明路由：

- `POST /v1/chat/completions`

- `POST /v1/responses`

- `GET /v1/models`

Pydantic 模型做参数校验（`extra="forbid"`），供应商密钥不暴露给调用方。

### 3\.1 三级校验漏斗

| 级别 | 内容 | 失败行为 |
|---|---|---|
| 语法 | Pydantic 解析 | 拒绝，翻译为 OpenAI 兼容错误体 |
| 词汇 | 不支持字段检测 | 拒绝，一次列出全部问题字段（`unsupported_params`），区分"OpenAI 有但网关不支持"与未知字段 |
| 能力 | 规范化结果对照能力矩阵 | 拒绝（`unsupported_capability`），不发任何上游请求；`api_shape` 不参与本级（桥接兜底） |

### 3\.2 审计与请求标识

- 所有错误体带 `request_id`。

- 被拒请求也写审计（`status=rejected`）：许可拒绝（429）落无端点 REJECTED 记录，与执行失败（failed）终态区分。

## 返回响应

将内部领域模型的结果翻译回 OpenAI Compatible 响应格式，出站格式永远等于客户端入口契约，与上游实际执行的协议无关。

| 项目 | 处理规则 |
|---|---|
| resolved_model | 规范格式 `{provider}/{upstream_model}`，放入响应体 `model` 字段；流式每个 chunk 同样处理；取值优先用上游实际返回，配置值兜底 |
| requested_model | 不进 body；放响应头 `X-Gateway-Requested-Model` \+ 审计表 |

## Adapter 规范化

定义 Model Adapter 协议（`providers/base.py`）。

Agent Loop 只依赖这个协议：不读取 `choices0`，也不识别供应商的 chunk 类型；切换供应商只改 Adapter。

### 5\.1 Streaming\-first

统一内部标准事件流：

`MessageStart` / `ContentDelta` / `ReasoningDelta` / `ToolCallDelta` / `UsageEvent` / `Notice` / `Done` / `ErrorEvent`

非流式是事件流的聚合形态。

### 5\.2 双形态领域模型

- 双形态各自有领域模型，共享消息、工具、用量、结构化格式基础构件。

- Adapter 按形态分方法集。

- Provider 只实现原生支持的形态；端点缺客户端形态时由桥接层互译后调用其原生形态方法——Adapter 不为非原生形态做任何事。

## 错误也必须是协议

让 Router、Loop 和客户端根据稳定语义决策。

### 6\.1 内部错误协议

内部错误协议：

`CheckError: layer / code / retryable / fallbackable / detail`

映射到 OpenAI 兼容错误格式：

- `type`

- HTTP 状态码

- `Retry-After`

语义保真补充：

- 上游 4xx（参数被上游拒绝）保留客户端错误语义（归并 400），不重试不 fallback；上游 401/403（网关凭证问题）维持 5xx。

- 断流（无终结事件耗尽）有专属错误语义：可重试、可切换备用，绝不记为完成。

### 6\.2 流式约束

- 首个 chunk 发给客户端后，禁止重试 / fallback。

- 失败时发送 `error` 事件，再终止流。

### 7\.出站翻译

设计原则（必须遵守）

1. 协议分离：核心管线对客户端协议零感知；出站编码只存在于 API 边界（路由层），不进 engine、不进 Adapter

2. 拒绝透传：出站是从领域事件重新生成协议帧，不是转发上游原始帧——桥接场景同样成立（上游执行的是另一种协议，客户端收到的仍是其入口契约编码器产出的帧），保证审计所见与客户端所见严格一致

3. 纯编码器：无 IO、无网络、无业务决策；输入领域事件流，输出 SSE 帧，可完全离线快照测试

4. 信息分级最后闸：错误编码只含最小客户端文案，detail 永不外发；Notice 编码为 SSE 注释行（SDK 无感，与 chat 形态同约定）

5. 双形态同构：非流式与流式复用同一映射逻辑——非流式输出与流式 completed 事件一致的完整 response 对象

6. 思维链一等公民：ReasoningDelta 在 chat 形态编码为 `delta.reasoning_content` 扩展字段，在 responses 形态编码为独立 reasoning 输出项（先想后答、与 message 平级有序）；非流式不外发思维链，仅审计留痕



# 多模型 Adapter、能力注册表与模型路由设计（定稿）

## 一、设计总原则

- Adapter 只适配协议，不制定业务策略：唯一职责是把内部领域协议翻译成某个 Provider 的原生协议，并将响应归一化为内部标准事件流。

- Router 只判断“能不能用”，不判断“够不够好”：熔断、能力不匹配、预算超限是运行时判断；“能不能上线”由 Eval 离线判定，结论写进配置。

- Eval 与 Gateway 之间只存在数据契约，不存在运行时耦合。

---

## 二、Model Adapter：纯协议适配，零业务策略

### 2\.1 职责边界

Adapter 禁止做的事：

Adapter 必须做的事：

- 协议翻译（含 token 参数命名映射：`max_tokens` / `max_completion_tokens` / `max_output_tokens`）。

- 响应归一化：供应商 chunk → 内部标准事件流（MessageStart / ContentDelta / ToolCallDelta / Usage / Done / Error）。

- usage 提取（兼容“末包才返回 usage”的供应商差异）。

- finish\_reason 归一化映射。

---

## 三、能力注册表（Capability Registry）

### 3\.1 核心规则

- 声明每个端点（provider \+ model 粒度）的能力画像。

- Router 按能力匹配，绝不按名称字符串匹配。

- 能力声明粒度为端点级：同一 Provider 下不同模型的 vision、tools、context\_window 能力不同，provider 级声明仅作为默认值被端点继承 / 覆盖。

### 3\.2 注册表条目结构

yaml

endpoint: openai/gpt\-4o\-mini

active: true



capabilities:

api\_shapes: \[chat\_completions\]

streaming: true

structured\_output: native

tool\_calling: true

parallel\_tools: true

vision: true

reasoning: false

context\_window: 128000



cost:

input\_per\_1m: 0\.15

output\_per\_1m: 0\.60

currency: USD



priority: 10



health:

status: healthy

success\_rate: 0\.99

p50\_ttft\_ms: 320

---

## 四、模型路由：四步决策，全程可解释

路由不是“挑最强模型”，而是选“满足约束下最符合策略目标的”。

### 4\.1 四步流水线

### 4\.2 评分模型（默认权重）

text

score = 0\.4·priority \+ 0\.3·\(1/cost\) \+ 0\.2·health\_score \+ 0\.1·\(1/p50\_ttft\)

权重按别名可配置覆盖。

### 4\.3 决策条件的三个来源

配置变更采用重启生效（不做热载）：配置在进程生命周期内不可变，`policy_version` 恒定，回放无歧义；启动时做 schema \+ 引用完整性校验，校验失败拒绝启动。

### 4\.4 可解释性硬性要求

路由结果必须进入 Trace，否则质量或费用变化时无法回答“为什么选中了这个端点”。每次决策持久化 `route_decisions` 表：

json

\{  "request\_id": "req\_\.\.\.",  "logical\_model": "agent\-fast",  "candidates": \["openai/gpt\-4o\-mini", "deepseek/deepseek\-chat"\],  "rejected": \[    \{      "endpoint": "deepseek/deepseek\-chat",      "step": "capability",      "reason": "json\_schema not native"    \}  \],  "scores": \{    "openai/gpt\-4o\-mini": 0\.87  \},  "winner": "openai/gpt\-4o\-mini",  "policy\_version": "config\.yaml@sha256:\.\.\.",  "decided\_at": "\.\.\."\}

该表 Schema 是 Eval 与 Gateway 之间的数据契约，变更需版本化、向后兼容。

---

## 五、健康状态机（滑动窗口统计 \+ 两态熔断）

### 5\.1 滑动窗口统计

为每个端点维护固定大小计数窗口（默认最近 `N=50` 次调用），增量统计：

- `success_rate`：窗口内成功占比。

- `consecutive_failures`：连续失败数。

- `p50_ttft`：窗口内首 token 延迟中位数。

新结果进入、最老结果滑出，内存恒定、无需查库。数据全在内存（重启即重置，健康是瞬时判断，可接受）。

### 5\.2 状态机（healthy / circuit\_open \+ 半开探测，不设 degraded 态）

连续失败 ≥ 5 次

healthy ──────────────────► circuit\_open

▲                            │

│                            │ 冷却 30s

│                            ▼

│                      half\_open（半开）

│                   放行 1 个探测请求，其余拒绝

│                            │

│        探测成功             │ 探测失败

└────────────────────────────┘

- circuit\_open：Router 第 ③ 步直接剔除，不发任何请求，给端点恢复时间。

- half\_open：冷却期后放行 1 个真实请求试探，成功回 healthy，失败重新计时。

- 实现落点：`gateway/health.py`；Router 查询它，validation 管线喂数据给它。

---

## 六、Fallback 边界

总原则：首个 Token 发给客户端之前可以 fallback；发送后发生错误则发送 error 事件并结束流，不能换模型拼接续写。

### 6\.1 请求预算（默认值，可按别名配置）

预算项包括：

- 总时限

- 单次尝试超时

- TTFT 上限

### 6\.2 适用场景

- 主端点连接失败（L1：DNS / 连接 / 超时）。

- 供应商暂时过载（5xx）。

- 429 且 Retry\-After 等待时间超过本次请求剩余预算（预算内则同端点重试）。

- 端点健康状态进入熔断（路由阶段剔除；运行中发现则触发 fallback）。

- 请求发出前发现能力不匹配。

### 6\.3 禁止场景

链耗尽返回 `all_providers_exhausted`，body 携带完整 fallback 轨迹。

---

## 七、路由与 Eval 的关系：仅数据契约

- 比较不在 Gateway 请求链路里；Gateway 运行时只判断健康和能力。

- 判定在 Gateway 外完成，推荐模型判定为主、人工判断为辅，结论写进配置（端点 `active` 开关）。

- Eval 是独立工具：读取 `route_decisions` / `call_records` 做回放与解释，产出报告供人修改配置。

- Gateway 不知道 Eval 的存在，也不消费任何 Eval 结果。

- 新候选端点上线前应在固定 Eval 集上比较（任务成功率、Structured Output 合法率、工具选择正确率、平均 Loop Step、P50/P95 TTFT 与总延迟、Token 与成本、拒答与安全行为）——此为流程约束，非技术强制。

---

## 八、实现阶段待定项

- Token 预估组件：`context_window` 过滤需要发送前估算请求 token 数（tiktoken \+ 启发式）。

- 启动探针验证能力声明：暂不选择，声明错误由 L2/L3 错误 → 健康状态机自愈兜底。

## 九、健康探测（Health Probing）——熔断端点主动探活

网关在端点熔断期间主动发起活性检查，供应商恢复后快速关闸，消除"冷却期等待 \+ 真实请求试探"的恢复延迟与试探风险。

设计原则（必须遵守）

仅熔断期间探测：遵守"不做启动探针"的既定决策；healthy/half\_open 状态零探测（被动数据足够），无熔断端点时零探测流量（费用根治点）

探测结果与业务流量走同一状态机入口：状态机、Router、engine 零改动，探测只是另一个数据来源

探测是传输层活性检查：轻量元数据请求（GET /models），零推理 token 费用；不走 Adapter、不做事件归一化、不做语义判断

审计隔离：探测是非业务调用，不产生 Trace/审计记录（避免审计污染），可选 debug 日志

默认关闭：探测是增强项，enabled=false 时系统行为与现状完全一致

# 统一普通输出、Streaming 与 Structured Output 设计方案（定稿）

## 一、设计总原则

- 三种能力不是三个独立系统。 普通输出、Streaming、Structured Output 共享同一条调用链：请求规范化、Prompt 解析、路由、超时与取消、错误归一化、Usage 与 Trace、Policy 与租户预算。差异只出现在结果消费与验证阶段。若为三种模式复制三套调用逻辑，最终会产生不一致的重试、日志和安全行为。

- 核心机制：Streaming\-first。 网关内部一切调用都是流式事件流；普通输出 = 事件流的聚合形态（`collect()`）；Structured Output = 在聚合结果上附加 Schema 校验与有限修复。

---

## 二、统一调用链与上游流式策略

### 2\.1 单一链路

请求规范化 → 三级漏斗 → 路由四步决策 → Adapter 调用 → 标准事件流

│

┌───────────────────────────────────────────┤

▼                                           ▼

对外流式：事件流 → SSE 编码               对外非流式：collect\(\) 聚合

│

Structured：\+ 本地 Schema 校验

\+ 有限修复（失败时）

### 2\.2 上游流式策略：动态支持

- 支持流式的端点：Adapter 发起 `stream: true` 请求，SSE 增量解析。

- 不支持流式的端点：Adapter 发起非流式请求，拿到完整响应后合成事件序列（MessageStart \+ ContentDelta 全量 \+ Usage \+ Done 一次发出）。

- 选择依据：能力注册表 `streaming` 声明，对 Gateway 上层完全透明。

- TTFT 说明：TTFT 是流式协议下才存在的指标；非流式端点的 TTFT ≈ 总延迟，统计时标注来源。

- 性能结论：SSE 行级解析开销相对 LLM 调用耗时可忽略，不构成性能问题。

### 2\.3 Trace 异常隔离

Trace / 审计写入在 `finally` 中执行，但写入失败绝不覆盖原始异常：可观测性失败降级为独立 warning 日志，禁止把一次成功的模型调用变成 500。

---

## 三、Streaming 设计

### 3\.1 内部事件流

Gateway 内部维护稳定事件序列（MessageStart / ContentDelta / ToolCallDelta / Usage / Done / ErrorEvent），供应商 chunk 绝不原样透传给客户端：Adapter 消化供应商差异（事件顺序、usage 位置、finish\_reason 变体），Gateway 将内部事件编码为 OpenAI Compatible SSE。

### 3\.2 唯一终态

流结束只有一个原因，三态互斥、原子迁移、不可中途切换：

实现要求：单点终态发射器（guard 标志），并发发生“调用方断开、模型完成、超时”时保证只迁移一次；审计落库终态与 `terminal_reason`。

### 3\.3 Fallback 边界

首个 Token 发给客户端之前可以重试 / fallback；之后失败发送 `error` 事件并结束流，禁止换模型拼接续写。

---

## 四、取消机制（Gateway 边界最终版）

Gateway 是无状态请求级代理，不包含 Run 概念。Run 生命周期、断线重放、任务持久化属于 Harness / Agent Loop 域；工具调用的副作用管理与幂等同样归 Harness。

副作用安全论证：工具调用副作用由 Harness 管理。Harness 想让任务继续就保持连接；Harness 自身崩溃恢复后重新发起调用，幂等性由 Harness 保证。浏览器断开与 Gateway 无关（浏览器连的是 Harness）。

---

## 五、Structured Output 设计

### 5\.1 两层保证

两类 Schema 的区分：协议 Schema（网关静态 Pydantic 模型，校验请求形状，三级漏斗 L1）与业务输出 Schema（客户端请求内联携带，校验模型输出内容，L4）。网关无法预知业务结构，故 L4 在运行时取请求内联 Schema 校验输出。

演进方向：业务 Schema 可注册为命名、版本化资源（`schema://order-extract/v2`），并入 Prompt 模板模块统一设计；现阶段保持内联（SDK 兼容的硬要求）。

### 5\.2 Structured Streaming 边界

- 流式 JSON 需增量解析，不等全部 chunk 到齐；但部分 JSON 无法做 Schema 校验，最终校验在流结束后执行。

- 流式与否完全由客户端选择，网关不强制缓冲：客户端开流式即接受未校验内容实时流出（体验优先）。

- 流结束后校验失败：网关自治发起修复并先发通知（见第六节），修复耗尽才以 `error` 终态结束。

### 5\.3 输出修复（有限边界，网关自治）

修复 = 将校验错误反馈给模型重新生成的新调用，规则：

### 5\.4 修复与流式的组合

### 5\.5 通知机制：SSE 注释行

text

: \{"type":"notice","reason":"schema\_repair","attempt":1\}

- 对 OpenAI SDK 完全透明（SSE 注释行被所有标准解析器忽略）。

- 自有调用方 / 前端解析原始流可见，用于“正在重试”UI 提示。

- 重试与修复的决策权全部在网关，调用方只收通知、不做决策。

---

## 六、边界总表



# Prompt 模板管理设计方案（定稿）

## 一、设计总原则

Prompt 不是一段字符串，而是一个可发布、可复现、可评测的行为契约。 模板库统一由 Gateway 管理（文件形式），Harness 只传递“使用哪个模板的哪个版本 \+ 变量值”，渲染、校验、审计全部在网关侧闭环。

边界划分：

---

## 二、Prompt Bundle 组成

每个 Bundle 是一个目录，包含以下要素。缺少任何一项，都会导致“同一份 Prompt”在不同时期、不同环境下行为不可复现：

---

## 三、目录结构

config/prompts/

└── order\-extract/

├── v1/

│   ├── bundle\.yaml        \# 元数据：schema、few\-shot、工具契约、预算、eval 引用

│   ├── system\.jinja2

│   └── user\.jinja2

└── v2/

├── bundle\.yaml

├── system\.jinja2

└── user\.jinja2

- 文件是唯一真相源：git 版本管理、diff 评审、与 `content_hash` 天然契合。

- 启动时加载，重启生效。

- 不建 DB 表，`/admin/prompts` 仅提供查询（名称 / 版本 / hash 列表）。

---

## 四、严格模板渲染

---

## 五、版本与可追溯

### 5\.1 版本规则

- `version` 必须显式指定，禁止 `latest` 隐式解析（隐式解析破坏可复现性）。

- 同版不同 hash = 配置非法：同一 `name+version` 的 `content_hash` 与历史记录不一致时，启动校验拒绝加载；修改内容必须发新版本目录。

### 5\.2 content\_hash

- hash 对象：整个 Bundle（所有模板文件 \+ `bundle.yaml` 元数据）的规范化哈希，不是单文件。

- 用途：即使文件名没变，hash 也能暴露不可追踪的修改。

### 5\.3 Trace 四件套

每次调用记录以下四项，保证任意请求可精确回放“用了什么模型 \+ 什么提示词”：

可复现性采用事后可追溯策略（Trace 完备），不做“Bundle 强制绑定模型”的事前限制。

---

## 六、双 API 模式与冲突规则

Gateway 同时提供两种模式，同一次请求二选一：

### 模式一：Messages API（直连）

json

\{

"model": "agent\-fast",

"messages": \[\{"role": "user", "content": "\.\.\."\}\]

\}

### 模式二：Prompt API（模板）——平台内部 Agent 推荐

json

\{

"model": "agent\-fast",

"prompt": \{

"name": "order\-extract",

"version": "v2",

"variables": \{ "order\_id": "A001" \}

\}

\}

优势：统一版本、参数、Schema 与 Eval 绑定。

### 冲突规则（唯一一条）

model 取值规则：两种模式统一由请求提供（逻辑别名，走路由四步决策）。Bundle 的 `default_model` 仅为参考元数据，记录进 Trace，不做强制校验——模板管理与模型调用正交不冲突。

---

## 七、变量校验

渲染之前用 Bundle 的输入 Schema 校验变量：

- 缺失必填变量 → 400 拒绝

- 变量超长（超出 Schema 声明的 `maxLength`）→ 400 拒绝

- 类型不符 → 400 拒绝

- 校验失败不进入上游请求，错误归入三级漏斗的词汇级（复用 `invalid_request` 错误码）

---

## 八、Context 预算与 Token 估算

一套估算组件，两处复用，不为 Prompt 单独设计：

gateway/token\_estimator\.py        \# 估算渲染后 messages \+ max\_output\_tokens

├── 调用点 1：路由②能力过滤（端点 context\_window 是否容纳）

└── 调用点 2：Prompt 模式渲染后（Bundle max\_context\_tokens 预算检查）

---

## 九、处理流水线（Prompt 模式）

请求进入

▼

三级漏斗 L1/L2（Pydantic \+ 不支持字段）

▼

冲突检查：prompt 与 messages 同传 → 400

▼

Bundle 解析：name \+ version → 文件加载（未命中 → 400）

▼

输入变量 Schema 校验（缺失/超长/类型 → 400）

▼

严格渲染（StrictUndefined 沙箱）→ 完整 messages

▼

Token 估算 × 1\.1 vs Bundle context 预算（超限 → 400）

▼

输出 Schema → response\_format（驱动 L4 与结构化校验）

▼

接入统一调用链（路由 → 重试/fallback → 调用 → 审计落四件套）



# Token、Cost、Latency 与 Trace 设计方案（定稿）

## 一、设计定位

结构化 Trace 和 Cost Ledger 是 Gateway 可观测性的核心，不能只写一句日志。一次调用必须记录关联、路由、Prompt、用量、延迟、弹性、结果、错误、成本九个维度，并严格控制敏感数据。

三条铁律：

1. 写入时冻结：成本与用量在调用完成时计算并持久化，此后聚合查询只读存量，永不重算。

2. Trace 异常隔离：审计写入失败降级为 warning，绝不传播到请求链路——成功的调用不得因可观测性故障变 500。

3. 基数隔离：高基数字段（`run_id`、`prompt_hash`、完整变量）只进 Trace/日志，禁止做成 Metrics Label。

---

## 二、调用记录维度（call\_records）

---

## 三、延迟分层（total\_latency 不允许只记一个数字）

总延迟升高可能来自排队、模板加载、路由、网络或模型生成。分解为六层：

text

total\_latency\_ms

├── gateway\_queue\_ms        \# 中间件入口 → 路由开始（鉴权/限流/排队）

├── prompt\_render\_ms        \# Prompt 展开（Bundle 加载\+渲染\+变量校验），Messages 模式为 0

├── route\_ms                \# Router 四步决策

├── provider\_connect\_ms     \# 请求发出 → 收到响应头（DNS/TCP/TLS/供应商排队）

├── time\_to\_first\_token\_ms  \# 响应头 → 首个有业务意义的 delta

└── generation\_ms           \# 首个 delta → Done

打点位置：`request_id` 中间件（入口）→ normalizer（渲染前后）→ router\.resolve（前后）→ Adapter（响应头到达）→ gate\_stream（首 delta / Done）。

TTFT 口径：以第一个有业务意义的 delta（ContentDelta / ToolCallDelta）为准；连接建立事件（MessageStart）、空 delta、UsageEvent / Done 均不计入首 Token。

---

## 四、Cost Ledger：版本化价格表

禁止用今天的价格回算历史调用。 两条规则同时成立：

### 4\.1 写入时冻结（硬规则）

调用完成时按生效价格计算成本并持久化，聚合查询只读存量 cost，永不重算。

### 4\.2 价格表版本化（配置）

yaml

endpoints:

- model: gpt\-4o\-mini

prices:

- \{ effective\_from: "2026\-01\-01", input\_per\_1m: 0\.15, output\_per\_1m: 0\.60 \}

- \{ effective\_from: "2026\-06\-01", input\_per\_1m: 0\.10, output\_per\_1m: 0\.40, cached\_input\_per\_1m: 0\.05 \}

- 计费按调用发生时间选生效价格条目。

- 缓存命中 token 单独计价（`cached_input_per_1m`）。

- 每次调用记录 `price_version`（生效条目的 `effective_from`），审计可复算验证。

---

## 五、敏感数据控制

不要默认把完整 Prompt 和模型输出写进普通日志——它们可能包含源代码、个人信息、密钥或业务数据。内容策略独立配置：

yaml

audit:

store\_content: masked        \# none \| sample \| masked \| full（默认 masked）

sample\_rate: 0\.01            \# sample 模式的采样率

mask\_patterns:               \# 正则脱敏（密钥/证件号等）

\- "sk\-\[a\-zA\-Z0\-9\]\+"

\- "AKIA\[0\-9A\-Z\]\{16\}"

retention\_days: 90           \# 内容保留期限，超期只留指标不留内容



---

## 六、Trace 事件示例

\{

"event": "llm\.call\.completed",

"trace\_id": "tr\_01",

"run\_id": "run\_01",

"step\_id": "step\_03",

"call\_id": "call\_07",

"requested\_model": "agent\-structured",

"provider": "provider\-b",

"resolved\_model": "provider\-b/schema\-model\-2026\-08",

"prompt": \{

"name": "task\_planner",

"version": "v1",

"hash": "a3f9c2\.\.\."

\},

"usage": \{

"input\_tokens": 1812,

"output\_tokens": 226,

"cached\_tokens": 0,

"reasoning\_tokens": 0

\},

"latency": \{

"ttft\_ms": 487,

"total\_ms": 1632

\},

"retry\_count": 0,

"fallback\_count": 0,

"finish\_reason": "stop",

"output\_validation": "passed"

\}

---

## 七、指标与日志的分工

硬性约束：`user_id`、`run_id`、`prompt_text` 等高基数字段禁止作为 Metrics Label，否则监控系统基数爆炸。



# 错误处理、重试、限流与资源边界设计方案（定稿）

## 一、设计总原则

错误处理必须按调用生命周期分类分级。重试由次数、总截止时间和错误类型共同约束；流式有首 Token 边界；并发限制比 QPS 更重要；取消传播和幂等语义必须明确。

---

## 二、调用生命周期与错误分级

text

认证 → 请求校验 → Prompt 渲染 → 能力路由 → 排队   → 建立连接 → 等待首 Token → 持续生成 → 输出校验 → 记账

双维度错误模型：

- Layer（L1\~L4 / REQUEST）：驱动弹性语义（retryable / fallbackable）。

- stage（新增，10 阶段）：驱动观测聚合（排障时按阶段统计），附详细中文注释说明各阶段含义与判据。

---

## 三、错误归一化

对客户端返回稳定、最小的信息；完整堆栈与供应商原始错误体只进入受控内部日志与审计。

text

DomainError├── message   → 客户端可见：稳定、最小（如 "Provider rate limited"）└── detail    \# 仅内部：原始错误体、堆栈、供应商响应，永不外发

`to_openai_body` 只输出 `message + code + request_id`；`detail` 只进审计与内部日志。

---

## 四、有边界的指数退避

重试三重约束（已落地）：

429 尊重 `Retry-After`，且等待时间不得超过剩余预算，超过则转 fallback。

---

## 五、Streaming 重试边界

流式调用在发送第一个业务事件前失败，可以重新连接或 Fallback；一旦向客户端发出文本，不能透明地从头生成再拼接，必须发出 `error` 事件并保存部分输出。

否则会产生：重复文本、不同模型风格混合、工具参数前后不一致、实际 Token 与客户端内容无法对账、用户看到的输出与 Trace 不一致。

补充规则：中途失败时已流出的部分内容必须持久化（经敏感数据策略脱敏后写入 `call_records.content`），保证“用户看到的”与“Trace 记录的”一致。

---

## 六、多层并发限制

模型请求持续时间长，只限 QPS 仍会堆积大量并发连接。四层限制：

yaml

limits:  global\_concurrency: 200              *\# 全局并发（信号量）*  provider:    openai: \{ concurrency: 50 \}        *\# 每供应商并发*  tenant:    default: \{ rpm: 60, concurrency: 10 \}   *\# 每租户 QPS \+ 并发（api\_keys 表可覆盖）*  model:    agent\-fast: \{ tpm: 100000 \}        *\# 每模型 Token/分钟（估算值预先计数）*

实现规则：

- 并发 = `asyncio.Semaphore`；QPS = 令牌桶；TPM = 滑动窗口估算计数。

- 获取失败立即拒绝 `429 + Retry-After`，不排队等待（等待消耗调用方预算，堆积正是要防的事）。

- 并发槽生命周期 = 整个流（入口 acquire，流结束/取消/失败时 release），不是请求入口瞬间。

- 拒绝归入 `stage=queue`，写审计 `status=rejected`。

---

## 七、Backpressure

当前架构为拉取式流式（async generator 逐事件 yield）：客户端消费慢时生成器在 `yield` 处暂停，TCP 窗口自然回压上游，不存在内存队列。

固化为架构约束：

1. 禁止引入无界缓冲。

2. 若未来引入缓冲（如多订阅扇出）：有界队列 \+ 满时背压上游。

3. 终态、错误、usage、工具调用事件享有保留优先级——队列满时宁可丢中间 delta，不丢这四类。

---

## 八、幂等性

`Idempotency-Key` 避免客户端重复提交创建多个逻辑调用，但不能假设模型端点不会执行两次（除非供应商提供相同保证）。

Gateway 保存：幂等键、请求指纹、当前状态、已存在的响应、供应商请求 ID。

---

## 九、取消传播（已定稿，重述）

# Fast\-llm\-Gateway 网关测试方案（定稿提示词）

---

## 一、测试总策略

不要只验证接口返回 200。 必须验证错误路径、边界行为、副作用和敏感数据不泄漏。

全部测试离线可跑（CI 友好），不依赖真实供应商与真实 API Key；真实供应商冒烟保留为手动步骤，不进测试套件。

### 两级测试替身（不混用）

### 测试前置改造（随测试一起落地）

---

## 二、Adapter Contract Test（MockTransport 驱动）

每个 Adapter 通过同一组契约测试，验证请求翻译与响应翻译符合协议：

- 普通文本归一化

- `finish_reason` 映射（`stop` / `length` / `tool_calls` / `content_filter` 归一化）

- usage 缺失与存在（含 `cached` / `reasoning` 细目提取）

- 流式 delta 顺序

- 429（含 `Retry-After` 提取）、401、5xx、超时映射为稳定错误协议

- 非流式端点事件合成路径（`streaming=false`）

- `provider_request_id` 从响应头提取

- 请求体翻译：token 参数命名映射、`tools` / `response_format` 回填

剔除项：

- “JSON Schema 支持声明与真实行为一致”不做离线断言——声明与供应商真实行为的一致性归上线探针 / 人工验证。

- “客户端取消”移至 Streaming 测试（属 `gate_stream` 职责）。

---

## 三、Router 测试

验证路由策略正确性：

- 能力匹配过滤（缺 `tools` / `vision` / `json_schema` / `api_shape` 的端点被剔除，原因记录为 `capability`）

- 优先级与四维评分排序（`priority` / `cost` / `health` / `latency`）

- fallback 顺序 = 评分降序，首元素即 winner

- 候选拒绝原因正确记录（`step` \+ `reason`）

- 熔断端点被策略过滤剔除，原因记录为 `circuit_open`

- 评分同分时按配置顺序稳定决胜

- `policy_version` 随决策记录（Eval 数据契约完整性）

- 无合规端点时抛 `all_providers_exhausted` 且携带全部拒绝明细

---

## 四、重试测试（不真的等待）

用 MockTransport / Fake Adapter 模拟超时与错误，时钟与 sleep 用 monkeypatch 注入（`asyncio.sleep` \+ `time.monotonic`），测试零真实等待，不改生产代码签名。

必须覆盖：

- 不可重试错误只调用一次（如 L3 协议错误不重试）

- 429 在预算内重试，且尊重 `Retry-After`

- 下一次退避超过剩余预算时立即终止（不执行那次重试）

- SDK 内部重试被禁用（断言 Adapter 传输层无重试配置，防回归）

- 每次 attempt 都写入 Trace（依赖前置改造 ②，断言 attempts 数 == 真实调用次数）

- Fallback 不超过候选列表（链耗尽返回 `all_providers_exhausted`，携带完整轨迹）

---

## 五、Streaming 测试

验证 SSE 事件序列正确性：delta 顺序、Usage 事件、终态、错误中断行为。

必须覆盖：

- 第一个 delta 立即到达（TTFT 打点以首个业务 delta 为准）

- UTF\-8 字节跨 chunk 不乱码（多字节字符横跨两个 chunk 的字节流样本）

- 客户端断开传播取消（`GeneratorExit` → 终态 `cancelled` → 上游流关闭）

- 完成、失败、取消只出现一个终态（原子迁移，并发交错下唯一）

- 发送文本后不透明重试（首 chunk 后失败 → `error` 事件终止，无重试无拼接）

- 慢消费者背压：拉取式流式下生产者不超前（`anext` 逐条拉取，断言事件只在被拉取时产出）

- usage 只计算一次（聚合去重）

- 中途失败时部分输出持久化（用户所见与 Trace 一致）

---

## 六、Structured Output 测试

验证 JSON 提取、Schema 校验、修复尝试次数、校验失败的错误返回。

固定样本：

剔除项：

- “Schema 合法但业务规则不合法”样本本期不测——业务规则引擎（`validation/rules/`）未实现，validation 模块落地后补测。

---

## 七、可观测性测试

验证 Trace、Metrics、Cost Ledger 正确记录每次调用的关键字段。一次成功、重试成功、Fallback 成功和最终失败都必须产生完整 Trace。

必须断言：

- 每次调用产生完整 Trace（九维度字段齐全）

- `requested_model` 与 `resolved_model` 都记录

- `attempts` 与真实调用次数一致（依赖前置改造 ②）

- 失败路径也有 Trace（`rejected` / `failed_at_L1/L2` / `cancelled` 三种终态）

- 成本写入时冻结：`price_version` 记录生效条目，聚合只读存量不重算

- 敏感字段不泄漏：日志与 Trace 不含 API Key、Authorization 头、完整 Prompt（按 `masked` 档位脱敏）、Python 堆栈；`detail` 中的供应商原始错误体只进审计不进客户端响应

- Metrics 标签只含白名单字段（`alias` / `provider` / `status` / `error_code` / `terminal_state`），无高基数字段

---

## 八、目录与基建

tests/

├── fixtures/              \# 样例 Bundle、最小 config\.yaml、假价格表

├── fakes/                 \# Fake Adapter（可编程事件/错误注入）、内存 TraceRepo

├── unit/                  \# 纯逻辑：路由/健康/重试预算/幂等/许可控制/渲染/成本/错误映射

├── contract/              \# 第 1 类：Adapter 契约（MockTransport）

└── integration/           \# ASGI 真实请求：三级漏斗/流式/幂等/限流/fallback 端到端

约束：

- 测试全程离线

- 时钟与 sleep 一律 monkeypatch

- 不使用真实 API Key

- dev 依赖组（`pytest` / `pytest-asyncio`）已就绪





# 补充需求与验收条件（评价缺陷反推）

> 说明：以下内容基于项目评价反馈提炼的补充需求与硬性验收标准。各项要求与缺陷一一对应，必须全量满足方可视为验收通过。
> 
> 

---

## 一、 协议适配的真实性要求

1. 拒绝伪适配：声明支持的每一种上游协议（如 Chat Completions、Responses）必须有完整真实的适配实现，不允许占位、转发伪装或仅覆盖主路径。适配须覆盖：请求构造、流式事件全量映射（含未知事件的宽容忽略策略）、非流式降级路径、usage 统计口径（含各终态下的 usage 所在位置差异）、错误映射。

2. 真实调用记录：每种协议 × 每个接入模型的组合，须有经供应商官方接口的可复现验收记录，至少包含：使用的模型、协议、上游请求 ID、token 用量、延迟。未留下验收记录的组合视为未完成。

---

## 二、 结构化输出的端到端可信

3. 全档位校验：`response_format` 的所有档位都必须有对应的本地校验：`json_schema` 档做全量 Schema 校验；`json_object` 档至少做“可解析为合法 JSON 且非空”的 parse\-only 校验。任何档位都不允许“声明了却不校验”。

4. 规范化交付：交付给客户端的结构化内容必须是规范化形态。上游输出包裹 Markdown 围栏等杂质时，网关应剥离后以规范 JSON 交付，并在流式场景以明确的通知事件告知客户端丢弃此前累积内容。

5. 口径统一：校验失败的请求必须走统一的重试/修复/拒绝口径，且审计终态必须是失败——绝不允许“客户端收到错误、审计留下成功记录”的口径分裂。审计记录应一次性写入真实终态（write\-once），而非先记成功再事后改判。

---

## 三、 流式终态的诚实口径

6. 断流不记成功：上游流未收到正常终结事件就耗尽（断流）不得记为成功完成。已流出部分内容时，应向客户端发出错误事件并记失败终态；未流出任何内容时，按可重试错误处理。断流应有专属错误语义（可重试、可切换备用端点），与“正常完成”严格区分。

7. 合成默认结束原因：上游终结信号不含结束原因时，网关应合成默认结束原因，避免合法流被误判为断流。

---

## 四、 限流的真实生效与模型独立性

8. 全量真实生效：配置的每一项限流（全局并发、租户速率、租户并发、供应商并发、模型级 TPM）都必须在真实请求路径上生效计数。模型级 TPM 应以网关自行估算的 token 量（输入估算 \+ 输出预留）在准入时扣减，并可用上游返回的真实用量事后对账修正；用于配额的任何数字不得来自客户端自报。

9. 模型独立记账：模型级限流必须按模型独立记账。模型 A 超额返回 `429` 时，模型 B 必须仍可正常调用；限流窗口到期后应自动恢复。这三条构成验收用例。

10. 动态生效：按 API Key 维度的配额覆盖（数据库配置）新建或修改后应无需重启即生效。

---

## 五、 审计与可观测性的出口全覆盖

11. 拒绝也需留痕：每一个对外可复现的出口都要有审计或可查询依据，包括：成功、失败、入口拒绝（`401/422/429` 等）。许可拒绝（`429`）允许以“无端点”形态留痕，但终态应与执行失败区分（`rejected ≠ failed`）。

12. 耗时记录补全：失败调用的总耗时必须真实。任何失败路径（包括首 token 之前的失败）的耗时记录不得为 0。

13. 内容留痕分离：审计内容口径——思维链与回答内容分离存储；审计保留被校验拒绝的输出原文（仅内部可见）以供取证。

---

## 六、 错误语义的分级与保真

14. 信息隔离：错误信息分级——对客户端的消息最小化、稳定、不指摘；上游原始状态码、响应摘要、堆栈等只进受控日志与审计，永不外发。

15. 4xx 语义保真：上游 4xx 错误（参数被上游拒绝）不得统一改写为 5xx。应保留客户端错误类别（可归并为统一的 `400` 语义，上游真实状态码留在审计明细中），且不触发无意义的重试与备用切换。上游 `401/403`（网关凭证问题）维持 5xx 语义，不混入 4xx 通道。

---

## 七、 配置即契约

16. 配置项纯洁性：配置文件中不允许存在声明了但无消费点的配置项；删除功能时必须同步删除其配置项与文档。配置注解必须与实际字段一一对应（字段路径、默认值、生效语义），注解描述不得超出实现的真实行为。





