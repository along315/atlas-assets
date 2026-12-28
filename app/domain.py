"""多模态素材库的 HTTP 边界、审核生命周期、受权播放与双向接入。"""

import logging
import re
import time
from threading import BoundedSemaphore
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.types import Message
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from .asset_ai import embed, enhance_content, index_values, safe_text
from .asset_config import ai_mode, asr_backend, capabilities, embedding_model, production, reported_model
from .asset_media import UPLOAD_LIMIT, byte_range
from .asset_models import DIMENSIONS, Asset, AssetRevision, AssetSource, Kind, Status, uuid_text
from .asset_search import retrieve
from .asset_store import (
    AutoSplit, Edit, EnhanceRequest, Rescan, Review, Revision, Split, active_segments, apply_split, cas, check_safe, deny, describe, editorial,
    find_source, get_asset, register, reset_processing, validate_fields,
)
from .asset_timeline import read_captions, suggestions, transcribe
from .core import Actor, actor, audit, db, peer, require

logger = logging.getLogger("atlas.assets")
Store = Annotated[Session, Depends(db)]
Reader = Annotated[Actor, Depends(actor)]
Staff = Annotated[Actor, Depends(require("operator", "reviewer"))]
Editor = Annotated[Actor, Depends(require("operator"))]
Reviewer = Annotated[Actor, Depends(require("reviewer"))]
Importer = Annotated[Actor, Depends(require("operator", "service"))]
Phrase = Annotated[str, Query(min_length=1, max_length=500)]
Product = Annotated[str, Query(pattern=r"^[\w.-]{1,80}$")]
TopK = Annotated[int, Query(ge=1, le=100)]
UPLOAD_SLOTS = BoundedSemaphore(2)
RECOGNITION_SLOTS = BoundedSemaphore(2)
IMPORT_SERVICES = {"atlas-studio": "P07", "P07": "P07", "atlas-clips": "P09", "P09": "P09"}
READ_SERVICES = {"atlas-advisor", "atlas-harness", "P04", "P06"}
SAMPLES = Path(__file__).resolve().parents[1] / "docs" / "samples"


def check_scope(request: Request, session: Session, me: Actor, claimed: str | None = None) -> None:
    """核对 Request、数据库 Session、Actor 和可选 claimed 店铺 str，无返回，冒用其他店铺时审计并抛 HTTPException。"""
    shops = request.query_params.getlist("shop_id") + ([claimed] if claimed is not None else [])
    if any(shop != me.shop_id for shop in shops):
        audit(session, me, "asset.denied", "scope", {"request_id": request.state.request_id})
        session.commit()
        raise HTTPException(403, "不允许跨店访问素材")


def enforce_scope(request: Request, session: Store, me: Reader) -> None:
    """核验所有业务路由的 Request、Session 与 Actor 店铺范围，无返回，伪造店铺抛 HTTPException。"""
    check_scope(request, session, me)
    if me.role == "service":
        route = request.scope["route"].path
        imported = route.endswith("/assets/import") and me.name in IMPORT_SERVICES
        readable = route.endswith(("/search", "/media/{asset_id}")) and me.name in READ_SERVICES
        if not imported and not readable:
            audit(session, me, "asset.denied", "service", {"request_id": request.state.request_id})
            session.commit()
            raise HTTPException(403, "该服务无权执行此素材操作")


router = APIRouter(dependencies=[Depends(enforce_scope)])


@router.get("/assets-capabilities")
def processing_capabilities(me: Staff) -> dict:
    """按 me（Actor 管理身份）查看识别和索引部署状态，返回 dict，不执行模型调用，越权由依赖抛 HTTPException。"""
    return capabilities()


