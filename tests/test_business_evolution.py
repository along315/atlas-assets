"""从空库验证人工基线、真实识别、生产防护、时间轴、重建、并发和升级。"""

import io
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import create_engine, event, func, select, update
from sqlalchemy.orm import Session

from app import asset_ai, domain
from app.asset_config import endpoint
from app.asset_models import Asset, AssetSource
from app.asset_search import retrieve
from app.asset_timeline import Cue, read_captions, suggestions, timed_cues
from app.core import Actor

FIELDS = {"source": "manual", "product_id": "SOUND-72B", "title": "便携音箱配对卡",
          "owner": "合成编辑甲", "maintainer": "合成复核乙", "category": "初次使用",
          "description": "按住蓝牙键，等指示灯闪烁后选择设备连接。", "tags": "蓝牙,无线",
          "retrieval_text": "无线音箱如何配对"}
CAPTIONS = """WEBVTT

00:02.250 --> 00:04.500
按住配对按键

00:04.500 --> 00:06.000
等待指示灯

00:13.500 --> 00:16.000
检查充电线
"""
SAMPLES = Path(__file__).resolve().parents[1] / "docs" / "samples"


def illustration() -> bytes:
    """生成独立的合成英文铭牌图。无参数，返回 PNG bytes，绘制或编码失败抛 OSError。"""
    canvas = Image.new("RGB", (320, 128), "white")
    drawing = ImageDraw.Draw(canvas)
    drawing.rectangle((6, 6, 313, 121), outline="#2b448a", width=5)
    drawing.text((30, 38), "BLUE SOUND", font=ImageFont.load_default(size=36), fill="#12286d")
    output = io.BytesIO()
    canvas.save(output, "PNG")
    return output.getvalue()


def create(client: TestClient, key: str, kind: str = "text", **kwargs: str) -> dict:
    """通过 client（TestClient）、key（str 来源编号）、kind（str 模态）和 kwargs（str 字段）导入合成素材，返回 dict，失败抛 HTTPStatusError。"""
    files = None
    if kind == "image":
        files = {"file": ("panel.png", illustration(), "image/png")}
    elif kind == "video":
        files = {"file": ("speech.mp4", (SAMPLES / "guide.mp4").read_bytes(), "video/mp4")}
    return client.post("/api/assets/import", data=FIELDS | {"external_id": key} | kwargs, files=files).raise_for_status().json()


def review(client: TestClient, item: dict, action: str = "approve") -> dict:
    """用 client（TestClient）对 item（dict）执行 action（str 审核动作），返回新 dict，失败抛 HTTPStatusError。"""
    return client.post("/api/assets/" + item["id"] + "/review",
                       json={"version": item["version"], "action": action}).raise_for_status().json()


