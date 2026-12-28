"""素材、媒体内容与索引的租户隔离存储。"""

from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON, BigInteger, CheckConstraint, DateTime, ForeignKeyConstraint, Index,
    LargeBinary, String, Text, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .core import Base

Kind = Literal["text", "image", "video"]
Status = Literal["pending", "approved", "rejected", "withdrawn", "retired"]
DIMENSIONS = 1024


def uuid_text() -> str:
    """生成内部主键。参数无，返回 str 随机 UUID，无预期异常。"""
    return str(uuid4())


def utc_now() -> datetime:
    """取得审计时间。参数无，返回带时区的 UTC datetime，无预期异常。"""
    return datetime.now(timezone.utc)


class AssetSource(Base):
    """保存店铺内一次不可变的上传，多个片段只引用一份已净化的源文件。"""

    __tablename__ = "asset_sources"
    __table_args__ = (
        UniqueConstraint("shop_id", "source", "external_id", name="uq_asset_import"),
        UniqueConstraint("shop_id", "id", name="uq_asset_source_shop"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    shop_id: Mapped[str] = mapped_column(String(100))
    source: Mapped[str] = mapped_column(String(64))
    external_id: Mapped[str] = mapped_column(String(200))
    fingerprint: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(10))
    mime: Mapped[str] = mapped_column(String(40))
    duration_ms: Mapped[int] = mapped_column(default=0)
    size: Mapped[int]
    media: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    generation: Mapped[int] = mapped_column(default=1)


class Asset(Base):
    """统一管理三种模态的人工版本、增强结果、媒体片段、审核状态和可恢复的外部操作。"""

    __tablename__ = "rag_assets"
    __table_args__ = (
        ForeignKeyConstraint(["shop_id", "source_id"], ["asset_sources.shop_id", "asset_sources.id"]),
        UniqueConstraint("shop_id", "source_id", "generation", "start_ms", "end_ms", name="uq_asset_window"),
        CheckConstraint("kind IN ('text','image','video')", name="ck_asset_kind"),
        CheckConstraint("status IN ('pending','approved','rejected','withdrawn','retired')", name="ck_asset_state"),
        CheckConstraint("start_ms >= 0 AND end_ms >= start_ms AND end_ms <= duration_ms", name="ck_asset_bounds"),
        Index("ix_asset_scope", "shop_id", "product_id", "status", "kind"),
        Index("ix_asset_recent", "shop_id", "updated_at", "id"),
        # 只对可投放版本建近似索引，避免大量草稿挤占搜索候选。
        Index("ix_asset_cosine", "embedding", postgresql_using="hnsw",
              postgresql_ops={"embedding": "vector_cosine_ops"},
              postgresql_where=text("status = 'approved'")).ddl_if(dialect="postgresql"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_text)
    shop_id: Mapped[str] = mapped_column(String(100))
    source_id: Mapped[str] = mapped_column(String(36))
    generation: Mapped[int] = mapped_column(default=1)
    source: Mapped[str] = mapped_column(String(64))
    external_id: Mapped[str] = mapped_column(String(200))
    product_id: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    owner: Mapped[str] = mapped_column(String(100))
    maintainer: Mapped[str] = mapped_column(String(100))
    category: Mapped[str] = mapped_column(String(80))
    tags: Mapped[list[str]] = mapped_column(JSON)
    # 旧版该列仅含问题。增量迁移先分离人工输入，防止增强重跑时将旧机器段落当成人工资料。
    manual_question: Mapped[str | None] = mapped_column(Text)
    retrieval_text: Mapped[str] = mapped_column(Text)
    enhanced_text: Mapped[str] = mapped_column(Text, default="")
    enhancement_status: Mapped[str] = mapped_column(String(16), default="idle")
    enhancement_error: Mapped[str] = mapped_column(String(200), default="")
    enhancement_mode: Mapped[str] = mapped_column(String(100), default="")
    sync_status: Mapped[str] = mapped_column(String(16), default="idle")
    sync_error: Mapped[str] = mapped_column(String(200), default="")
    receipt: Mapped[str] = mapped_column(String(200), default="")
    lease_token: Mapped[str] = mapped_column(String(36), default="")
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    review_note: Mapped[str] = mapped_column(String(500), default="")
    reviewer: Mapped[str] = mapped_column(String(100), default="")
    version: Mapped[int] = mapped_column(default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    duration_ms: Mapped[int] = mapped_column(default=0)
    start_ms: Mapped[int] = mapped_column(default=0)
    end_ms: Mapped[int] = mapped_column(default=0)
    # 分段公开文件只包含该段的音画，禁止通过拖动进度条读取同源待审段。
    cut: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    media_size: Mapped[int] = mapped_column(default=0)
    mime: Mapped[str] = mapped_column(String(40), default="")
    model: Mapped[str] = mapped_column(String(150))
    # SQLite 用同维、同度量的精确检索供隔离测试。生产使用 pgvector 原生运算符。
    manual_embedding: Mapped[list[float]] = mapped_column(Vector(DIMENSIONS).with_variant(JSON(), "sqlite"), deferred=True)
    embedding: Mapped[list[float]] = mapped_column(Vector(DIMENSIONS).with_variant(JSON(), "sqlite"), deferred=True)


class AssetRevision(Base):
    """按店铺保留每个业务版本的审核依据，历史快照不含二进制、可下载地址和任务密钥。"""

    __tablename__ = "asset_revisions"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    asset_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128))
    contents: Mapped[dict] = mapped_column(JSON)