@router.get("/assets")
def list_assets(request: Request, me: Staff, session: Store, q: str = Query("", max_length=200),
                kind: Kind | None = None, status: Status | None = None, product_id: str | None = None,
                offset: int = Query(0, ge=0, le=100000), limit: int = Query(60, ge=1, le=200)) -> dict:
    """查询管理列表。参数为 Request、Actor、Session、关键字及模态状态商品 str、偏移与条数 int，返回分页 dict，越权或参数错误抛 HTTPException。"""
    filters = [Asset.shop_id == me.shop_id]
    for column, value in ((Asset.kind, kind), (Asset.status, status), (Asset.product_id, product_id)):
        if value:
            filters.append(column == value)
    if term := q.strip():
        filters.append(or_(*(column.icontains(term, autoescape=True) for column in (
            Asset.title, Asset.description, Asset.retrieval_text, Asset.product_id, Asset.owner, Asset.maintainer,
            Asset.category, Asset.source, Asset.external_id,
        ))))
    counts = dict.fromkeys(("pending", "approved", "withdrawn", "rejected", "retired"), 0)
    counts.update(dict(session.execute(select(Asset.status, func.count()).where(
        Asset.shop_id == me.shop_id).group_by(Asset.status)).all()))
    counts["all"] = sum(counts.values())
    total = session.scalar(select(func.count()).select_from(Asset).where(*filters))
    rows = session.scalars(select(Asset).where(*filters).order_by(Asset.updated_at.desc(), Asset.id).offset(offset).limit(limit))
    return {"items": [describe(row) for row in rows], "counts": counts, "total": total,
            "model": reported_model(), "dimensions": DIMENSIONS, "mode": capabilities()["enhancement"]}


def persist_upload(request: Request, session: Session, me: Actor, form: FormData) -> dict:
    """将 Request、Session、Actor 与校验后的 FormData 写入本店，返回素材 dict，文件、权限或重复冲突抛 HTTPException。"""
    mandatory = {"source", "external_id", "product_id", "title", "description"}
    if (not mandatory.issubset(form) or len(form.multi_items()) != len(form)
            or any(not isinstance(value, str) for key, value in form.items() if key != "file")):
        raise HTTPException(422, "请完整填写来源、编号、商品、标题和描述，每项只能提交一次")
    check_scope(request, session, me, form.get("shop_id"))
    source = form["source"].strip()
    file = form.get("file")
    if file is not None and not isinstance(file, UploadFile):
        raise HTTPException(422, "请以文件字段上传媒体")
    if me.role == "service":
        # 服务身份决定允许声明的来源，不能用创作令牌伪造直播切片的归属。
        if source != IMPORT_SERVICES[me.name]:
            audit(session, me, "asset.denied", "source", {"request_id": request.state.request_id})
            session.commit()
            raise HTTPException(403, "来源与接入服务不一致")
        if not file:
            raise HTTPException(422, "创作与切片接入必须包含实际媒体")
    fields = {
        "product_id": form["product_id"], "title": form["title"], "description": form["description"],
        "owner": form.get("owner", "").strip() or me.name, "maintainer": form.get("maintainer", "").strip() or me.name,
        "category": form.get("category", "").strip() or "通用",
        "tags": [value.strip() for value in re.split("[,，]", form.get("tags", "")) if value.strip()],
        "retrieval_text": form.get("retrieval_text", "").strip() or form["title"],
    }
    data = file.file.read(UPLOAD_LIMIT + 1) if file is not None else None
    item, created = register(session, me, source, form["external_id"].strip(), fields, data)
    audit(session, me, "asset.import" if created else "asset.replay", item.id,
          {"kind": item.kind, "version": item.version, "request_id": request.state.request_id})
    session.commit()
    # 接入服务只能取得回执，不能借同源重放读取运营新修订的内容。
    if me.role == "service":
        return {"id": item.id, "duplicate": not created}
    return {**describe(item), "duplicate": not created}


@router.post("/assets/import")
async def import_asset(request: Request, session: Store, me: Importer) -> dict:
    """鉴权后限流读取 Request，使用 Session、Actor 返回素材 dict，超限抛 HTTPException 413，繁忙抛 429。"""
    multipart = request.headers.get("content-type", "").split(";", 1)[0].lower().strip()
    if multipart not in {"application/x-www-form-urlencoded", "multipart/form-data"}:
        raise HTTPException(415, "需要表单或文件上传")
    limit = UPLOAD_LIMIT + 1024 * 1024 if multipart == "multipart/form-data" else 64 * 1024
    length = request.headers.get("content-length", "0")
    if not re.fullmatch(r"[0-9]{1,18}", length) or int(length) > limit:
        raise HTTPException(413, "上传请求体超过限制")
    received = 0

    async def bounded_receive() -> Message:
        """累加 ASGI 请求体。无参数，返回 Message 数据块，越界抛 HTTPException 并由表单解析器关闭临时文件。"""
        nonlocal received
        chunk = await request.receive()
        received += len(chunk.get("body", b""))
        # 不能只信任 Content-Length，分块传输也必须在写入临时盘之前检查字节数量。
        if received > limit:
            raise HTTPException(413, "上传请求体超过限制")
        return chunk

    if not UPLOAD_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "上传任务繁忙，请稍后重试", headers={"Retry-After": "5"})
    try:
        bounded = Request(request.scope, bounded_receive)
        async with bounded.form(max_files=1, max_fields=16, max_part_size=32 * 1024) as form:
            return await run_in_threadpool(persist_upload, request, session, me, form)
    finally:
        UPLOAD_SLOTS.release()


