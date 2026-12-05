"""错误协议单元测试：映射完整性、信息分级与重试/fallback 集合语义。"""
from __future__ import annotations

from fast_llm_gateway.domain.errors import (
    ERROR_HTTP_MAP,
    FALLBACKABLE,
    RETRYABLE,
    DomainError,
    ErrorCode,
    Layer,
)


def test_http_map_complete():
    """验证所有 ErrorCode 成员都有 ERROR_HTTP_MAP 映射。"""
    for code in ErrorCode:
        assert code in ERROR_HTTP_MAP, f"{code} 缺少 HTTP 映射"
        status, oai_type = ERROR_HTTP_MAP[code]
        assert isinstance(status, int) and oai_type


def test_detail_not_in_client_body():
    """验证 to_openai_body 不含 detail 内容（信息分级：detail 永不外发）。"""
    err = DomainError(
        ErrorCode.PROVIDER_ERROR,
        "Provider returned an error.",
        layer=Layer.PROVIDER,
        detail={"body": "vendor secret internal trace"},
    )
    _status, body = err.to_openai_body("req_x")
    assert "vendor secret internal trace" not in str(body)
    assert "detail" not in body["error"]


def test_retryable_fallbackable_semantics():
    """验证 RETRYABLE/FALLBACKABLE 集合语义：L1/L2 临时故障可重试，L4 语义错误两者皆不可。"""
    assert ErrorCode.TIMEOUT in RETRYABLE
    assert ErrorCode.RATE_LIMITED in RETRYABLE
    assert ErrorCode.AUTH_FAILED not in RETRYABLE
    assert ErrorCode.AUTH_FAILED in FALLBACKABLE      # 换 Provider 即换凭证
    assert ErrorCode.MALFORMED_CHUNK in FALLBACKABLE  # L3 协议错误可 fallback
    assert ErrorCode.SCHEMA_VIOLATION not in RETRYABLE
    assert ErrorCode.SCHEMA_VIOLATION not in FALLBACKABLE
    assert ErrorCode.INVALID_REQUEST not in RETRYABLE
    assert ErrorCode.INVALID_REQUEST not in FALLBACKABLE
    assert RETRYABLE <= FALLBACKABLE  # 可重试必然可 fallback
