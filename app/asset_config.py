"""素材检索与多模态识别的独立配置边界，不在管理接口中披露端点或凭据。"""

import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException

from .asset_models import DIMENSIONS

LOCAL_MODEL = "atlas-zh-features-v3"


def production() -> bool:
    """判断是否为生产部署。无参数，返回 bool，无预期异常。"""
    return os.getenv("ATLAS_ENV") == "production"


def endpoint(prefix: str) -> tuple[str, str]:
    """校验 prefix（str 服务配置前缀），返回端点和密钥组成的字符串对，非法部署抛 HTTPException。"""
    if prefix in {"ASSET_EMBEDDING", "ASSET_VL", "ASSET_SUMMARY"} and not os.getenv(prefix + "_BASE_URL"):
        prefix = "ASSET_AI"
    root = os.getenv(prefix + "_BASE_URL", "").strip().rstrip("/")
    key = os.getenv(prefix + "_API_KEY", "").strip()
    try:
        parts = urlsplit(root)
        port = parts.port
    except ValueError:
        raise HTTPException(503, f"{prefix} 的服务端点无效") from None
    # 本机推理仅接受明确的回环地址，禁止把明文凭据发送到局域网或解析结果不确定的主机名。
    local = parts.hostname in {"127.0.0.1", "::1"} and parts.scheme == "http" and port
    # Compose 的专用模型服务没有宿主端口。只允许明确配置的无凭据向量与视觉路径，
    # 防止把通用供应商的密钥、任意内网地址或共享摘要端点发到明文网络。
    managed = (prefix in {"ASSET_EMBEDDING", "ASSET_VL"} and not key
               and os.getenv("ATLAS_LLM_MODE", "cli") == "cli"
               and os.getenv("OLLAMA_HOST") == "http://ollama:11434"
               and root == "http://ollama:11434/v1")
    if (not parts.hostname or parts.username is not None or parts.password is not None or parts.query
            or parts.fragment or "\\" in root or any(ord(c) <= 32 for c in root + key)
            or not key.isascii() or not (local or managed or (key and parts.scheme == "https"))):
        raise HTTPException(503, f"请配置 {prefix} 的 HTTPS 端点及凭据，或指定本机推理端口")
    return root, key


def embedding_model() -> str:
    """取得向量空间标识。无参数，返回 str 模型与部署版本，缺失真实生产配置或格式非法时抛 HTTPException。"""
    model = os.getenv("ASSET_EMBEDDING_MODEL", "").strip()
    if not model and not production():
        return LOCAL_MODEL
    revision = os.getenv("ASSET_EMBEDDING_REVISION", "").strip()
    if (not re.fullmatch(r"[\w.:-]{1,90}", model) or not re.fullmatch(r"[\w.-]{1,48}", revision)
            or model.casefold().startswith("atlas-zh-features-")):
        raise HTTPException(503, "请配置真实向量模型名称及固定版本，生产环境禁止离线分桶")
    endpoint("ASSET_EMBEDDING")
    return f"{model}@{revision}"


def reported_model() -> str:
    """读取管理页模型。无参数，返回 str，未配置时为空，以免妨碍审核撤回，无预期异常。"""
    try:
        return embedding_model()
    except HTTPException:
        return ""


def ai_mode() -> str:
    """解析按需增强的实际来源。无参数，返回 str，模式配置非法时抛 HTTPException。"""
    value = os.getenv("ASSET_ENHANCE_MODE", "shared")
    if value == "shared":
        from .llm import ModelError, mode

        try:
            selected = mode()
        except ModelError:
            raise HTTPException(503, "请检查 ATLAS_LLM_MODE 配置") from None
        value = "local" if selected == "offline" else selected
    elif value not in {"local", "connected"}:
        raise HTTPException(503, "增强模式应设为 shared、local 或 connected")
    if production() and value == "local":
        raise HTTPException(503, "生产环境禁止使用离线元数据增强，请选择已配置的识别或摘要服务")
    return value


def asr_backend() -> str:
    """核验语音识别配置。无参数，返回 str 后端标识，缺少服务或权重时抛 HTTPException。"""
    backend = os.getenv("ASSET_ASR_BACKEND", "provider")
    if backend == "vosk":
        model = Path(os.getenv("ASSET_VOSK_MODEL", ""))
        if (not os.getenv("ASSET_VOSK_MODEL") or not (model / "am" / "final.mdl").is_file()
                or not shutil.which(os.getenv("ASSET_VOSK_PYTHON", ""))):
            raise HTTPException(503, "请检查 Vosk 的独立解释器和本地模型目录")
    elif backend == "provider":
        endpoint("ASSET_ASR")
    else:
        raise HTTPException(503, "语音识别后端应设为 vosk 或 provider")
    return backend


def capabilities() -> dict:
    """汇总服务端显式配置。无参数，返回 dict 可用性提示，不联网或读取模型内容，无预期异常。"""
    issues = []
    try:
        model = embedding_model()
    except HTTPException as error:
        model = ""
        issues.append(error.detail)
    try:
        enhancement = ai_mode()
    except HTTPException as error:
        enhancement = "unconfigured"
        issues.append(error.detail)
    try:
        speech = asr_backend()
    except HTTPException as error:
        speech = "unconfigured"
        issues.append(error.detail)
    try:
        endpoint("ASSET_VL")
        remote = True
    except HTTPException:
        remote = False
    engine = os.getenv("ASSET_RAPIDOCR_ENGINE", "custom")
    ocr = bool(shutil.which(os.getenv("ASSET_RAPIDOCR_PYTHON", "")) and (
        engine == "bundled" or (engine == "custom" and os.getenv("ASSET_RAPIDOCR_MODELS")
                                and os.getenv("ASSET_RAPIDOCR_SHA256"))))
    if not ocr:
        issues.append("未完整配置 RapidOCR 解释器、引擎或权重")
    if not remote:
        issues.append("未配置图像描述服务")
    try:
        endpoint("ASSET_SUMMARY")
        direct = True
    except HTTPException:
        direct = False
    target = os.getenv("ASSET_SUMMARY_PROVIDER", "direct")
    shared_mode = os.getenv("ATLAS_LLM_MODE", "cli")
    summary = (target == "direct" and direct) or (target == "atlas" and (
        (shared_mode == "cli" and bool(shutil.which("ollama"))) or
        (shared_mode == "appkey" and bool(os.getenv("ATLAS_LLM_BASE_URL") and os.getenv("ATLAS_LLM_APPKEY")))))
    if not summary:
        issues.append("未配置转写摘要服务")
    return {"production": production(), "embedding": {"model": model, "dimensions": DIMENSIONS,
            "configured": bool(model), "kind": "offline" if model == LOCAL_MODEL else "provider"},
            "enhancement": enhancement, "ocr": ocr, "vision": ocr and remote,
            "asr": speech, "summary": summary, "issues": issues}
