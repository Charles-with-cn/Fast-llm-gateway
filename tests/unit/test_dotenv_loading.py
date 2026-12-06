""".env 自动加载测试：文件生效、真实环境变量优先、缺文件静默（全程隔离不污染其他测试）。"""
from __future__ import annotations

import os

import pytest
from dotenv import load_dotenv

_TEST_VARS = ("GW_DOTENV_TEST_VAR", "GW_DOTENV_PRIORITY_VAR")  # 测试专用变量名，避免撞真实配置


@pytest.fixture(autouse=True)
def _env_isolated(monkeypatch):
    """环境隔离：测试结束后移除 dotenv 注入的测试变量，不污染其他用例。"""
    yield monkeypatch
    for name in _TEST_VARS:
        monkeypatch.delenv(name, raising=False)


def test_env_file_loaded(tmp_path, _env_isolated):
    """验证 .env 文件存在时 load_dotenv 注入变量到 os.environ。"""
    _env_isolated.delenv("GW_DOTENV_TEST_VAR", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("GW_DOTENV_TEST_VAR=from_file\n", encoding="utf-8")
    assert load_dotenv(env_file) is True
    assert os.environ["GW_DOTENV_TEST_VAR"] == "from_file"


def test_real_env_takes_precedence(tmp_path, _env_isolated):
    """验证 override=False 语义：同名真实环境变量已存在时 .env 值不覆盖。"""
    _env_isolated.setenv("GW_DOTENV_PRIORITY_VAR", "from_real_env")
    env_file = tmp_path / ".env"
    env_file.write_text("GW_DOTENV_PRIORITY_VAR=from_file\n", encoding="utf-8")
    load_dotenv(env_file)
    assert os.environ["GW_DOTENV_PRIORITY_VAR"] == "from_real_env"


def test_missing_env_file_silent(tmp_path, _env_isolated):
    """验证 .env 不存在时静默跳过：返回 False 且不报错。"""
    _env_isolated.delenv("GW_DOTENV_TEST_VAR", raising=False)
    assert load_dotenv(tmp_path / "nonexistent.env") is False
    assert "GW_DOTENV_TEST_VAR" not in os.environ
