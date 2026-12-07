"""接口文档生成器：从运行时 openapi.json 半自动生成 docs/api.md（单一真相源，勿手写双份）。

用法：.venv\\Scripts\\python.exe scripts\\generate_api_doc.py
（无需启动服务/数据库：直接 import app 取 OpenAPI schema）
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from fast_llm_gateway.main import app  # noqa: E402

OUTPUT = Path(__file__).parent.parent / "docs" / "api.md"

# 鉴权方案按路径前缀归类（OpenAPI 未声明 securityScheme，网关在中间件/依赖层实现）
_AUTH_MAP = (
    ("/admin/", "X-Admin-Key 头（GATEWAY_ADMIN_KEY 引导）"),
    ("/v1/", "HTTPBearer（API Key）"),
)
_PUBLIC = {"/health", "/health/providers", "/metrics"}

# 响应为运行时 dict（无固定 Schema）的接口补充说明行：半自动生成的手工补丁点。
# openapi.json 不含这些字段结构，在此登记以补全文档；改动路由返回结构时需同步更新。
_RESPONSE_NOTES: dict[tuple[str, str], list[tuple[str, str, bool, str]]] = {
    ("post", "/admin/keys"): [
        ("id", "int", True, "密钥主键"),
        ("key", "string", True, "生成的 API 密钥明文（仅此一次返回，库中只存 sha256 哈希）"),
        ("name", "string", True, "密钥名称"),
        ("rate_limit", "int", True, "该密钥的租户 RPM 上限"),
    ],
    ("get", "/admin/keys"): [
        ("[]", "object[]", True, "密钥数组，元素字段：id / name / rate_limit / is_active（不含哈希与明文）"),
    ],
    ("post", "/admin/keys/{key_id}/deactivate"): [
        ("id", "int", True, "被停用的密钥主键"),
        ("is_active", "bool", True, "停用结果（恒为 false）"),
    ],
    ("get", "/v1/models"): [
        ("object", "string", True, "固定为 list"),
        ("data[].id", "string", True, "逻辑模型别名"),
        ("data[].object", "string", True, "固定为 model"),
        ("data[].created", "int", True, "进程启动时间戳"),
        ("data[].owned_by", "string", True, "固定为 fast-llm-gateway"),
    ],
    ("get", "/health"): [
        ("status", "string", True, "固定为 ok（仅报告进程存活）"),
    ],
}


def _resolve(spec: dict, schema: dict) -> dict:
    """解析 $ref 到 components/schemas 的实际定义（只解一层引用链）。"""
    while "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        schema = spec["components"]["schemas"][name]
    return schema


def _type_name(spec: dict, schema: dict) -> str:
    """字段类型的简约展示：object/array/基础类型/anyOf 联合。"""
    schema = _resolve(spec, schema)
    if "anyOf" in schema:
        return " \\| ".join(_type_name(spec, s) for s in schema["anyOf"])
    type_ = schema.get("type", "")
    if type_ == "array":
        return f"{_type_name(spec, schema.get('items', {}))}[]"
    if type_ == "object" and "properties" not in schema:
        return "object"
    if "enum" in schema:
        return " \\| ".join(f"`{v}`" for v in schema["enum"])
    return {"string": "string", "integer": "int", "number": "float", "boolean": "bool"}.get(type_, type_ or "object")


def _expandable(spec: dict, schema: dict) -> dict:
    """取可展开的对象/数组分支：anyOf 中取第一个非 null 分支。"""
    schema = _resolve(spec, schema)
    if "anyOf" in schema:
        for sub in schema["anyOf"]:
            sub = _resolve(spec, sub)
            if sub.get("type") != "null":
                return sub
        return {}
    return schema


def _rows(spec: dict, schema: dict, prefix: str = "", depth: int = 0) -> list[tuple[str, str, bool, str]]:
    """schema properties → 表格行（字段, 类型, 必填, 说明）；嵌套对象/数组点路径展开一层。"""
    schema = _resolve(spec, schema)
    rows: list[tuple[str, str, bool, str]] = []
    required = set(schema.get("required", []))
    for name, prop in schema.get("properties", {}).items():
        rows.append((f"{prefix}{name}", _type_name(spec, prop), name in required, prop.get("description", "")))
        if depth >= 1:  # 只展开一层，保持表格简约
            continue
        branch = _expandable(spec, prop)
        if branch.get("type") == "object" and "properties" in branch:
            rows.extend(_rows(spec, branch, f"{prefix}{name}.", depth + 1))
        elif branch.get("type") == "array":
            item = _expandable(spec, branch.get("items", {}))
            if item.get("properties"):
                rows.extend(_rows(spec, item, f"{prefix}{name}[].", depth + 1))
    return rows


def _table(rows: list[tuple[str, str, bool, str]]) -> list[str]:
    """渲染 Markdown 表格。"""
    lines = ["| 字段 | 类型 | 必填 | 说明 |", "|---|---|---|---|"]
    for name, type_, required, desc in rows:
        lines.append(f"| `{name}` | {type_} | {'是' if required else '否'} | {desc} |")
    return lines


def _auth_line(path: str) -> str:
    """按路径前缀给鉴权说明。"""
    if path in _PUBLIC:
        return "公开（免鉴权）"
    for prefix, auth in _AUTH_MAP:
        if path.startswith(prefix):
            return auth
    return "HTTPBearer（API Key）"


def generate() -> str:
    """生成 docs/api.md 的完整 Markdown 文本。"""
    spec = app.openapi()
    lines = [
        "# Fast-llm-Gateway 接口文档",
        "",
        "> 本文件由 `scripts/generate_api_doc.py` 从 openapi.json 自动生成，请勿手改；",
        "> 再生成命令：`.venv\\Scripts\\python.exe scripts\\generate_api_doc.py`",
        "",
    ]
    for path, ops in sorted(spec["paths"].items()):
        for method, op in ops.items():
            lines.append(f"### {method.upper()} {path} — {op.get('summary', '')}")
            lines.append("")
            lines.append(f"鉴权：{_auth_line(path)}")
            lines.append("")
            # 路径参数
            for param in op.get("parameters", []):
                if param.get("in") == "path":
                    p_schema = param.get("schema", {})
                    lines.append(
                        f"路径参数：`{param['name']}`（{_type_name(spec, p_schema)}，必填）"
                    )
                    lines.append("")
            # 请求体
            body = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            if body:
                lines.append("**请求参数**（application/json）：")
                lines.append("")
                lines.extend(_table(_rows(spec, body)))
                lines.append("")
            # 响应体（200/201）
            for status in ("200", "201"):
                content = op.get("responses", {}).get(status, {}).get("content", {})
                if not content:
                    continue
                lines.append(f"**返回参数**（{status}）：")
                lines.append("")
                notes = _RESPONSE_NOTES.get((method, path))
                if notes is not None:
                    lines.extend(_table(notes))  # 运行时 dict 响应：取脚本登记的补充说明行
                    lines.append("")
                    continue
                resp_schema = content.get("application/json", {}).get("schema")
                rows = _rows(spec, resp_schema) if resp_schema else []
                if rows:
                    lines.extend(_table(rows))
                elif "text/plain" in content:
                    lines.append("（text/plain 文本响应，无 JSON 结构）")
                else:
                    lines.append("（响应为运行时 dict，无固定 Schema）")
                lines.append("")
    lines += [
        "## 通用错误响应",
        "",
        "所有 4xx/5xx 错误返回 OpenAI 兼容错误体：",
        "",
        "```",
        '{"error": {"message": "...", "type": "...", "param": null, "code": "..."}}',
        "```",
        "",
        "401（鉴权失败）/ 422（业务规则或参数校验失败）等均按此形状返回；流式中途失败经 error 事件传递同形结构。",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    text = generate()
    OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"generated {OUTPUT} ({len(text.splitlines())} lines)")