def setup_local_speech(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 monkeypatch（pytest.MonkeyPatch）指定独立 Vosk 解释器和模型，无返回，缺少显式测试参数抛 KeyError。"""
    monkeypatch.setenv("ASSET_ASR_BACKEND", "vosk")
    monkeypatch.setenv("ASSET_VOSK_PYTHON", os.environ["P08_TEST_RECOGNITION_PYTHON"])
    monkeypatch.setenv("ASSET_VOSK_MODEL", os.environ["P08_TEST_VOSK_MODEL"])


def setup_real_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    """以 monkeypatch（pytest.MonkeyPatch）锁定回环 BGE 推理端口与生产保护，返回 None，无预期异常。"""
    monkeypatch.setenv("ATLAS_ENV", "production")
    monkeypatch.setenv("ASSET_EMBEDDING_BASE_URL", "http://127.0.0.1:11544/v1")
    monkeypatch.setenv("ASSET_EMBEDDING_MODEL", "bge-m3:latest")
    monkeypatch.setenv("ASSET_EMBEDDING_REVISION", "integration-r1")


def test_empty_library_manual_and_rebuild(client: TestClient, visitor_client: TestClient, session: Session) -> None:
    """从空库用两个 TestClient 和 Session 验证真实人工字段、即时召回及索引分离，无返回，失败抛 AssertionError。"""
    query = {"q": FIELDS["retrieval_text"], "product_id": FIELDS["product_id"]}
    assert visitor_client.get("/api/delivery", params=query).json()["items"] == []
    draft = create(client, "custom-01")
    assert draft["index_current"] and draft["index_stage"] == "manual"
    expected = "\n".join([FIELDS["retrieval_text"], FIELDS["title"], FIELDS["description"], FIELDS["category"], "蓝牙", "无线"])
    assert draft["index_text"] == expected == session.scalar(select(Asset.retrieval_text))
    assert draft["retrieval_text"] == session.scalar(select(Asset.manual_question))
    assert visitor_client.get("/api/search", params=query).json()["items"] == []
    item = review(client, draft)
    path = "/api/assets/" + item["id"]
    assert visitor_client.get("/api/delivery", params=query).json()["items"][0]["id"] == item["id"]
    enriched = client.post(path + "/enhance", json={"version": item["version"]}).raise_for_status().json()
    assert enriched["index_stage"] == "enriched" and enriched["index_text"] == expected + "\n" + enriched["enhanced_text"]
    rebuilt = client.post(path + "/reindex", json={"version": enriched["version"]}).raise_for_status().json()
    assert rebuilt["index_text"] == enriched["index_text"] and rebuilt["retrieval_text"] == FIELDS["retrieval_text"]
    assert rebuilt["status"] == "approved" and rebuilt["version"] == enriched["version"] + 1
    assert client.post(path + "/reindex", json={"version": item["version"]}).status_code == 409
    changed = client.patch(path, json={"version": rebuilt["version"], "product_id": "SOUND-NEW"}).json()
    assert changed["status"] == "pending" and changed["index_text"] == expected and not changed["enhanced_text"]
    review(client, changed)
    assert not visitor_client.get("/api/search", params=query).json()["items"]
    assert visitor_client.get("/api/search", params=query | {"product_id": "SOUND-NEW"}).json()["items"][0]["id"] == item["id"]
    assert session.scalar(select(func.count()).select_from(Asset)) == 1


def test_production_fail_closed_and_emergency_withdraw(client: TestClient, visitor_client: TestClient,
                                                        monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    """以两个 TestClient、pytest.MonkeyPatch 和 Session 核实缺配置时禁止离线向量且可撤回，无返回，失败抛 AssertionError。"""
    item = review(client, create(client, "existing", "image"))
    draft = create(client, "draft")
    legacy = review(client, create(client, "legacy", "image", source="Synthetic"))
    monkeypatch.setenv("ATLAS_ENV", "production")
    assert visitor_client.get("/api/assets-capabilities").status_code == 403
    caps = client.get("/api/assets-capabilities").raise_for_status().json()
    assert caps["production"] and not caps["embedding"]["configured"] and caps["issues"]
    assert not client.get("/api/assets").raise_for_status().json()["model"]
    assert not client.get("/api/assets/" + item["id"]).json()["index_current"]
    assert client.post("/api/assets/import", data=FIELDS | {"external_id": "new"}).status_code == 503
    assert client.post("/api/assets/import", data=FIELDS | {"source": "synthetic", "external_id": "demo"}).status_code == 403
    assert client.post("/api/assets/" + draft["id"] + "/review", json={"version": 1, "action": "approve"}).status_code == 503
    assert client.post("/api/assets/" + item["id"] + "/enhance", json={"version": 2}).status_code == 503
    assert visitor_client.get("/api/media/" + legacy["id"]).status_code == 404
    with pytest.raises(HTTPException) as denied:
        domain.seed(session, "shop-a")
    assert denied.value.status_code == 403
    for path in ("/api/search", "/api/delivery", "/api/search/compare"):
        assert client.get(path, params={"q": "音箱"}).status_code == 422
        assert client.get(path, params={"q": "音箱", "product_id": "SOUND-72B"}).status_code == 503
    assert review(client, item, "withdraw")["status"] == "withdrawn"
    assert visitor_client.get("/api/media/" + item["id"]).status_code == 404


def test_batch_roles_and_lease(client: TestClient, other_client: TestClient, reviewer_client: TestClient,
                               visitor_client: TestClient, session: Session) -> None:
    """使用四个 TestClient 和 Session 验证整批授权、重复、混合故障与租约重试，无返回，失败抛 AssertionError。"""
    left = create(client, "left")
    right = create(client, "right")
    foreign = create(other_client, "foreign")
    path = "/api/assets/rescan"
    body = {"ids": [left["id"], right["id"]], "force": True}
    assert reviewer_client.post(path, json=body).status_code == visitor_client.post(path, json=body).status_code == 403
    assert client.post(path, json={"ids": [left["id"]] * 2}).status_code == 422
    assert client.post(path, json={"ids": [str(i) for i in range(17)]}).status_code == 422
    assert client.post(path, json={"ids": [left["id"], foreign["id"]], "force": True}).status_code == 404
    assert client.get("/api/assets/" + left["id"]).json()["version"] == 1
    session.execute(update(Asset).where(Asset.id == right["id"]).values(
        lease_until=int(time.time()) + 100, lease_token="test-running", enhancement_status="running"))
    session.commit()
    results = client.post(path, json=body).raise_for_status().json()["items"]
    assert results[0]["ok"] and results[0]["version"] == 2
    assert not results[1]["ok"] and "正在处理" in results[1]["error"]
    session.execute(update(Asset).where(Asset.id == right["id"]).values(lease_until=1))
    session.commit()
    assert all(row["ok"] for row in client.post(path, json=body).json()["items"])
    assert client.get("/api/assets/" + right["id"]).json()["enhancement_status"] == "failed"
    assert all(not row["ok"] for row in client.post(path, json=body | {"method": "ocr"}).json()["items"])


def test_auto_dry_apply_and_revoke(client: TestClient, other_client: TestClient, visitor_client: TestClient,
                                   reviewer_client: TestClient, session: Session) -> None:
    """以四个 TestClient 和 Session 检查字幕预演、分段授权、精确锚点和旧地址失效，无返回，失败抛 AssertionError。"""
    original = review(client, create(client, "timeline", "video"))
    path = "/api/assets/" + original["id"] + "/segments/auto"
    body = {"version": original["version"], "captions": CAPTIONS, "target_sec": 7}
    assert other_client.post(path, json=body).status_code == 404
    assert reviewer_client.post(path, json=body).status_code == visitor_client.post(path, json=body).status_code == 403
    assert client.post(path, json={"version": original["version"]}).status_code == 503
    preview = client.post(path, json=body).raise_for_status().json()
    assert preview["source"] == "captions" and not preview["items"] and len(preview["segments"]) == 2
    assert preview["segments"][0]["start_sec"] == 2.25 and preview["segments"][0]["end_sec"] == 6
    assert session.scalar(select(func.count()).select_from(Asset)) == 1
    prior = "/api/media/" + original["id"]
    assert visitor_client.head(prior).status_code == 200
    items = client.post(path, json=body | {"apply": True}).raise_for_status().json()["items"]
    assert len(items) == 2 and all(row["status"] == "pending" for row in items)
    assert visitor_client.get(prior).status_code == 404
    assert client.post(path, json=body | {"apply": True}).status_code == 409
    assert len({row["id"] for row in items}) == 2
    for row in items:
        assert visitor_client.head("/api/media/" + row["id"]).status_code == 404
        review(client, row)
    query = {"product_id": FIELDS["product_id"], "q": "检查充电线"}
    hit = visitor_client.get("/api/search", params=query).json()["items"][0]
    assert hit["id"] == items[1]["id"] and hit["url"].endswith("#t=13.5,16")
    assert visitor_client.get(hit["url"], headers={"Range": "bytes=0-15"}).status_code == 206
    assert session.scalar(select(func.count()).select_from(AssetSource)) == 1


@pytest.mark.parametrize("captions", ["WEBVTT", "00:00.000 --> 00:01.000\n联系 13800000000",
                                      "00:01.000 --> 00:02.000\n甲\n\n00:01.500 --> 00:04.000\n乙",
                                      "00:02.000 --> 00:01.000\n逆序", "00:01.000 --> 00:20.001\n片外",
                                      "00:01.000 --> 00:02.000\n<script>", "正文没有时间"])
def test_invalid_captions(captions: str) -> None:
    """用 captions（str 非法时间轴）验证拒绝整份输入，返回 None，缺失异常时由 pytest 判失败。"""
    with pytest.raises(HTTPException) as rejected:
        read_captions(captions, 20000)
    assert rejected.value.status_code == 422


def test_precise_timing_and_limits() -> None:
    """验证跨小时字幕、多行文本、静默与窗口平移，参数无，返回 None，失败抛 AssertionError。"""
    cues = read_captions("\ufeff1\r\n01:02:03,456 --> 01:02:05,678\r\n蓝牙\r\n无线连接", 4000000)
    assert cues == [Cue(3723456, 3725678, "蓝牙 无线连接")]
    assert timed_cues([{"start": 0.1, "end": 2.02, "text": "蓝牙"}], 600000, 2000) == [Cue(600100, 602000, "蓝牙")]
    for seconds in (float("nan"), float("inf"), -1, 3.1, True, "2"):
        with pytest.raises(HTTPException):
            timed_cues([{"start": 0, "end": seconds, "text": "越界"}], 0, 3000)
    with pytest.raises(HTTPException):
        suggestions([Cue(i * 7000, i * 7000 + 1000, "间隔") for i in range(33)], 300)


@pytest.mark.skipif(not os.getenv("P08_TEST_RECOGNITION_PYTHON"), reason="未指定本地 RapidOCR 隔离环境")
def test_local_rapidocr_no_mock(client: TestClient, monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    """以 TestClient、pytest.MonkeyPatch 和 Session 对独立合成铭牌运行实际 OCR，返回 None，缺失识别结果抛 AssertionError。"""
    monkeypatch.setenv("ASSET_RAPIDOCR_PYTHON", os.environ["P08_TEST_RECOGNITION_PYTHON"])
    monkeypatch.setenv("ASSET_RAPIDOCR_ENGINE", "bundled")
    assert client.get("/api/assets-capabilities").json()["ocr"]
    item = review(client, create(client, "recognition", "image"))
    url = "/api/assets/" + item["id"] + "/enhance"
    enhanced = client.post(url, json={"version": item["version"], "method": "ocr"}).raise_for_status().json()
    assert enhanced["enhancement_status"] == "done", enhanced["enhancement_error"]
    assert "BLUESOUND" in enhanced["enhanced_text"].upper().replace(" ", "")
    assert enhanced["retrieval_text"] == FIELDS["retrieval_text"]
    assert enhanced["enhanced_text"] in session.scalar(select(Asset.retrieval_text))
    assert enhanced["enhancement_mode"] == "ocr" and enhanced["status"] == "approved"
    assert client.post(url, json={"version": enhanced["version"], "method": "ocr"}).json() == enhanced
    result = client.get("/api/search/compare", params={"q": "BLUE SOUND", "product_id": FIELDS["product_id"]}).json()
    assert result["after"]["items"][0]["id"] == item["id"] and not result["before"]["items"]
    print("本机 RapidOCR", enhanced["enhanced_text"], "增强后首位得分", result["after"]["items"][0]["score"])


@pytest.mark.skipif(not os.getenv("P08_TEST_VOSK_MODEL"), reason="未指定本地 Vosk 权重")
def test_local_speech_real_timestamps(client: TestClient, monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    """以 TestClient、pytest.MonkeyPatch 和 Session 检查真实合成语音分段，无返回，时间不连续或无识别时抛 AssertionError。"""
    setup_local_speech(monkeypatch)
    video = create(client, "speech", "video")
    assert client.get("/api/assets-capabilities").json()["asr"] == "vosk"
    answer = client.post("/api/assets/" + video["id"] + "/segments/auto",
                         json={"version": video["version"], "target_sec": 30}).raise_for_status().json()
    assert answer["source"] == "vosk" and not answer["items"]
    segments = answer["segments"]
    assert 2 <= len(segments) <= 32
    last = 0
    for row in segments:
        assert last <= row["start_sec"] < row["end_sec"] <= video["duration_sec"]
        assert row["retrieval_text"] and row["title"]
        last = row["end_sec"]
    assert session.scalar(select(func.count()).select_from(Asset)) == 1
    print("本地 Vosk 建议时间轴", [(row["start_sec"], row["end_sec"]) for row in segments])


@pytest.mark.skipif(os.getenv("P08_TEST_EMBEDDING") != "1", reason="未授权本地 BGE 模型")
def test_real_embedding_retrieval_and_revision(client: TestClient, monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    """以 TestClient、pytest.MonkeyPatch 和 Session 真实运行回环 BGE，验证语义排序和切换模型版本，无返回，失败抛 AssertionError。"""
    setup_real_embedding(monkeypatch)
    item = review(client, create(client, "sound"))
    review(client, create(client, "storage", title="布袋清洗", description="收纳布袋应手洗晾干",
                          retrieval_text="出门携带的布袋怎样清洗", category="清洗", tags="布袋,保养"))
    query = {"q": "手机怎样与扬声器建立无线连接", "product_id": FIELDS["product_id"]}
    result = client.get("/api/delivery", params=query).raise_for_status().json()
    assert result["mode"] == "connected" and result["dimensions"] == 1024
    assert result["items"][0]["id"] == item["id"] and not result["fallback"]
    left, right = session.scalars(select(Asset.embedding)).all()
    assert len(left) == len(right) == 1024 and left != right
    print("本机 BGE 语义查询", result["model"], [(r["title"], round(r["score"], 5)) for r in result["items"]])
    monkeypatch.setenv("ASSET_EMBEDDING_REVISION", "integration-r2")
    assert client.get("/api/search", params=query).json()["items"] == []
    response = client.post("/api/assets/rescan", json={"ids": [item["id"]]}).json()["items"][0]
    assert response["ok"] and response["version"] == item["version"] + 1
    hit, = client.get("/api/search", params=query).json()["items"]
    assert hit["id"] == item["id"] and "index_text" not in hit


@pytest.mark.skipif(os.getenv("P08_TEST_VISION") != "1", reason="未授权项目隔离的本机 Qwen3-VL")
def test_live_vision_and_ocr(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """通过 TestClient 和 pytest.MonkeyPatch 对自建合成图实际运行 RapidOCR 与 Qwen3-VL，返回 None，失败抛 AssertionError。"""
    monkeypatch.setenv("ASSET_RAPIDOCR_PYTHON", os.environ["P08_TEST_RECOGNITION_PYTHON"])
    monkeypatch.setenv("ASSET_RAPIDOCR_ENGINE", "bundled")
    monkeypatch.setenv("ASSET_VL_BASE_URL", "http://127.0.0.1:11888/v1")
    monkeypatch.setenv("ASSET_VL_MODEL", "qwen3-vl:2b")
    monkeypatch.setenv("ASSET_VL_TIMEOUT_SECONDS", os.getenv("P08_TEST_VL_TIMEOUT_SECONDS", "90"))
    item = create(client, "visual", "image")
    assert client.get("/api/assets-capabilities").json()["vision"]
    row = client.post("/api/assets/" + item["id"] + "/enhance",
                      json={"version": 1, "method": "vision"}).raise_for_status().json()
    assert row["enhancement_status"] == "done", row["enhancement_error"]
    caption, recognized = row["enhanced_text"].split("。识别文字 ")
    assert "BLUESOUND" in recognized.upper().replace(" ", "") and len(caption) > 6
    assert "蓝" in caption or "BLUE" in caption.upper()
    print("本机视觉描述与 OCR", row["enhanced_text"][:160])


def test_reindex_late_writer_never_republishes(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """以 TestClient 和 pytest.MonkeyPatch 在重建调用期间撤回素材，返回 None，晚到写回未拒绝时抛 AssertionError。"""
    item = review(client, create(client, "race"))
    entered, release = threading.Event(), threading.Event()
    original = domain.index_values

    def delayed(fields: dict, enhancement: str) -> dict:
        """让 fields（dict 人工内容）和 enhancement（str 补充）等待并发撤回，返回向量 dict，超时抛 AssertionError。"""
        entered.set()
        assert release.wait(15)
        return original(fields, enhancement)

    monkeypatch.setattr(domain, "index_values", delayed)
    path = "/api/assets/" + item["id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, path + "/reindex", json={"version": item["version"]})
        try:
            assert entered.wait(15)
            withdrawn = review(client, item, "withdraw")
        finally:
            release.set()
        assert pending.result().status_code == 409
    assert client.get(path).json() == withdrawn


def test_provider_timeline_payload_and_private_replies(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 TestClient 和 pytest.MonkeyPatch 检查脱敏音频请求和非法时间戳失败，返回 None，不联网，断言不符抛 AssertionError。"""
    imported = create(client, "provider-timeline", "video")
    assert imported["duplicate"] is False
    # 导入回执额外包含重放标记。前后均用完整详情快照验证失败不会改变任何持久化字段。
    item = client.get("/api/assets/" + imported["id"]).raise_for_status().json()
    monkeypatch.setenv("ASSET_ASR_BASE_URL", "https://speech.example.invalid/v1")
    monkeypatch.setenv("ASSET_ASR_API_KEY", "test-speech")
    requests = []
    original = httpx.Client

    def respond(request: httpx.Request) -> httpx.Response:
        """检查 request（httpx.Request）的音频边界，返回合成 httpx.Response，意外原片或元数据抛 AssertionError。"""
        requests.append(request)
        assert request.url.path == "/v1/audio/transcriptions" and b"audio/mpeg" in request.content
        assert b"verbose_json" in request.content and b"timestamp_granularities[]" in request.content
        assert b"provider-timeline" not in request.content and FIELDS["owner"].encode() not in request.content
        rows = [{"start": 2.5, "end": 3.2, "text": "音箱配对。联系 test@example.invalid"},
                {"start": 17.5, "end": 19.3, "text": "电量指示灯"}]
        if len(requests) > 1:
            rows[-1]["end"] = 600
        return httpx.Response(200, json={"segments": rows})

    def transport(**kwargs: object) -> httpx.Client:
        """用 kwargs（客户端参数）装配无网络 httpx.Client，返回客户端，参数错误抛 TypeError。"""
        return original(**kwargs, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "Client", transport)
    url = "/api/assets/" + item["id"] + "/segments/auto"
    result = client.post(url, json={"version": 1}).raise_for_status()
    assert len(result.json()["segments"]) == 2 and "test@example" not in result.text
    assert client.post(url, json={"version": 1, "apply": True}).status_code == 502
    assert client.get("/api/assets/" + item["id"]).json() == item


@pytest.mark.parametrize("bad_url", ["http://speech.example.invalid", "http://localhost:8080", "http://127.0.0.1",
                                     "https://user:pass@host.invalid", "https://host.invalid?key=bad"])
def test_endpoint_rejects_bad_configs(monkeypatch: pytest.MonkeyPatch, bad_url: str) -> None:
    """用 pytest.MonkeyPatch 注入 bad_url（str 非法配置），返回 None，接受明文外发或泄密时抛 AssertionError。"""
    monkeypatch.setenv("ASSET_AI_BASE_URL", bad_url)
    monkeypatch.setenv("ASSET_AI_API_KEY", "secret-fixture")
    with pytest.raises(HTTPException) as rejected:
        endpoint("ASSET_EMBEDDING")
    assert "secret-fixture" not in str(rejected.value.detail) and bad_url not in str(rejected.value.detail)


def test_wrong_or_constant_vectors_do_not_reindex(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """以 TestClient 和 pytest.MonkeyPatch 验证常量、伪装模型及错误维度不能换掉旧索引，无返回，失败抛 AssertionError。"""
    row = review(client, create(client, "original"))
    setup_real_embedding(monkeypatch)
    replies = iter([{"model": "different", "data": [{"embedding": [1, 0] * 512}]},
                    {"model": "bge-m3:latest", "data": [{"embedding": [1] * 1024}]},
                    {"model": "bge-m3:latest", "data": [{"embedding": [1, 2]}]}])

    def broken(path: str, **kwargs: object) -> dict:
        """校验 path（str 路径）与 kwargs（请求选项），返回异常 dict 夹具，调用过多抛 StopIteration。"""
        assert path == "/embeddings" and kwargs["json"]["dimensions"] == 1024
        return next(replies)

    monkeypatch.setattr(asset_ai, "provider", broken)
    url = "/api/assets/" + row["id"]
    for _ in range(3):
        assert client.post(url + "/reindex", json={"version": row["version"]}).status_code == 502
        current = client.get(url).json()
        assert current["index_model"] == row["index_model"] and current["version"] == row["version"]
        assert current["status"] == "approved" and not current["index_current"]


@pytest.mark.skipif(not os.getenv("P08_TEST_POSTGRES_URL"), reason="未指定独立 PostgreSQL 测试库")
def test_incremental_upgrade_and_rollback() -> None:
    """在连接私有的旧版临时表执行两次实际升级及一次回退。无参数或返回，失败抛数据库异常或 AssertionError。"""
    engine = create_engine(os.environ["P08_TEST_POSTGRES_URL"])
    migration = next((SAMPLES.parents[1] / "versions").glob("f-*/upgrade-business.sql")).read_text()
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
            assert db.dialect.name == "postgresql"
            # 只有临时表可见，脚本内 COMMIT 不能影响任何真实业务表。
            db.exec_driver_sql("SET search_path TO pg_temp")
            db.exec_driver_sql("""CREATE TEMP TABLE rag_assets (
                id text PRIMARY KEY, shop_id text, title text, description text, category text, tags json,
                retrieval_text text, enhanced_text text, version int, status text, content bytea)""")
            db.exec_driver_sql("""INSERT INTO rag_assets VALUES
                ('first','a','说明','连接','手册','["无线","机械"]','如何配对','识别补充',4,'approved','abc'),
                ('second','b','卡片','排查','故障','[]','如何复位','',7,'withdrawn','xyz')""")
            saved = db.exec_driver_sql("SELECT * FROM rag_assets ORDER BY id").all()
            for _ in range(2):
                db.exec_driver_sql(migration)
                rows = db.exec_driver_sql("SELECT manual_question,retrieval_text FROM rag_assets ORDER BY id").all()
                assert rows == [("如何配对", "如何配对\n说明\n连接\n手册\n无线\n机械\n识别补充"),
                                ("如何复位", "如何复位\n卡片\n排查\n故障")]
            rollback = "\n".join(line[3:] for line in migration.splitlines()[-4:])
            db.exec_driver_sql(rollback)
            assert db.exec_driver_sql("SELECT * FROM rag_assets ORDER BY id").all() == saved
    finally:
        engine.dispose()


@pytest.mark.skipif(not os.getenv("P08_TEST_POSTGRES_URL"), reason="未指定独立 pgvector 测试库")
def test_pg_three_modalities_share_one_snapshot() -> None:
    """在 PostgreSQL 临时表统计检索 SQL 并核对三模态同一快照、撤回及过滤。无参数或返回，失败抛数据库异常或 AssertionError。"""
    from sqlalchemy.schema import CreateTable

    engine = create_engine(os.environ["P08_TEST_POSTGRES_URL"])
    actor = Actor("s-test", "admin", "lab", "合成验证")
    vector = asset_ai.local_vector("蓝牙配对")
    reads = []

    @event.listens_for(engine, "before_cursor_execute")
    def count_reads(connection: object, cursor: object, sql: str, parameters: object, context: object, many: bool) -> None:
        """检查连接、游标、SQL 字符串、绑定参数、执行上下文及批量布尔标识，返回 None，只计检索语句，无预期异常。"""
        if " <=> " in sql and "rag_assets" in sql:
            reads.append(sql)

    try:
        with engine.connect() as db:
            db.exec_driver_sql("SET LOCAL search_path TO pg_temp, public")
            for table in (AssetSource.__table__, Asset.__table__):
                ddl = str(CreateTable(table).compile(dialect=engine.dialect))
                db.exec_driver_sql(ddl.replace("CREATE TABLE ", "CREATE TEMP TABLE ", 1))
            with Session(bind=db) as session:
                for kind in ("image", "text", "video"):
                    source = AssetSource(id=kind, shop_id="lab", source="manual", external_id=kind,
                                         fingerprint="a" * 64, kind=kind, mime="", media=b"", size=0)
                    session.add(source)
                    session.flush()
                    session.add(Asset(id=kind, shop_id="lab", source_id=kind, source="manual", external_id=kind,
                                      product_id="SOUND", kind=kind, status="approved", title="测试", description="配对",
                                      owner="甲", maintainer="乙", category="说明", tags=[], retrieval_text="蓝牙配对",
                                      manual_question="蓝牙配对", model=asset_ai.LOCAL_MODEL,
                                      manual_embedding=vector, embedding=vector))
                session.flush()
                result = retrieve(session, actor, "SOUND", vector, 10, True)
                assert len(reads) == 1 and reads[0].count("UNION ALL") == 2
                assert {row["kind"] for row in result["items"]} == {"image", "text", "video"}
                assert not retrieve(session, actor, "UNKNOWN", vector, 10, True)["items"]
                session.execute(update(Asset).where(Asset.id == "text").values(status="withdrawn"))
                after = retrieve(session, actor, "SOUND", vector, 10, True)
                assert after["fallback"] and {row["kind"] for row in after["items"]} == {"image", "video"}
            db.rollback()
    finally:
        engine.dispose()


def test_product_selection_never_guesses_across_products(client: TestClient) -> None:
    """用 client（TestClient）核对多商品、重复参数、空命中和强制重扫行为，返回 None，断言失败抛 AssertionError。"""
    item = review(client, create(client, "sound-first"))
    query = {"q": FIELDS["retrieval_text"]}
    only, = client.get("/api/search", params=query).raise_for_status().json()["items"]
    assert only["id"] == item["id"]
    other = review(client, create(client, "sound-second", product_id="SOUND-NEW"))
    assert client.get("/api/search", params=query).status_code == 422
    assert client.get("/api/search", params=query | {"product_id": ["SOUND-NEW", "SOUND-72B"]}).status_code == 422
    assert client.get("/api/search", params=query | {"product_id": "UNRELATED"}).json()["items"] == []
    selected, = client.get("/api/search", params=query | {"product_id": "SOUND-NEW"}).json()["items"]
    assert selected["id"] == other["id"]
    body = {"method": "default", "ids": [item["id"]]}
    first = client.post("/api/assets/rescan", json=body).raise_for_status().json()
    assert first["items"][0]["ok"] and first["items"][0]["version"] == item["version"] + 1
    assert client.post("/api/assets/rescan", json=body).json() == first
    repeated = client.post("/api/assets/rescan", json=body | {"force": True}).json()["items"][0]
    assert repeated["ok"] and repeated["version"] == item["version"] + 2
    assert client.get("/api/assets").json()["total"] == 2
