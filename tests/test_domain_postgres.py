"""验证 pgvector SQL 和按需运行的真实 PostgreSQL 临时表查询计划。"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex, CreateTable

from app.asset_ai import LOCAL_MODEL, local_vector
from app.asset_models import Asset, AssetSource
from app.asset_search import ranked_sql, retrieve
from app.core import Actor


def test_pgvector_query_compilation() -> None:
    """离线核对 PostgreSQL DDL、过滤列和检索操作符，无参数、无返回，失败时抛 AssertionError。"""
    dialect = postgresql.dialect()
    table_sql = str(CreateTable(Asset.__table__).compile(dialect=dialect))
    hnsw = next(index for index in Asset.__table__.indexes if index.name == "ix_asset_cosine")
    index_sql = str(CreateIndex(hnsw).compile(dialect=dialect))
    assert table_sql.count("VECTOR(1024)") == 2
    assert "USING hnsw (embedding vector_cosine_ops)" in index_sql and "WHERE status = 'approved'" in index_sql
    query = ranked_sql("shop-a", "TRAVEL-01", LOCAL_MODEL, "image", local_vector("指南"), 32, False)
    rendered = str(query.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
    for scope in ("shop_id = 'shop-a'", "product_id = 'TRAVEL-01'", "status = 'approved'", "kind = 'image'",
                  f"model = '{LOCAL_MODEL}'", "ORDER BY rag_assets.embedding <=>", "LIMIT 32"):
        assert scope in rendered
    assert "asset_sources.media" not in rendered and "rag_assets.cut" not in rendered


@pytest.mark.skipif(not os.getenv("P08_TEST_POSTGRES_URL"), reason="未指定独立的 pgvector 测试库")
def test_real_pgvector_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 pytest.MonkeyPatch 固定离线向量，在显式测试库临时表执行 EXPLAIN，无返回，失败抛数据库异常或 AssertionError。"""
    monkeypatch.delenv("ASSET_EMBEDDING_MODEL", raising=False)
    engine = create_engine(os.environ["P08_TEST_POSTGRES_URL"])
    assert engine.dialect.name == "postgresql"
    me = Actor("audit-probe", "admin", "shop-a", "合成检索验证")
    vector = local_vector("远行使用指南")
    try:
        with engine.connect() as connection:
            # 仅创建连接可见的临时表，测试结束回滚，既有持久表与登录身份均不参与。
            connection.execute(text("SET LOCAL search_path TO pg_temp, public"))
            version = connection.scalar(text("SELECT extversion FROM pg_extension WHERE extname='vector'"))
            assert version and tuple(map(int, version.split(".")[:2])) >= (0, 8)
            for table in (AssetSource.__table__, Asset.__table__):
                ddl = str(CreateTable(table).compile(dialect=engine.dialect))
                connection.exec_driver_sql(ddl.replace("CREATE TABLE ", "CREATE TEMPORARY TABLE ", 1))
                for index in table.indexes:
                    connection.execute(CreateIndex(index))
            with Session(bind=connection) as session:
                for shop in ("shop-a", "shop-b"):
                    source = AssetSource(id=shop, shop_id=shop, source="synthetic", external_id="guide",
                                         fingerprint="a" * 64, kind="video", mime="video/mp4", duration_ms=150000,
                                         size=0, media=b"")
                    session.add(source)
                    session.flush()
                    # 同店混入待审和其他商品，同一向量刻意施加过滤压力。
                    for i in range(128):
                        session.add(Asset(
                            shop_id=shop, source_id=shop, source="synthetic", external_id="guide",
                            product_id="TRAVEL-01" if i % 4 else "OTHER", status="approved" if i % 5 else "pending",
                            kind="video", title="远行使用指南", description="指南说明", owner="合成人员",
                            maintainer="合成人员", category="说明", tags=[], retrieval_text="远行使用指南",
                            duration_ms=150000, start_ms=i * 1000, end_ms=(i + 1) * 1000, model=LOCAL_MODEL,
                            manual_embedding=vector, embedding=vector,
                        ))
                session.flush()
                session.execute(text("ANALYZE pg_temp.rag_assets"))
                answer = retrieve(session, me, "TRAVEL-01", vector, 5, False)
                assert len(answer["items"]) == 5
                for hit in answer["items"]:
                    asset = session.get(Asset, hit["id"])
                    assert (asset.shop_id, asset.product_id, asset.status) == ("shop-a", "TRAVEL-01", "approved")
                    assert hit["score"] == pytest.approx(1, abs=1e-6)
                statement = ranked_sql("shop-a", "TRAVEL-01", LOCAL_MODEL, "video", vector, 32, False)
                sql = str(statement.compile(dialect=engine.dialect, compile_kwargs={"literal_binds": True}))
                plan_sql = "EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) " + sql
                print("默认计划", list(connection.exec_driver_sql(plan_sql).scalars()))
                # 小样本优化器可能选择精确顺扫。另行标明诊断计划以验证近似索引确实可用。
                session.execute(text("SET LOCAL enable_seqscan = off"))
                session.execute(text("SET LOCAL enable_sort = off"))
                plan = list(connection.exec_driver_sql(plan_sql).scalars())
                print("禁止顺扫和显式排序的诊断计划", plan)
                assert any("ix_asset_cosine" in line for line in plan)
            connection.rollback()
    finally:
        engine.dispose()
