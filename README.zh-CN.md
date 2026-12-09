# Fast-llm-Gateway

[English](README.md) | **简体中文**

基于 FastAPI + Pydantic 的 OpenAI Compatible LLM 网关：统一接入多个 OpenAI-compatible Provider，提供模型别名、重试、fallback、流式输出、四层调用校验、调用审计与指标持久化。

## 功能特性

- **OpenAI Compatible API** — `/v1/chat/completions` 与 `/v1/responses` 双形态（流式/非流式），双形态各自支持能力门控的结构化输出（`response_format` / `text.format`），FastAPI + Pydantic 构建
- **协议桥接** — 客户端契约与上游协议解耦：原生优先分派 + Chat↔Responses 自动互译兜底，任一客户端契约可达全部已配置模型
- **多 Provider 配置** — 通过 `config/config.yaml` 声明多个 OpenAI-compatible Provider，API Key 经环境变量注入
- **模型别名** — 对外暴露稳定别名，内部映射到具体 Provider/模型，切换上游对客户端透明
- **重试与 Fallback** — 按错误层级可配置的重试策略（指数退避、尊重 Retry-After）与多 Provider fallback 链，别名级预算守门
- **四层调用成功校验** — Transport（DNS/超时/连接）→ Provider（429/5xx/认证）→ Protocol（缺 choices/未知事件）→ Semantic（Schema 与声明式业务规则）
- **流式输出** — SSE 转发，采集 TTFT，首 chunk 闸门与终态机，思维链一等公民（chat `delta.reasoning_content` / responses reasoning 输出项）
- **Prompt 模板** — 文件即真相源，name+version+hash 不可变，沙箱渲染与 context 预算守门
- **调用审计与指标** — PostgreSQL 持久化九维度 Trace、逐跳 attempts、成本冻结、前置拒绝统一审计（REJECTED）、Prometheus 指标
- **鉴权与限流** — API Key 鉴权（哈希存储 + admin 发放接口）、四层许可（全局/租户/供应商/TPM）
- **幂等** — 非流式请求 Idempotency-Key 支持，内存/PG 双模式 single-flight
- **健康检查与管理接口** — `/health`、`/health/providers`、熔断状态机 + 主动探测、`/admin/keys` 密钥发放

## 技术栈

FastAPI · Pydantic · httpx (async) · PostgreSQL (SQLAlchemy 2.0 async + asyncpg) · Alembic

## 快速开始（开发环境）

所有命令在**仓库根目录**执行（`alembic.ini` 所在位置）：

```bash
# 1. 创建虚拟环境并安装依赖
python -m venv .venv
pip install -e ".[dev,tiktoken,storage]"

# 2. 启动 PostgreSQL（Docker——首次启动自动创建 fast_llm_gateway 空库）
docker compose -f deploy/docker-compose.yml up -d
#   使用已有/外部 PostgreSQL？Alembic 不会创建数据库——
#   请先手动创建空库，再执行后续迁移：
#   psql -U postgres -c "CREATE DATABASE fast_llm_gateway;"

# 3. 配置环境变量
cp .env.example .env   # 然后填入取值，或直接导出：
#   PowerShell: $env:DATABASE_URL = "postgresql+asyncpg://user:password@localhost:5432/fast_llm_gateway"
#   bash:       export DATABASE_URL="postgresql+asyncpg://user:password@localhost:5432/fast_llm_gateway"
#   可选：GATEWAY_ADMIN_KEY（不配置则 /admin/keys 关闭）、按 config.yaml 中 api_key_env 设置供应商 Key

# 4. 编辑 config/config.yaml，配置 Provider 与模型别名

# 5. 运行迁移建表（必须先于应用启动执行）
alembic upgrade head

# 6. 启动应用
uvicorn fast_llm_gateway.main:app --reload
```

**验证：**

```bash
pytest tests/ -q                    # 246 个测试，全离线
curl http://localhost:8000/health   # {"status": "ok"}
```

> **顺序约束**：`alembic upgrade head` 必须先于应用启动（应用只消费已存在的表）。
> **无数据库也能跑**：跳过第 2/3/5 步——未配置 `DATABASE_URL` 时自动降级（审计不落库、env 鉴权、内存幂等），适合纯本地调试。

## 使用示例

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer <your-gateway-api-key>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "agent-default-kimi",
    "messages": [{"role": "user", "content": "你好"}],
    "stream": true
  }'
```

`model` 字段填写在 `config.yaml` 中定义的别名，网关自动完成路由、重试与 fallback。

**如何获取 `<your-gateway-api-key>`**——通过 admin 接口发放（明文仅创建时返回一次，库中只存 sha256 哈希）：

```bash
curl -X POST http://localhost:8000/admin/keys \
  -H "X-Admin-Key: <GATEWAY_ADMIN_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"name": "my-app", "rate_limit": 60}'
