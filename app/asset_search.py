"""店铺及商品范围内的精确检索、向量索引查询和最终投放规则。"""

import heapq
import math
from collections import Counter
from typing import Iterator

from fastapi import HTTPException
from sqlalchemy import func, select, text, union_all
from sqlalchemy.orm import Session

from .asset_config import LOCAL_MODEL, embedding_model, production
from .asset_models import Asset, DIMENSIONS
from .core import Actor

THRESHOLDS = {"text": 0.35, "image": 0.40, "video": 0.42}
LIMITS = {"image": 3, "video": 1}
FALLBACK = "暂无足够的已审核文字资料，请联系人工顾问确认。"


def seconds(milliseconds: int) -> int | float:
    """把 milliseconds（int 毫秒）转为整数秒或精确到毫秒的 float，兼容只识别整数锚点的客户端，无预期异常。"""
    return milliseconds // 1000 if milliseconds % 1000 == 0 else milliseconds / 1000


def media_url(item: Asset, preview: bool = False) -> str:
    """生成 item（Asset）的受权地址，preview（bool）区分工作台预览，返回 str，文本为空，无预期异常。"""
    if item.kind == "text" or item.status == "retired":
        return ""
    url = f"/api/assets/{item.id}/preview" if preview else f"/api/media/{item.id}"
    if item.kind == "video":
        url += f"#t={seconds(item.start_ms)},{seconds(item.end_ms)}"
    return url


def ranked_sql(shop_id: str, product_id: str, model: str, kind: str, query: list[float], limit: int, manual: bool):
    """构造 PostgreSQL 查询。shop_id、product_id、model、kind 均为 str，query 为 float 向量，limit 为 int，manual 为 bool，返回 Select，无预期异常。"""
    column = Asset.manual_embedding if manual else Asset.embedding
    distance = column.cosine_distance(query)
    # PostgreSQL 需按原始距离升序加 LIMIT 才能使用余弦 HNSW，不能在排序表达式里改成 1-distance。
    return select(Asset, distance.label("distance")).where(
        Asset.shop_id == shop_id, Asset.product_id == product_id, Asset.model == model,
        Asset.status == "approved", Asset.kind == kind, func.lower(Asset.source) != "synthetic" if production() else True,
    ).order_by(distance).limit(limit)


def sqlite_candidates(session: Session, shop_id: str, product_id: str, model: str, query: list[float],
                      manual: bool) -> Iterator[tuple[float, str, Asset]]:
    """按批精确评分。session 为 Session，店铺、商品、模型为 str，query 为向量，manual 为 bool，返回负分、主键及素材迭代器，数据库异常向上抛出。"""
    column = Asset.manual_embedding if manual else Asset.embedding
    stmt = select(Asset, column).where(
        Asset.shop_id == shop_id, Asset.product_id == product_id, Asset.model == model, Asset.status == "approved",
        func.lower(Asset.source) != "synthetic" if production() else True,
    ).execution_options(yield_per=64)
    for asset, vector in session.execute(stmt):
        if len(vector) != DIMENSIONS:
            raise HTTPException(503, "索引维度异常，请重新处理素材")
        score = math.fsum(a * b for a, b in zip(query, vector))
        yield -max(-1.0, min(1.0, score)), asset.id, asset


def candidates(session: Session, me: Actor, product_id: str, query: list[float], limit: int,
               manual: bool) -> list[tuple[float, str, Asset]]:
    """按权限取候选。参数为数据库 Session、Actor、商品 str、向量 list[float]、条数 int、人工基线 bool，返回排序元组列表，查询异常向上传递。"""
    model = embedding_model()
    if session.get_bind().dialect.name == "postgresql":
        # 本事务内允许过滤后继续扫描，防止其他租户或大量同类素材挤掉小店和文字候选。
        session.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
        session.execute(text("SET LOCAL hnsw.ef_search = 100"))
        # 三个并列的有界索引扫描共用一个语句快照，撤回或更换商品时不会混入另一时点的授权。
        scans = [ranked_sql(me.shop_id, product_id, model, kind, query, max(32, limit), manual)
                 for kind in THRESHOLDS]
        stmt = select(Asset, scans[0].selected_columns.distance).from_statement(union_all(*scans))
        return sorted((distance - 1, asset.id, asset) for asset, distance in session.execute(stmt)
                      if distance is not None and math.isfinite(distance))
    pools: dict[str, list] = {kind: [] for kind in THRESHOLDS}
    # 小库流式精确计算，按模态分别保留前 K，限制 Python 工作集并避免大量图片挤掉可信文字。
    for row in sqlite_candidates(session, me.shop_id, product_id, model, query, manual):
        pool = pools[row[2].kind]
        pool.append(row)
        if len(pool) >= 2 * limit:
            pools[row[2].kind] = heapq.nsmallest(limit, pool)
    return sorted(row for pool in pools.values() for row in pool)


def public_item(item: Asset, score: float) -> dict:
    """裁剪 item（Asset）与 score（float 原始分数）为对客 dict，仅输出人工说明，异常数据由上游过滤。"""
    return {"id": item.id, "title": item.title, "kind": item.kind, "text": item.description,
            "score": score, "source": item.source, "product_id": item.product_id, "version": item.version,
            "url": media_url(item), "start_sec": seconds(item.start_ms), "start_seconds": seconds(item.start_ms),
            "end_sec": seconds(item.end_ms)}


def select_delivery(items: list[dict], limit: int) -> list[dict]:
    """将 items（list[dict] 排序候选）裁成至多 limit（int）条，返回 list[dict]，缺少必要字段抛 KeyError。"""
    counts: Counter[str] = Counter()
    selected = []
    seen = set()
    for item in items:
        kind = item["kind"]
        key = (item["id"], item["version"])
        # 按原始浮点数比较，等于阈值的条目通过，避免界面舍入误放行。
        if (key in seen or not math.isfinite(item["score"]) or item["score"] < THRESHOLDS[kind]
                or counts[kind] >= LIMITS.get(kind, limit)):
            continue
        selected.append(item)
        seen.add(key)
        counts[kind] += 1
    result = selected[:limit]
    # 保留最高分可信文字，即使分数最高的前几项全为图片。
    if counts["text"] and all(row["kind"] != "text" for row in result):
        result[-1] = next(row for row in selected if row["kind"] == "text")
    return result


def retrieve(session: Session, me: Actor, product_id: str, vector: list[float], limit: int,
             delivery: bool, manual: bool = False) -> dict:
    """执行检索。参数为 Session、Actor、商品 str、查询向量、条数 int、投放及基线 bool，返回命中和模式 dict，查询故障抛数据库或 HTTP 异常。"""
    rows = candidates(session, me, product_id, vector, limit, manual)
    items = [public_item(item, -distance) for distance, _, item in rows if distance < 0]
    items = select_delivery(items, limit) if delivery else items[:limit]
    fallback = "" if any(item["kind"] == "text" and item["score"] >= THRESHOLDS["text"] for item in items) else FALLBACK
    return {"items": items, "fallback": fallback, "model": embedding_model(), "dimensions": DIMENSIONS,
            "metric": "cosine", "mode": "local" if embedding_model() == LOCAL_MODEL else "connected",
            "backend": "pgvector" if session.get_bind().dialect.name == "postgresql" else "sqlite-exact"}
