# f-261228-atlas-assets · 多模态素材库

让运营把文字、图片、视频片段整理成可回答具体商品问题的资料。审核后的内容按商品、店铺和相似度检索，视频引用能直接跳到命中位置。

## 首次部署

使用 [Compose 脚本](../../docs/QUICKSTART.md) 时空库可自动建表。需要分离建表权限的正式环境可先由数据库管理员准备独立 PostgreSQL 17、vector 扩展和应用角色。再由目标表所有者在空库执行下列 SQL 文件。命令通过本机 libpq 的 PGHOST、PGDATABASE、PGUSER 和受限凭据文件选择目标。

```bash
psql -X -v ON_ERROR_STOP=1 -f versions/f-261228-atlas-assets/ddl.sql
python -m app.schema_check
```

运行检查前将 `DATABASE_URL` 设置为同一数据库的 SQLAlchemy 连接地址。核对成功后设置 `ATLAS_BOOTSTRAP_SCHEMA=0`。SQL 文件与自动建表二选一。脚本以事务执行，遇到已存在的表会停止，不能用于覆盖旧库。应用首次启动时第三方组件可另行维护自身的检查点结构。

## 业务初始化与升级

生产检索需配置向量模型。支持 OCR、视觉描述、基于转写或字幕的分段建议、逐条重扫和向量版本核对。人工说明与机器补充分别保存。投用前根据素材授权安装模型，验证检索质量、撤回传播、容量和媒体处理时延。

从 `8671684e61` 更新时，先在隔离副本执行 `./scripts/verify-release.sh upgrade`。具体见[数据迁移与回退](../../docs/UPGRADE.md)。更新后需重新登录。首次运行自己的商品请按 [README](../../README.md) 操作，合成样本只允许独立演练空库。

[接口结构](../../docs/API.md) · [业务复核](../../docs/BUSINESS_REVIEW.md) · [页面复核](../../docs/FRONTEND_REVIEW.md) · [实测与限制](../../docs/VERIFICATION.md)
