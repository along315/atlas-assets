"""限制 Compose 内置推理服务的访问范围，确保仅在预期通道使用无密钥连接。"""
import pytest
from fastapi import HTTPException

from app.asset_config import endpoint, embedding_model


@pytest.mark.parametrize("channel", ["ASSET_EMBEDDING", "ASSET_VL"])
def test_managed_ollama(channel: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """按 channel 字符串和 monkeypatch 环境补丁校验两个独立服务。无返回，边界偏差抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("OLLAMA_HOST", "http://ollama:11434")
    monkeypatch.setenv(channel + "_BASE_URL", "http://ollama:11434/v1")
    assert endpoint(channel) == ("http://ollama:11434/v1", "")
    if channel == "ASSET_EMBEDDING":
        monkeypatch.setenv("ASSET_EMBEDDING_MODEL", "bge-m3:latest")
        monkeypatch.setenv("ASSET_EMBEDDING_REVISION", "space-v1")
        assert embedding_model() == "bge-m3:latest@space-v1"
    monkeypatch.setenv(channel + "_API_KEY", "must-never-leave")
    with pytest.raises(HTTPException):
        endpoint(channel)
    monkeypatch.delenv(channel + "_API_KEY")
    monkeypatch.setenv("ATLAS_LLM_MODE", "appkey")
    with pytest.raises(HTTPException):
        endpoint(channel)


@pytest.mark.parametrize("host", ["http://127.0.0.1:11434", "http://ollama:11435", "http://ollama.example:11434"])
def test_reject_unpaired_service(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 host 地址字符串和 monkeypatch 环境补丁验证绑定不一致时拒绝。无返回，漏拦抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("OLLAMA_HOST", host)
    monkeypatch.setenv("ASSET_EMBEDDING_BASE_URL", "http://ollama:11434/v1")
    with pytest.raises(HTTPException):
        endpoint("ASSET_EMBEDDING")


@pytest.mark.parametrize("value", ["9", "-3", "90.5", "301", "99999", "NaN"])
def test_vision_read_timeout_bounds(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """以环境补丁 monkeypatch 和异常字符串 value 验证非法预算在发包前失败，无返回，误接受抛 AssertionError。"""
    from app.asset_ai import provider

    monkeypatch.setenv("ASSET_VL_BASE_URL", "http://127.0.0.1:11888/v1")
    monkeypatch.setenv("ASSET_VL_TIMEOUT_SECONDS", value)
    with pytest.raises(HTTPException) as result:
        provider("/chat/completions", json={"messages": [{"role": "user", "content": []}]})
    assert result.value.status_code == 503 and "读取超时" in result.value.detail
