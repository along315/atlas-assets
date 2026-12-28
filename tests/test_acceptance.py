"""独立验收 P08。检验真实媒体字节、审核可见性与分段生命周期。"""

from pathlib import Path

from fastapi.testclient import TestClient

SAMPLES = Path(__file__).resolve().parents[1] / "docs" / "samples"
DATA = {
    "source": "P07", "external_id": "qa-guide-asset", "product_id": "TRAVEL-01",
    "title": "远行折页指南", "description": "远行折页指南图文演示", "retrieval_text": "远行折页指南",
}


def test_image_replay_review_range_withdraw(
    operator_client: TestClient, reviewer_client: TestClient, visitor_client: TestClient, other_client: TestClient
) -> None:
    """验证同源导入、下载授权和撤回。参数为运营、审核、访客与乙店管理员客户端。无返回值，失败抛 AssertionError 或文件异常。"""
    media = (SAMPLES / "guide.png").read_bytes()
    files = {"file": ("guide.png", media, "image/png")}
    url = "/api/assets/import"
    asset = operator_client.post(url, data=DATA, files=files).raise_for_status().json()
    assert operator_client.post(url, data=DATA, files=files).json()["id"] == asset["id"]
    assert operator_client.post(url, data={**DATA, "title": "同号冲突"}, files=files).status_code == 409
    assert operator_client.get("/api/assets").json()["total"] == 1
    review = "/api/assets/" + asset["id"] + "/review"
    approve = {"version": asset["version"], "action": "approve"}
    query = "/api/search?q=远行折页指南&product_id=TRAVEL-01"
    assert visitor_client.get(query).json()["items"] == []
    assert visitor_client.get(asset["url"]).status_code in (403, 404)
    assert operator_client.post(review, json=approve).status_code == 403
    live = reviewer_client.post(review, json=approve).raise_for_status().json()
    assert reviewer_client.post(review, json=approve).status_code == 409
    hit, = visitor_client.get(query).json()["items"]
    assert hit["id"] == asset["id"] and hit["url"].startswith("/api/media/")
    assert other_client.get(hit["url"]).status_code == 404
    part = visitor_client.get(hit["url"], headers={"Range": "bytes=0-7"})
    assert part.status_code == 206 and part.content == media[:8]
    reviewer_client.post(review, json={"version": live["version"], "action": "withdraw"}).raise_for_status()
    # 撤回后直接重放已知地址，检索消失并不足以证明下载被撤销。
    assert visitor_client.get(hit["url"]).status_code in (403, 404)
    assert visitor_client.get(query).json()["items"] == []


def test_resegment_removes_old_public_fragment(client: TestClient, visitor_client: TestClient) -> None:
    """核对视频重新切段与重叠校验。参数为管理员及访客客户端。无返回值，失败抛 AssertionError 或文件异常。"""
    asset = client.post("/api/assets/import", data={**DATA, "source": "P09"}, files={
        "file": ("guide.mp4", (SAMPLES / "guide.mp4").read_bytes(), "video/mp4"),
    }).raise_for_status().json()
    first = {"title": "指南介绍", "retrieval_text": "指南示例", "start_sec": 10, "end_sec": 20}
    last = {**first, "title": "指南总结", "start_sec": 125, "end_sec": 129}
    path = "/api/assets/" + asset["id"] + "/segments"
    assert client.post(path, json={
        "version": asset["version"], "segments": [first, {**last, "start_sec": 19}],
    }).status_code == 422
    rows = client.post(path, json={"version": asset["version"], "segments": [first, last]}).raise_for_status().json()["items"]
    assert len(rows) == len({row["id"] for row in rows}) == 2
    published = []
    for row in rows:
        published.append(client.post("/api/assets/" + row["id"] + "/review", json={
            "version": row["version"], "action": "approve",
        }).raise_for_status().json())
    query = "/api/search?q=指南示例&product_id=TRAVEL-01"
    hits = visitor_client.get(query).json()["items"]
    assert {item["id"] for item in hits} == {row["id"] for row in rows}
    assert any("#t=125," in item["url"] for item in hits)
    current = published[0]
    client.post("/api/assets/" + current["id"] + "/segments", json={
        "version": current["version"], "segments": [{**first, "end_sec": 30}],
    }).raise_for_status()
    assert visitor_client.get(query).json()["items"] == []
    for hit in hits:
        assert visitor_client.get(hit["url"]).status_code in (403, 404)
