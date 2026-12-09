# Fast-llm-Gateway 接口文档

> 本文件由 `scripts/generate_api_doc.py` 从 openapi.json 自动生成，请勿手改；
> 再生成命令：`.venv\Scripts\python.exe scripts\generate_api_doc.py`

### GET /admin/keys — 密钥列表

鉴权：X-Admin-Key 头（GATEWAY_ADMIN_KEY 引导）

**返回参数**（200）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `[]` | object[] | 是 | 密钥数组，元素字段：id / name / rate_limit / is_active（不含哈希与明文） |

### POST /admin/keys — 创建 API 密钥

鉴权：X-Admin-Key 头（GATEWAY_ADMIN_KEY 引导）

**请求参数**（application/json）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `name` | string | 是 | 密钥名称（标识调用方） |
| `rate_limit` | int | 否 | 该密钥的租户 RPM 上限 |

**返回参数**（201）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | int | 是 | 密钥主键 |
| `key` | string | 是 | 生成的 API 密钥明文（仅此一次返回，库中只存 sha256 哈希） |
| `name` | string | 是 | 密钥名称 |
| `rate_limit` | int | 是 | 该密钥的租户 RPM 上限 |

### POST /admin/keys/{key_id}/deactivate — 停用密钥

鉴权：X-Admin-Key 头（GATEWAY_ADMIN_KEY 引导）

路径参数：`key_id`（int，必填）

**返回参数**（200）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | int | 是 | 被停用的密钥主键 |
| `is_active` | bool | 是 | 停用结果（恒为 false） |

### GET /admin/prompts — Prompt 注册表查询

鉴权：X-Admin-Key 头（GATEWAY_ADMIN_KEY 引导）

**返回参数**（200）：

（响应为运行时 dict，无固定 Schema）

### GET /health — 健康检查

鉴权：公开（免鉴权）

**返回参数**（200）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `status` | string | 是 | 固定为 ok（仅报告进程存活） |

### GET /health/providers — 端点健康快照

鉴权：公开（免鉴权）

**返回参数**（200）：

（响应为运行时 dict，无固定 Schema）

### GET /metrics — Prometheus 指标

鉴权：公开（免鉴权）

**返回参数**（200）：

（响应为运行时 dict，无固定 Schema）

### POST /v1/chat/completions — 对话补全（Messages/Prompt 双模式）

鉴权：HTTPBearer（API Key）

**请求参数**（application/json）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `model` | string | 是 | 逻辑模型别名（非上游模型名，实际端点由网关路由决定） |
| `messages` | object[] \| null | 否 | 对话消息列表：Messages API 模式必填；Prompt 模式必须为空 |
| `messages[].role` | `system` \| `user` \| `assistant` \| `tool` | 是 | 消息角色 |
| `messages[].content` | string \| object \| object[] \| null | 否 | 消息内容（纯文本或多模态分片数组） |
| `messages[].name` | string \| null | 否 | 参与者名称（可选，用于区分同角色发言方） |
| `messages[].tool_calls` | object[] \| null | 否 | assistant 消息发起的工具调用列表 |
| `messages[].tool_call_id` | string \| null | 否 | tool 角色消息对应的工具调用标识 |
| `prompt` | object \| null | 否 | Prompt API 模式：模板引用（与 messages 二选一） |
| `prompt.name` | string | 是 | 模板名 |
| `prompt.version` | string | 是 | 模板版本，必须显式指定，禁止 latest 隐式解析 |
| `prompt.variables` | object | 否 | 模板渲染变量 |
| `stream` | bool | 否 | 是否流式输出（SSE） |
| `stream_options` | object \| null | 否 | 流式选项（仅 stream=true 时生效） |
| `stream_options.include_usage` | bool | 否 | 流式末 chunk 是否携带 token 用量 |
| `temperature` | float \| null | 否 | 采样温度，越高越发散 |
| `top_p` | float \| null | 否 | 核采样概率阈值 |
| `max_tokens` | int \| null | 否 | 最大输出 token 数（旧命名，兼容保留） |
| `max_completion_tokens` | int \| null | 否 | 最大输出 token 数（新命名，优先） |
| `stop` | string \| string[] \| null | 否 | 停止序列（命中即停止生成） |
| `tools` | object[] \| null | 否 | 可用工具列表 |
| `tools[].type` | string | 否 | 工具类型，固定为 function |
| `tools[].function` | object | 是 | 函数定义 |
| `tool_choice` | `auto` \| `none` \| `required` \| null | 否 | 工具调用策略 |
| `parallel_tool_calls` | bool \| null | 否 | 是否允许并行工具调用 |
| `response_format` | object \| null | 否 | 响应格式要求（结构化输出） |
| `response_format.type` | `text` \| `json_object` \| `json_schema` | 是 | 输出格式类型 |
| `response_format.json_schema` | object \| null | 否 | json_schema 类型时的结构化输出规格 |
| `seed` | int \| null | 否 | 随机种子（尽力复现） |