@router.get("/assets/{asset_id}")
def detail(asset_id: str, request: Request, session: Store, me: Staff) -> dict:
    """读取 asset_id（str），参数还含 Request、Session、Actor，返回工作台 dict，越权或不存在抛 HTTPException。"""
    return describe(get_asset(session, me, asset_id, request.state.request_id))


@router.get("/assets/{asset_id}/history")
def history(asset_id: str, request: Request, session: Store, me: Staff,
            before: int | None = Query(None, ge=1), limit: int = Query(20, ge=1, le=100)) -> dict:
    """读取 asset_id（str）的历史。参数为 Request、Session、Actor、可选 int 版本上界及 int 条数，返回 dict，越权抛 HTTPException。"""
    get_asset(session, me, asset_id, request.state.request_id)
    filters = [AssetRevision.shop_id == me.shop_id, AssetRevision.asset_id == asset_id]
    if before is not None:
        filters.append(AssetRevision.version < before)
    versions = session.scalars(select(AssetRevision).where(*filters).order_by(AssetRevision.version.desc()).limit(limit))
    return {"items": [entry.contents | {"user_id": entry.user_id} for entry in versions]}


@router.patch("/assets/{asset_id}")
def edit(asset_id: str, body: Edit, request: Request, session: Store, me: Editor) -> dict:
    """更新 asset_id（str），参数为 Edit 人工字段、Request、Session、Actor，返回 dict，越权或版本过期抛 HTTPException。"""
    item = get_asset(session, me, asset_id, request.state.request_id, body.version)
    snapshot = editorial(item)
    fields = validate_fields(snapshot | body.model_dump(exclude={"version"}, exclude_unset=True))
    if fields == snapshot and item.model == embedding_model():
        return describe(item)
    # 改绑商品或编辑发布说明后必须重审，自动描述与回流回执也只能对应原版本。
    changes = {**fields, **index_values(fields), **reset_processing(), "status": "pending", "version": item.version + 1,
               "reviewer": "", "review_note": "", "enhancement_status": "idle", "enhancement_error": "",
               "enhancement_mode": "", "enhanced_text": ""}
    cas(session, me, item, changes)
    audit(session, me, "asset.edit", item.id,
          {"version": item.version, "fields": [key for key in fields if fields[key] != snapshot[key]]})
    session.commit()
    return describe(item)


@router.post("/assets/{asset_id}/review")
def review(asset_id: str, body: Review, request: Request, session: Store, me: Reviewer) -> dict:
    """审核 asset_id（str）。参数为 Review、Request、Session、Actor，返回 dict，非法流转或并发冲突抛 HTTPException。"""
    item = get_asset(session, me, asset_id, request.state.request_id, body.version)
    check_safe(body.note)
    permitted, target = {
        "approve": ({"pending", "withdrawn", "rejected"}, "approved"),
        "reject": ({"pending"}, "rejected"),
        "withdraw": ({"approved"}, "withdrawn"),
    }[body.action]
    if item.status not in permitted:
        raise HTTPException(409, "当前状态不能执行此审核动作")
    changes = {**reset_processing(), "status": target, "version": item.version + 1, "review_note": body.note,
               "reviewer": me.name}
    if target == "approved":
        if production() and item.source.casefold() == "synthetic":
            raise HTTPException(403, "生产环境禁止发布合成示例")
        validate_fields(editorial(item))
        if item.model != embedding_model():
            changes.update(index_values(editorial(item), item.enhanced_text))
    if item.enhancement_status == "running":
        changes.update(enhancement_status="idle", enhancement_error="")
    cas(session, me, item, changes)
    audit(session, me, "asset." + body.action, item.id, {"version": item.version, "request_id": request.state.request_id})
    session.commit()
    return describe(item)


