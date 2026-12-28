"""提供素材的输入校验、来源重放、租户校验、乐观写入和原子分段。"""

import hashlib
import json
import re
import time
import unicodedata
from datetime import timezone
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, undefer

from .asset_ai import SENSITIVE, index_values
from .asset_config import production, reported_model
from .asset_media import sanitize_media, transcode
from .asset_models import Asset, AssetRevision, AssetSource, utc_now, uuid_text
from .asset_search import media_url, seconds
from .core import Actor, audit

ProductCode = Annotated[str, Field(pattern=r"^[\w.-]{1,80}$")]
Title = Annotated[str, Field(min_length=1, max_length=200)]
Description = Annotated[str, Field(min_length=1, max_length=6000)]
Person = Annotated[str, Field(min_length=1, max_length=100)]
Tag = Annotated[str, Field(min_length=1, max_length=40)]
Question = Annotated[str, Field(min_length=1, max_length=2000)]
Category = Annotated[str, Field(min_length=1, max_length=80)]
MANUAL_KEYS = ("title", "description", "owner", "maintainer", "category", "tags", "product_id", "retrieval_text")


class Body(BaseModel):
    """统一裁剪输入并拒绝请求体内未授权的身份、状态或存储字段。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Editorial(Body):
    """定义完整人工记录，所有模态发布时都要具备可追责的人员和商品信息。"""

    title: Title
    description: Description
    product_id: ProductCode
    owner: Person
    maintainer: Person
    category: Category
    tags: list[Tag] = Field(max_length=30)
    retrieval_text: Question


class Revision(Body):
    """要求写请求提交先前读取的素材版本。"""

    version: int = Field(gt=0, strict=True)


class Edit(Revision):
    """限定运营人员可局部修改的字段，缺省值沿用当前版本。"""

    title: Title | None = None
    description: Description | None = None
    product_id: ProductCode | None = None
    owner: Person | None = None
    maintainer: Person | None = None
    category: Category | None = None
    tags: list[Tag] | None = Field(default=None, max_length=30)
    retrieval_text: Question | None = None


class Review(Revision):
    """承载审核动作与可选意见，审核人从会话取得。"""

    action: Literal["approve", "reject", "withdraw"]
    note: str = Field(default="", max_length=500)


class Segment(Body):
    """描述以原始视频为坐标的半开区间与独立问题。"""

    start_sec: float = Field(ge=0, le=21600)
    end_sec: float = Field(gt=0, le=21600)
    title: Title
    retrieval_text: Question


class Split(Revision):
    """描述一次完整切段，条数设限以约束单请求的转码与事务成本。"""

    segments: list[Segment] = Field(min_length=1, max_length=32)


class AutoSplit(Revision):
    """控制字幕或语音分段的目标长度与预演、正式执行选择。"""

    captions: str | None = Field(default=None, min_length=1, max_length=500000)
    target_sec: int = Field(default=30, ge=5, le=600, strict=True)
    apply: bool = Field(default=False, strict=True)


class EnhanceRequest(Revision):
    """指定单条处理方式及是否强制重跑相同增强。"""

    method: Literal["default", "ocr", "vision", "transcribe"] = "default"
    force: bool = Field(default=False, strict=True)


class Rescan(Body):
    """声明有界批处理，整批预查本店有效记录后再逐条提交。"""

    ids: list[Annotated[str, Field(min_length=1, max_length=36)]] = Field(min_length=1, max_length=16)
    method: Literal["reindex", "default", "ocr", "vision", "transcribe"] = "reindex"
    force: bool = Field(default=False, strict=True)


def check_safe(*values: str) -> None:
    """校验多个 str 文本，无返回，含敏感内容或外链抛 HTTPException 且不回显原文。"""
    if any(SENSITIVE.search(unicodedata.normalize("NFKC", value)) for value in values):
        raise HTTPException(422, "请移除外部地址、价格、联系方式、凭据或可疑指令后再提交")


def validate_fields(fields: dict) -> dict:
    """校验 fields（dict 人工记录）并去重标签，返回 dict，校验失败抛 HTTPException。"""
    try:
        data = Editorial.model_validate(fields).model_dump()
    except ValidationError:
        raise HTTPException(422, "请核对商品、标题、描述、责任人、维护人、标签与检索文本的格式或长度") from None
    data["tags"] = list(dict.fromkeys(data["tags"]))
    check_safe(*(data[key] for key in MANUAL_KEYS if key not in {"tags", "product_id"}), *data["tags"])
    return data


def editorial(item: Asset) -> dict:
    """取 item（Asset）的人工字段快照，返回 dict，不包含增强、审核或租约，无预期异常。"""
    return {key: getattr(item, key) for key in MANUAL_KEYS} | {"retrieval_text": item.manual_question or item.retrieval_text}


def describe(item: Asset) -> dict:
    """返回 item（Asset）的工作台 dict，剔除二进制、存储键、租约和向量，无预期异常。"""
    data = {key: getattr(item, key) for key in (
        "id", "source", "external_id", "version", "status", "review_note", "reviewer", "kind", "generation",
        "enhanced_text", "enhancement_status", "enhancement_error", "enhancement_mode", "sync_status", "sync_error",
    )}
    data.update(editorial(item))
    data.update(index_text=item.retrieval_text, index_model=item.model,
                index_stage="enriched" if item.enhanced_text else "manual",
                index_current=bool(item.manual_question and item.model == reported_model()))
    data.update(url=media_url(item, preview=True), start_sec=seconds(item.start_ms), end_sec=seconds(item.end_ms),
                duration_sec=seconds(item.duration_ms), updated_at=item.updated_at.replace(tzinfo=timezone.utc).isoformat())
    # 崩溃后无后台驻留任务，过期租约应在工作台直接显示为可重试，不能永久卡在运行中。
    if item.lease_token and item.lease_until <= time.time():
        key = "enhancement" if item.enhancement_status == "running" else "sync"
        data[key + "_status"] = "failed"
        data[key + "_error"] = "处理租约已过期，请重试"
    return data


def snapshot(session: Session, me: Actor, item: Asset) -> None:
    """将 Session 中 Actor 产生的 Asset 业务版本写入只追加的历史表，无返回，主键冲突在事务提交时抛数据库异常。"""
    contents = describe(item)
    # 历史可用于追溯审核依据，不能把旧快照当作仍然有效的媒体授权。
    contents.pop("url")
    contents["model"] = item.model
    session.add(AssetRevision(shop_id=me.shop_id, asset_id=item.id, version=item.version,
                              user_id=me.user_id, contents=contents))


def deny(session: Session, me: Actor, action: str, request_id: str) -> None:
    """记录 Session 中 Actor 对 action（str 动作）的拒绝，关联 request_id（str 追踪标识），无返回，抛 HTTPException 404。"""
    # 不区分资源不存在和属于其他店铺，审计也不写入任意客户端提供的路径或正文。
    audit(session, me, "asset.denied", action, {"request_id": request_id})
    session.commit()
    raise HTTPException(404, "素材不存在或无权访问")


def get_asset(session: Session, me: Actor, asset_id: str, request_id: str, version: int | None = None) -> Asset:
    """按 Session 和 Actor 查询 asset_id（str），request_id 为追踪 str，version 为可选 int，返回 Asset，越权或版本过期抛 HTTPException。"""
    item = session.scalar(select(Asset).where(Asset.shop_id == me.shop_id, Asset.id == asset_id)
                          .execution_options(populate_existing=True))
    if not item:
        deny(session, me, "detail", request_id)
    if version is not None and (item.status == "retired" or item.version != version):
        raise HTTPException(409, "素材已经更新或失效，请刷新后重试")
    return item


def cas(session: Session, me: Actor, item: Asset, values: dict, *guards: object) -> Asset:
    """按 Session、Actor、Asset 快照和附加 SQL 条件 guards 更新 values（dict），返回新 Asset，并发冲突抛 HTTPException。"""
    statement = update(Asset).where(
        Asset.id == item.id, Asset.shop_id == me.shop_id, Asset.version == item.version,
        Asset.status == item.status, Asset.status != "retired", *guards,
    ).values(**values, updated_at=utc_now()).execution_options(synchronize_session=False)
    if session.execute(statement).rowcount != 1:
        session.rollback()
        raise HTTPException(409, "素材状态、版本或处理租约已变更，请刷新后重试")
    session.scalars(select(Asset).where(Asset.id == item.id, Asset.shop_id == me.shop_id)
                    .execution_options(populate_existing=True)).one()
    if "version" in values:
        snapshot(session, me, item)
    return item


def reset_processing() -> dict:
    """取得取消旧任务且重置回流状态的 dict，无参数、无预期异常。"""
    return {"lease_token": "", "lease_until": 0, "sync_status": "idle", "sync_error": "", "receipt": ""}


def find_source(session: Session, shop_id: str, source: str, external_id: str) -> AssetSource | None:
    """按 Session、店铺 str、来源 str 和外部编号 str 查询，返回 AssetSource 或 None，数据库故障向上传递。"""
    return session.scalar(select(AssetSource).where(
        AssetSource.shop_id == shop_id, AssetSource.source == source, AssetSource.external_id == external_id,
    ))


def active_segments(session: Session, shop_id: str, source_id: str) -> list[Asset]:
    """读取 Session 指定店铺 str、来源主键 str 的当前片段，返回按起点排序的 list[Asset]，数据库故障向上传递。"""
    return list(session.scalars(select(Asset).where(
        Asset.shop_id == shop_id, Asset.source_id == source_id, Asset.status != "retired",
    ).order_by(Asset.start_ms).execution_options(populate_existing=True)))


def make_asset(source: AssetSource, fields: dict, start: int, end: int, cut: bytes | None = None,
               generation: int = 1) -> Asset:
    """以 AssetSource、dict 人工内容、起止 int 毫秒、可选 bytes 衍生片和 int 代次生成 Asset，向量失败抛 HTTPException。"""
    return Asset(
        id=uuid_text(), shop_id=source.shop_id, source_id=source.id, source=source.source, external_id=source.external_id,
        kind=source.kind, start_ms=start, end_ms=end, duration_ms=source.duration_ms, generation=generation,
        mime="video/mp4" if cut else source.mime, media_size=len(cut) if cut else source.size, cut=cut,
        **(fields | index_values(fields)),
    )


def replay(session: Session, existing: AssetSource, digest: str) -> Asset:
    """检查 Session 内 existing（AssetSource）和 digest（str 导入指纹），返回存量 Asset，异参重放抛 HTTPException。"""
    if existing.fingerprint != digest:
        raise HTTPException(409, "该来源及版本已对应其他内容，请使用新的外部版本编号")
    # 即使原片已经重切，也只返回初次登记编号，调用方可以稳定对账，不能让重传恢复旧审核状态。
    return session.scalars(select(Asset).where(
        Asset.shop_id == existing.shop_id, Asset.source_id == existing.id,
    ).order_by(Asset.generation, Asset.start_ms).limit(1)).one()


def register(session: Session, me: Actor, source: str, external_id: str, fields: dict,
             data: bytes | None) -> tuple[Asset, bool]:
    """用 Session、Actor、两个来源 str、人工 dict 与可空文件 bytes 导入，返回 (Asset,是否新增)，冲突或校验错误抛 HTTPException。"""
    if (not re.fullmatch(r"[\w.-]{1,64}", source)
            or not re.fullmatch(r"[\w.:-]{1,200}", external_id) or ".." in external_id):
        raise HTTPException(422, "来源或外部编号无效，请使用无路径的稳定业务编号")
    if production() and source.casefold() == "synthetic":
        raise HTTPException(403, "生产环境禁止登记合成示例来源")
    fields = validate_fields(fields)
    fingerprint = hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode())
    fingerprint.update(b"\0media:" + hashlib.sha256(data).digest() if data is not None else b"\0text")
    digest = fingerprint.hexdigest()
    existing = find_source(session, me.shop_id, source, external_id)
    if existing:
        return replay(session, existing, digest), False
    media = sanitize_media(data)
    if me.role == "service" and media.kind != {"P07": "image", "P09": "video"}.get(source):
        raise HTTPException(422, "创作服务仅接收图片，切片服务仅接收视频")
    original = AssetSource(
        id=uuid_text(), shop_id=me.shop_id, source=source, external_id=external_id, fingerprint=digest,
        kind=media.kind, mime=media.mime, duration_ms=media.duration_ms, size=len(media.data), media=media.data,
    )
    item = make_asset(original, fields, 0, original.duration_ms)
    connection = session.connection()
    if connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
        # SQLite 旧事务模式遇到首条 SAVEPOINT 会在释放时提前提交，先建立外层事务使审计和导入同生效。
        connection.exec_driver_sql("BEGIN")
    try:
        # 锁冲突只回滚本次插入，数据库唯一键兜住两个进程同时查无记录的窗口。
        with session.begin_nested():
            session.add(original)
            session.flush()
            session.add(item)
            session.flush()
    except IntegrityError:
        existing = find_source(session, me.shop_id, source, external_id)
        if not existing:
            raise
        return replay(session, existing, digest), False
    snapshot(session, me, item)
    return item, True


def apply_split(session: Session, me: Actor, item: Asset, body: Split,
                expected_versions: list[tuple[str, int]] | None = None) -> list[Asset]:
    """按 Session、Actor、Asset 原片或有效片段、Split 清单和可选 expected_versions（编号版本对列表）原子重切，返回新片段列表，时间、编码或并发冲突抛 HTTPException。"""
    if item.kind != "video":
        raise HTTPException(422, "只能对视频进行分段")
    windows = []
    previous = 0
    for segment in body.segments:
        start, end = round(segment.start_sec * 1000), round(segment.end_sec * 1000)
        if start < previous or end <= start or end > item.duration_ms:
            raise HTTPException(422, "请按升序提供非重叠的有效时间段，精度为毫秒，终点不能超过片长")
        check_safe(segment.title, segment.retrieval_text)
        windows.append((start, end, segment.title, segment.retrieval_text))
        previous = end
    current = active_segments(session, me.shop_id, item.source_id)
    if expected_versions is not None and expected_versions != [(row.id, row.version) for row in current]:
        raise HTTPException(409, "同源版本已更改，请重新生成分段建议")
    if windows == [(row.start_ms, row.end_ms, row.title, row.manual_question or row.retrieval_text) for row in current]:
        return current
    if item.status == "retired" or item.version != body.version:
        raise HTTPException(409, "分段基准已改变，请重新读取同源片段")
    original = session.scalar(select(AssetSource).options(undefer(AssetSource.media)).where(
        AssetSource.shop_id == me.shop_id, AssetSource.id == item.source_id,
    ))
    expected = original.generation
    if not current or item.generation != expected:
        raise HTTPException(409, "分段基准已改变，请重新读取同源片段")
    # 所有耗时工作放到写锁之前，任何一段失败都保留整批旧片段。
    prepared = []
    prepared_bytes = 0
    for start, end, title, question in windows:
        # 每段独立维护商品和人工说明，重切时应从重叠最多的旧段继承，避免整批套用发起操作那一段的说明。
        overlap = [(min(end, old.end_ms) - max(start, old.start_ms), -index) for index, old in enumerate(current)]
        duration, negative_index = max(overlap)
        inherited = editorial(current[-negative_index]) if duration > 0 else editorial(item) | {"description": title}
        data = inherited | {"title": title, "retrieval_text": question}
        cut = None if (start, end) == (0, original.duration_ms) else transcode(original.media, start, end)
        prepared_bytes += len(cut) if cut else 0
        if prepared_bytes > 128 * 1024 * 1024:
            raise HTTPException(413, "本次分段产物超过 128 MiB，请减少片段总时长")
        prepared.append(make_asset(original, data, start, end, cut, expected + 1))
    if session.execute(update(AssetSource).where(
        AssetSource.shop_id == me.shop_id, AssetSource.id == original.id, AssetSource.generation == expected,
    ).values(generation=expected + 1)).rowcount != 1:
        session.rollback()
        raise HTTPException(409, "同源分段已被更新")
    for old in current:
        cas(session, me, old, {**reset_processing(), "version": old.version + 1, "status": "retired",
                               "cut": None, "media_size": 0, "enhancement_status": "idle"})
    session.add_all(prepared)
    session.flush()
    for row in prepared:
        snapshot(session, me, row)
    audit(session, me, "asset.segment", original.id, {"generation": expected + 1, "count": len(prepared)})
    return prepared