**返回参数**（200）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | 是 |  |
| `object` | string | 否 |  |
| `created` | int | 是 |  |
| `model` | string | 是 |  |
| `choices` | object[] | 是 |  |
| `choices[].index` | int | 否 |  |
| `choices[].message` | object | 是 |  |
| `choices[].finish_reason` | string \| null | 否 |  |
| `usage` | object \| null | 否 |  |
| `usage.prompt_tokens` | int | 是 |  |
| `usage.completion_tokens` | int | 是 |  |
| `usage.total_tokens` | int | 是 |  |
| `usage.prompt_tokens_details` | object \| null | 否 |  |
| `usage.completion_tokens_details` | object \| null | 否 |  |

### GET /v1/models — 列出可用逻辑模型别名

鉴权：HTTPBearer（API Key）

**返回参数**（200）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `object` | string | 是 | 固定为 list |
| `data[].id` | string | 是 | 逻辑模型别名 |
| `data[].object` | string | 是 | 固定为 model |
| `data[].created` | int | 是 | 进程启动时间戳 |
| `data[].owned_by` | string | 是 | 固定为 fast-llm-gateway |

### POST /v1/responses — Responses 形态调用

鉴权：HTTPBearer（API Key）

**请求参数**（application/json）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `model` | string | 是 | 逻辑模型别名（非上游模型名，实际端点由网关路由决定） |
| `input` | string \| object[] | 是 | 输入：纯文本或消息列表 |
| `instructions` | string \| null | 否 | 系统级指令（最高优先级行为约束） |
| `stream` | bool | 否 | 是否流式输出（SSE） |
| `max_output_tokens` | int \| null | 否 | 最大输出 token 数 |
| `temperature` | float \| null | 否 | 采样温度，越高越发散 |
| `top_p` | float \| null | 否 | 核采样概率阈值 |
| `tools` | object[] \| null | 否 | 可用工具列表 |
| `tools[].type` | string | 否 | 工具类型，固定为 function |
| `tools[].function` | object | 是 | 函数定义 |
| `tool_choice` | `auto` \| `none` \| `required` \| null | 否 | 工具调用策略 |
| `text` | object \| null | 否 | 输出文本配置（format 结构化约束） |
| `text.format` | object | 是 |  |

**返回参数**（200）：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | 是 |  |
| `object` | string | 否 |  |
| `created_at` | int | 是 |  |
| `status` | string | 是 |  |
| `model` | string | 是 |  |
| `output` | object[] | 否 |  |
| `usage` | object \| null | 否 |  |
| `usage.input_tokens` | int | 是 |  |
| `usage.input_tokens_details` | object \| null | 否 |  |
| `usage.output_tokens` | int | 是 |  |
| `usage.output_tokens_details` | object \| null | 否 |  |
| `usage.total_tokens` | int | 是 |  |
| `error` | object \| null | 否 |  |

## 通用错误响应

所有 4xx/5xx 错误返回 OpenAI 兼容错误体：

```
{"error": {"message": "...", "type": "...", "param": null, "code": "..."}}
```

401（鉴权失败）/ 422（业务规则或参数校验失败）等均按此形状返回；流式中途失败经 error 事件传递同形结构。