@router.get("/assets/{asset_id}/segments")
def segments(asset_id: str, request: Request, session: Store, me: Staff) -> dict:
    """按 asset_id（str）、Request、Session、Actor 查询当前视频清单，返回 dict，非视频或越权抛 HTTPException。"""
    item = get_asset(session, me, asset_id, request.state.request_id)
    if item.kind != "video":
        raise HTTPException(422, "该素材不是视频")
    return {"items": [describe(row) for row in active_segments(session, me.shop_id, item.source_id)]}


@router.post("/assets/{asset_id}/segments")
def resegment(asset_id: str, body: Split, request: Request, session: Store, me: Editor) -> dict:
    """按 asset_id（str）、Split、Request、Session、Actor 原子重切，返回片段 dict，校验或并发失败抛 HTTPException。"""
    item = get_asset(session, me, asset_id, request.state.request_id)
    prepared = apply_split(session, me, item, body)
    session.commit()
    return {"items": [describe(row) for row in prepared]}


def media_response(asset_id: str, request: Request, session: Session, me: Actor, preview: bool) -> Response:
    """按 asset_id（str）、Request、Session、Actor 和 preview（bool 预览）读取授权字节，返回 Response，越权或范围无效抛 HTTPException。"""
    conditions = [Asset.shop_id == me.shop_id, Asset.id == asset_id, Asset.kind != "text",
                  Asset.status != "retired" if preview else Asset.status == "approved"]
    if not preview and production():
        conditions.append(func.lower(Asset.source) != "synthetic")
    info = session.execute(select(Asset.media_size, Asset.mime, Asset.version).where(*conditions)).first()
    if not info:
        deny(session, me, "preview" if preview else "media", request.state.request_id)
    header = request.headers.get("range")
    start, end = byte_range(header, info.media_size)
    length = end - start + 1
    headers = {"Accept-Ranges": "bytes", "Content-Length": str(length), "Cache-Control": "private, no-store",
               "Content-Disposition": "inline", "Cross-Origin-Resource-Policy": "same-origin"}
    if header:
        headers["Content-Range"] = f"bytes {start}-{end}/{info.media_size}"
    data = b""
    if request.method != "HEAD":
        # 在最终字节查询复核版本与权限，避免预检与取数之间恰好发生撤回。截取由数据库完成。
        # 即使衍生文件丢失也不能退回完整原片，否则同源未审核内容会被公开。
        blob = case((or_(Asset.start_ms > 0, Asset.end_ms < Asset.duration_ms), Asset.cut), else_=AssetSource.media)
        data = session.scalar(select(func.substr(blob, start + 1, length)).select_from(Asset).join(
            AssetSource, and_(AssetSource.id == Asset.source_id, AssetSource.shop_id == Asset.shop_id),
        ).where(*conditions, Asset.version == info.version))
        if data is None:
            deny(session, me, "media", request.state.request_id)
        if len(data) != length:
            raise HTTPException(503, "存储长度异常，请检查媒体完整性")
    return Response(content=bytes(data), status_code=206 if header else 200, media_type=info.mime, headers=headers)


@router.get("/media/{asset_id}")
@router.head("/media/{asset_id}")
def media(asset_id: str, request: Request, session: Store, me: Reader) -> Response:
    """按 asset_id（str）、Request、Session 和 Actor 下载已批准媒体，返回 Response，越权或范围无效抛 HTTPException。"""
    return media_response(asset_id, request, session, me, False)


@router.get("/assets/{asset_id}/preview")
@router.head("/assets/{asset_id}/preview")
def preview(asset_id: str, request: Request, session: Store, me: Staff) -> Response:
    """按 asset_id（str）、Request、Session 和运营 Actor 预览工作版本，返回 Response，越权或范围无效抛 HTTPException。"""
    return media_response(asset_id, request, session, me, True)


