"""通过受控管理命令重算单店旧版素材索引，保留审核结果和媒体版本。"""
import argparse
from sqlalchemy import select
from .asset_ai import embedding_model, index_values
from .asset_models import Asset
from .asset_store import cas, editorial
from .core import Actor, SessionLocal, audit


def rebuild(shop: str, apply: bool = False) -> dict:
    """对 shop（str）按主键分批扫描，apply（bool）控制写入。返回统计字典，冲突、嵌入或数据库错误向上抛出，已完成的小事务可恢复。"""
    target = embedding_model()
    me = Actor("maintenance", "admin", shop, "索引维护")
    last, scanned, changed = "", 0, 0
    while True:
        with SessionLocal() as session:
            ids = session.scalars(select(Asset.id).where(
                Asset.id > last, Asset.shop_id == shop, Asset.model != target,
                Asset.status != "retired").order_by(Asset.id).limit(50)).all()
        if not ids:
            break
        for key in ids:
            scanned += 1
            last = key
            if not apply:
                continue
            with SessionLocal() as session:
                item = session.scalar(select(Asset).where(Asset.id == key, Asset.shop_id == shop))
                if item is None or item.model == target or item.status == "retired":
                    continue
                # 推理耗时期间可能有编辑或增强任务，最终写入同时校验旧索引、版本和更新时间，防止覆盖新内容。
                old = item.model
                fields = index_values(editorial(item), item.enhanced_text)
                cas(session, me, item, fields, Asset.model == old, Asset.updated_at == item.updated_at,
                    Asset.lease_token == "")
                audit(session, me, "asset.reindex", key, {"from": old, "to": target})
                session.commit()
                changed += 1
    return {"model": target, "candidates": scanned, "updated": changed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shop", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(rebuild(args.shop, args.apply))