```

拿到返回的明文 Key 后按 `Authorization: Bearer <key>` 使用。开发模式（未配置 `DATABASE_URL`）下，`GATEWAY_API_KEYS` 环境变量中列出的任意 Key 也可直接使用。

## 项目结构

```
src/fast_llm_gateway/
├── api/          # OpenAI 兼容路由与管理接口（双形态入站/出站翻译）
├── schemas/      # Pydantic 请求/响应模型
├── core/         # 配置加载与日志
├── providers/    # Provider 抽象与注册表（错误归一化）
├── gateway/      # 路由、重试、fallback、流式闸门、健康状态机与主动探测
├── validation/   # L4 业务规则引擎（regex/enum/closed_enum/business_rule）
├── prompts/      # Prompt 模板、变量与版本管理（不可变契约）
├── middleware/   # 鉴权与限流
├── audit/        # 调用审计（Trace/成本/指标）
└── storage/      # PostgreSQL 持久化与迁移
```

详细设计见 [docs/architecture.md](docs/architecture.md)。

## 执行流程

一次 `POST /v1/chat/completions` / `POST /v1/responses` 调用的完整生命周期：

```mermaid
flowchart TD
    A[Client<br>curl / SDK / Harness] --> B[request_id 中间件]
    B --> C{AuthMiddleware 鉴权<br>api_keys 表 / env 双模式}
    C -->|401| ERR[统一错误体]
    C --> D[幂等检查<br>内存 / PG 双模式]
    D --> E[L1 语法 → L2 词汇 → Prompt 展开<br>入站 normalizer 归一化]
    E --> F[Router 四步<br>候选 → 能力 → 策略熔断 → 评分]
    F --> G[route_decisions 持久化]
    F --> H[四层许可<br>全局/租户/供应商/TPM]
    H -->|429| ERR
    H --> I[Fallback×Retry 循环<br>别名级预算守门]
    I --> J[Adapter 动态流式<br>L1/L2/L3 错误归一化]
    J --> K[gate_stream 首 chunk 闸门 + TTFT]
    K --> L[出站编码<br>chat to_sse / responses to_responses_sse]
    L --> M[L4-a Structured Schema 校验 + 自治修复]
    M --> N[L4-b SemanticValidator 业务规则<br>audit_only 记录 / truncate 422]
    N --> O[终态机 completed / failed / rejected]
    O --> P[call_records 九维度 + call_attempts 逐跳<br>PostgreSQL 五表 / repo=None 降级]
    Q[HealthProber 主动探测<br>仅熔断期间 GET /models，默认关闭] -.->|record_probe 关闸| F
```

完整彩色版（泳道配色 + 拒绝分支 + 管理面）：[docs/gateway-flow.html](docs/gateway-flow.html)（浏览器直接打开）。

## 存储与密钥发放

**环境变量（只走 env，不进 config.yaml）：**

| 变量 | 说明 |
|---|---|
| `DATABASE_URL` | PostgreSQL 连接串（`postgresql+asyncpg://...`）。配置即启用：审计三写落库、api_keys 表 DB 鉴权、idempotency_keys 表幂等；未配置自动降级（审计仅日志、env 鉴权、内存幂等） |
| `GATEWAY_ADMIN_KEY` | admin 密钥发放接口引导 Key（`X-Admin-Key` 头）；未配置时 `/admin/keys` 关闭（404），防裸奔 |

**`.env` 自动加载：** 应用入口与 Alembic CLI 启动时均自动读取仓库根目录 `.env`（python-dotenv）。优先级链：**真实环境变量 > .env 文件 > 代码默认值**（.env 是兜底，环境变量是权威——生产机密不会被本地文件顶替）。`.env` 已被 `.gitignore` 排除，机密绝不入库；生产环境用部署平台注入真实环境变量。

**迁移：**

```bash
alembic upgrade head          # 建五表：call_records / call_attempts / route_decisions / api_keys / idempotency_keys
alembic upgrade head --sql    # 离线生成 DDL 脚本（无需真实数据库）
```

**真实 PG 手动冒烟：**

```bash
# 1. 迁移建表
DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/fast_llm_gateway alembic upgrade head

# 2. 启动网关（DATABASE_URL + GATEWAY_ADMIN_KEY 已配置）
uvicorn fast_llm_gateway.main:app

# 3. 发放一把调用方 Key（明文仅本次返回一次，库中只存 sha256 哈希）
curl -X POST http://localhost:8000/admin/keys \
  -H "X-Admin-Key: <GATEWAY_ADMIN_KEY>" -H "Content-Type: application/json" \
  -d '{"name": "smoke", "rate_limit": 60}'

# 4. 用发放的 Key 调用（DB 模式鉴权 + 租户 RPM 生效）
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer gw-<上一步返回的明文>" \
  -H "Content-Type: application/json" \
  -d '{"model": "<别名>", "messages": [{"role": "user", "content": "hi"}]}'

# 5. 核验落库：call_records / route_decisions / idempotency_keys（非流式带 Idempotency-Key 调两次）
```

## 文档

- [架构文档](docs/architecture.md) — 请求流程、四层校验、配置与数据模型设计
- [断言清单](docs/test-assertions.md) — 246 条测试断言登记（覆盖统计与管理）

## 状态

全部功能域已落地：双形态 API（Chat/Responses 双模式 + 幂等）、协议桥接与双形态结构化输出、四层调用成功校验（含业务规则引擎）、Prompt 行为契约、可观测性（Trace 九维度 + 逐跳 + 前置拒绝统一审计 + Metrics）、storage 持久化（五表 + Alembic + 双模式）、鉴权/限流/密钥发放、健康状态机 + 主动探测。246 个测试全离线通过。