def search_result(request: Request, session: Session, me: Actor, q: str, product_id: str | None, limit: int, action: str) -> dict:
    """执行 Request 对应的查询。参数为 Session、Actor、问题和商品 str、条数 int、动作 str，返回 dict，输入、授权或模型异常抛 HTTPException。"""
    started = time.monotonic()
    if len(request.query_params.getlist("product_id")) > 1 or (production() and "product_id" not in request.query_params):
        raise HTTPException(422, "请明确提交唯一的关联商品编号")
    if product_id is None:
        # 兼容仅有一种商品的开发库。多商品时绝不猜测目标商品，空库也不会退化为全店查询。
        available = session.scalars(select(Asset.product_id).where(
            Asset.shop_id == me.shop_id, Asset.status == "approved").distinct().limit(2)).all()
        if len(available) > 1:
            raise HTTPException(422, "请指定当前要查询的商品编号")
        product_id = available[0] if available else ""
    query = safe_text(q)
    if not query:
        raise HTTPException(422, "请输入不含敏感信息的检索问题")
    vector = embed(query)
    after = retrieve(session, me, product_id, vector, limit, action == "delivery")
    result = after
    if action == "compare":
        result = {"before": retrieve(session, me, product_id, vector, limit, False, manual=True), "after": after}
    # 不保存检索原文、返回正文及媒体地址。按素材版本记录受影响的调用。
    audit(session, me, "asset." + action, product_id, {
        "request_id": request.state.request_id, "model": after["model"], "dimensions": DIMENSIONS,
        "backend": after["backend"], "elapsed_ms": round((time.monotonic() - started) * 1000),
        "hits": [{"id": row["id"], "version": row["version"]} for row in after["items"]],
    })
    session.commit()
    return result


@router.get("/search")
def search(request: Request, session: Store, me: Reader, q: Phrase, product_id: Product | None = None, limit: TopK = 10) -> dict:
    """检索全部已批准候选。参数为 Request、Session、Actor、问题与商品 str、条数 int，返回 dict，授权或检索失败抛 HTTPException。"""
    return search_result(request, session, me, q, product_id, limit, "search")


@router.get("/delivery")
def delivery(request: Request, session: Store, me: Reader, q: Phrase, product_id: Product | None = None, limit: TopK = 10) -> dict:
    """按阈值投放。参数为 Request、Session、Actor、问题与商品 str、条数 int，返回 dict，授权或检索失败抛 HTTPException。"""
    return search_result(request, session, me, q, product_id, limit, "delivery")


@router.get("/search/compare")
def compare(request: Request, session: Store, me: Staff, q: Phrase, product_id: Product | None = None, limit: TopK = 10) -> dict:
    """比较人工与增强排序。参数为 Request、Session、Actor、问题与商品 str、条数 int，返回 dict，授权或检索失败抛 HTTPException。"""
    return search_result(request, session, me, q, product_id, limit, "compare")


def send_feedback(me: Actor, item: Asset) -> str:
    """投递 Actor 所属店铺的 Asset 已批准快照，返回 P02 的 str 回执，失败或响应非法抛 HTTPException。"""
    question = editorial(item)["retrieval_text"]
    check_safe(item.description, question)
    result = peer("atlas-conversations", me, "POST", "/api/ingest", timeout=15, json={
        "source": "P08", "external_id": item.id, "version": item.version, "product_id": item.product_id,
        "text": item.description, "question": question,
    })
    if not result.is_success:
        raise HTTPException(502, f"P02 回流返回 HTTP {result.status_code}，请检查下游配置后重试")
    try:
        receipt = result.json()["id"]
        if not isinstance(receipt, str) or not re.fullmatch(r"[\w.:-]{1,200}", receipt):
            raise ValueError
        return receipt
    except (KeyError, ValueError, TypeError):
        raise HTTPException(502, "P02 未返回有效的待审回执") from None


def process(item: Asset, session: Session, me: Actor, operation: str, method: str = "default",
            force: bool = False) -> dict:
    """领取并执行 operation（str 增强或回流）。输入 Asset、Session、Actor、method（str 方式）与 force（bool 重扫），返回工作台 dict，租约或版本冲突抛 HTTPException，外部失败落库。"""
    syncing = operation == "sync"
    if production() and item.source.casefold() == "synthetic":
        raise HTTPException(403, "生产环境禁止处理或回流合成示例")
    if syncing and item.status != "approved":
        raise HTTPException(409, "只有已批准的素材可以回流")
    if syncing and item.sync_status == "sent":
        return describe(item)
    mode = "" if syncing else (ai_mode() if method == "default" else method)
    if ((mode in {"ocr", "vision"} and item.kind != "image") or
            (mode == "transcribe" and item.kind != "video")):
        raise HTTPException(422, "选择的识别方式与素材类型不符")
    if not syncing:
        # 提前失败，避免在无可用索引的部署中白白发送图像或语音。
        embedding_model()
    if (not syncing and not force and item.enhancement_status == "done" and item.enhancement_mode == mode
            and item.model == embedding_model()):
        return describe(item)
    token = uuid_text()
    now = int(time.time())
    # 本地逐窗转写可能慢于实时，按实际片段长度预留有上限的租约，超时后仍允许接管。
    lease_seconds = 300
    if mode in {"connected", "transcribe"} and item.kind == "video":
        windows = (item.end_ms - item.start_ms + 179_999) // 180_000
        lease_seconds = 300 + windows * 480
    changes = {"lease_token": token, "lease_until": now + lease_seconds,
               operation + "_status": "pending" if syncing else "running", operation + "_error": ""}
    if item.lease_until <= now and item.lease_token:
        # 过期租约也可由另一类任务接管，不能把旧操作留成永远运行中的状态。
        other = "enhancement" if syncing else "sync"
        if getattr(item, other + "_status") in {"running", "pending"}:
            changes.update({other + "_status": "failed", other + "_error": "处理租约已过期，请重试"})
    cas(session, me, item, changes, Asset.lease_until <= now)
    audit(session, me, "asset." + operation + ".start", item.id, {"version": item.version})
    data = b""
    if mode in {"local", "connected", "ocr", "vision", "transcribe"} and item.kind != "text":
        data = session.scalar(select(AssetSource.media).where(
            AssetSource.shop_id == me.shop_id, AssetSource.id == item.source_id,
        ))
    # 先持久化租约并释放锁，外部调用不占用数据库连接。晚到的结果须重新匹配原版本和令牌。
    session.commit()
    values = {"lease_token": "", "lease_until": 0}
    outcome = "done"
    try:
        if syncing:
            values.update(sync_status="sent", receipt=send_feedback(me, item))
        else:
            if not RECOGNITION_SLOTS.acquire(blocking=False):
                raise HTTPException(429, "识别任务繁忙，请稍后重试")
            try:
                supplement = enhance_content(item, data, mode)
            finally:
                RECOGNITION_SLOTS.release()
            check_safe(supplement)
            values.update(**index_values(editorial(item), supplement), enhanced_text=supplement,
                          enhancement_status="done", enhancement_mode=mode, version=item.version + 1,
                          sync_status="idle", sync_error="", receipt="")
    except (HTTPException, OSError) as error:
        outcome = "failed"
        reason = str(error.detail) if isinstance(error, HTTPException) else "处理文件失败，请检查临时存储与媒体内容"
        values.update({operation + "_status": "failed", operation + "_error": reason[:200]})
        logger.warning("素材任务失败 operation=%s id=%s version=%d type=%s",
                       operation, item.id, item.version, type(error).__name__)
    cas(session, me, item, values, Asset.lease_token == token, Asset.lease_until > int(time.time()))
    details = {"version": item.version, "mode": mode}
    if syncing and outcome == "done":
        details["receipt"] = item.receipt
    audit(session, me, "asset." + operation + "." + outcome, item.id, details)
    session.commit()
    return describe(item)


@router.post("/assets/{asset_id}/enhance")
def enhance(asset_id: str, body: EnhanceRequest, request: Request, session: Store, me: Editor) -> dict:
    """增强 asset_id（str），附 EnhanceRequest、Request、Session 和 Actor，返回含处理状态的 dict，版本或租约冲突抛 HTTPException。"""
    item = get_asset(session, me, asset_id, request.state.request_id, body.version)
    return process(item, session, me, "enhancement", body.method, body.force)


@router.post("/assets/{asset_id}/sync")
def sync(asset_id: str, body: Revision, request: Request, session: Store, me: Staff) -> dict:
    """回流 asset_id（str），附 Revision、Request、Session 和 Actor，返回含回执状态的 dict，越权或版本冲突抛 HTTPException。"""
    item = get_asset(session, me, asset_id, request.state.request_id, body.version)
    return process(item, session, me, "sync")


def seed_frame(second: int) -> bytes:
    """从授权合成视频抽取 second（int 秒）作为封面，返回 PNG bytes，缺少样本或工具抛 HTTPException。"""
    from .asset_media import run_codec

    return run_codec(["ffmpeg", "-v", "error", "-ss", str(second), "-i", str(SAMPLES / "guide.mp4"),
                      "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"])


def seed(session: Session, shop_id: str) -> None:
    """向 Session 的 shop_id（str 店铺）幂等插入合成样本，不提交、无返回，缺失媒体或索引失败抛 OSError 或 HTTPException。"""
    if production():
        raise HTTPException(403, "生产环境禁止导入示例素材")
    me = Actor("synthetic-editor", "admin", shop_id, "合成素材运营")
    primary = shop_id == "shop-a"
    amount = "两份" if primary else "一份"
    common = {"product_id": "TRAVEL-01", "owner": "林岚", "maintainer": "陈舟",
              "category": "商品介绍", "tags": ["远行", "指南"]}
    entries = [
        ("guide-text-v1", f"远行服务包 · {amount}使用指南", f"远行服务包附有{amount}使用指南。",
         "远行服务包里有几份指南", None, "approved"),
        ("guide-image-v1", "远行服务包 · 指南介绍图", f"远行服务包的{amount}指南，查看手册封面与内容。",
         "能看看指南图片吗", "guide.png" if primary else 21, "approved"),
    ]
    if primary:
        entries.extend([
            ("travel-prep-v1", "行前准备 · 日期清单", "出发前把日期写在清单上。", "出发日期应该记在哪里", 26, "pending"),
            ("travel-list-v1", "资料整理 · 离线查看", "行程信息可以事先保存在手机上。", "怎样离线查看行程信息", 47, "pending"),
            ("travel-help-v1", "途中咨询 · 服务入口", "遇到疑问时联系工作人员。", "在哪里查找咨询入口", 87, "pending"),
            ("guide-video-v1", "远行服务包 · 使用指南讲解", "远行服务包附有两份使用指南。",
             "有几份指南，可以看讲解视频吗", "guide.mp4", "approved"),
        ])
    for external_id, title, description, question, file, status in entries:
        if find_source(session, shop_id, "synthetic", external_id):
            continue
        data = seed_frame(file) if isinstance(file, int) else (SAMPLES / file).read_bytes() if file else None
        fields = common | {"title": title, "description": description, "retrieval_text": question}
        item, created = register(session, me, "synthetic", external_id, fields, data)
        if not created:
            continue
        rows = [item]
        if item.kind == "video":
            rows = apply_split(session, me, item, Split.model_validate({"version": item.version, "segments": [
                {"start_sec": 20, "end_sec": 35, "title": "行前准备 · 填写清单", "retrieval_text": "视频中怎样登记出发日期和目的地"},
                {"start_sec": 125, "end_sec": 130, "title": title, "retrieval_text": question},
            ]}))
            first = editorial(rows[0]) | {"description": "翻开行前准备指南，记下日期、目的地和联系人。", "tags": ["行前准备"]}
            cas(session, me, rows[0], {**first, **index_values(first)})
        for row in rows:
            if status == "approved":
                cas(session, me, row, {"status": "approved", "reviewer": "合成审核员", "version": row.version + 1})
            audit(session, me, "asset.seed", row.id, {"version": row.version, "status": status})


@router.post("/assets/{asset_id}/segments/auto")
def auto_segments(asset_id: str, body: AutoSplit, request: Request, session: Store, me: Editor) -> dict:
    """用 asset_id（str）、AutoSplit、Request、Session 与 Actor 生成分段 dict，越权、时间异常、识别或冲突抛 HTTPException。"""
    item = get_asset(session, me, asset_id, request.state.request_id)
    if item.kind != "video":
        raise HTTPException(422, "只能对视频生成分段建议")
    if production() and item.source.casefold() == "synthetic":
        raise HTTPException(403, "生产环境禁止自动处理合成示例")
    if item.status == "retired" or item.version != body.version:
        raise HTTPException(409, "分段基准已改变，请刷新同源片段")
    original = item.source_id
    versions = [(row.id, row.version) for row in active_segments(session, me.shop_id, original)]
    if body.captions is not None:
        source = "captions"
        cues = read_captions(body.captions, item.duration_ms)
    else:
        source = asr_backend()
        if not RECOGNITION_SLOTS.acquire(blocking=False):
            raise HTTPException(429, "识别任务繁忙，请稍后重试")
        try:
            media = session.scalar(select(AssetSource.media).where(
                AssetSource.shop_id == me.shop_id, AssetSource.id == original))
            if not media:
                raise HTTPException(503, "净化后的原片已不可用，请检查媒体存储")
            # 推理期间释放数据库连接。重读全组版本，避免旧建议覆盖处理期间兄弟片段的人工修改。
            session.commit()
            cues = transcribe(media, 0, item.duration_ms)
        except OSError:
            raise HTTPException(503, "音频处理失败，请检查临时存储") from None
        finally:
            RECOGNITION_SLOTS.release()
    segments = suggestions(cues, body.target_sec)
    current = active_segments(session, me.shop_id, original)
    if versions != [(row.id, row.version) for row in current] or item.version != body.version:
        raise HTTPException(409, "生成建议期间素材已更改，请重新识别")
    rows = []
    if body.apply:
        rows = apply_split(session, me, item, Split(version=body.version, segments=segments), expected_versions=versions)
    audit(session, me, "asset.timeline", item.id,
          {"source": source, "count": len(segments), "apply": body.apply, "version": body.version})
    session.commit()
    return {"source": source, "segments": segments, "items": [describe(row) for row in rows], "version": body.version}


def rebuild_index(item: Asset, session: Session, me: Actor, force: bool = True) -> dict:
    """按 item（Asset）、Session、Actor 和 force（bool 强制）重算同一行索引，返回 dict，租约、配置或版本冲突抛 HTTPException。"""
    if production() and item.source.casefold() == "synthetic":
        raise HTTPException(403, "生产环境禁止重建合成示例索引")
    if item.lease_until > int(time.time()):
        raise HTTPException(409, "素材正在处理，请稍后重试")
    if not force and item.manual_question and item.model == embedding_model():
        return describe(item)
    fields = validate_fields(editorial(item))
    check_safe(item.enhanced_text)
    # 不修改人工内容、审核状态或既有回执。只在原版本未被编辑、未启动新任务时切换两列向量。
    session.commit()
    values = index_values(fields, item.enhanced_text)
    values.update(version=item.version + 1, lease_until=0, lease_token="")
    if item.enhancement_status == "running":
        values.update(enhancement_status="failed", enhancement_error="原增强租约已过期，请重试")
    if item.sync_status == "pending":
        values.update(sync_status="failed", sync_error="原回流租约已过期，请重试")
    cas(session, me, item, values, Asset.lease_until <= int(time.time()), Asset.lease_token == item.lease_token)
    audit(session, me, "asset.reindex", item.id, {"version": item.version, "model": item.model})
    session.commit()
    return describe(item)


@router.post("/assets/{asset_id}/reindex")
def reindex(asset_id: str, body: Revision, request: Request, session: Store, me: Editor) -> dict:
    """为 asset_id（str）指定的 Revision 重新生成向量，输入 Request、Session 和 Actor，返回 dict，越权或冲突抛 HTTPException。"""
    item = get_asset(session, me, asset_id, request.state.request_id, body.version)
    return rebuild_index(item, session, me)


@router.post("/assets/rescan")
def rescan(body: Rescan, request: Request, session: Store, me: Editor) -> dict:
    """按 Rescan、Request、Session 和 Actor 进行有界重扫，返回逐条结果 dict，整批越权或重复编号抛 HTTPException。"""
    if len(set(body.ids)) != len(body.ids):
        raise HTTPException(422, "同一批不能包含重复编号")
    versions = dict(session.execute(select(Asset.id, Asset.version).where(
        Asset.shop_id == me.shop_id, Asset.id.in_(body.ids), Asset.status != "retired")).all())
    if len(versions) != len(body.ids):
        # 在任何模型或写请求之前完成全批授权，不泄露究竟哪一个编号属于其他店铺。
        deny(session, me, "rescan", request.state.request_id)
    rows = []
    for identifier in body.ids:
        version = versions[identifier]
        try:
            item = get_asset(session, me, identifier, request.state.request_id, version)
            if body.method == "reindex":
                data = rebuild_index(item, session, me, body.force)
                error = ""
            else:
                data = process(item, session, me, "enhancement", body.method, body.force)
                error = data["enhancement_error"]
            version = data["version"]
        except HTTPException as failure:
            session.rollback()
            error = str(failure.detail)
        rows.append({"id": identifier, "version": version, "ok": not error, "error": error})
    audit(session, me, "asset.rescan", body.method,
          {"count": len(rows), "failed": sum(not row["ok"] for row in rows), "force": body.force})
    session.commit()
    return {"items": rows}
