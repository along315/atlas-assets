# 多模态素材库

让运营把文字、图片、视频片段整理成可回答具体商品问题的资料。审核后的内容按商品、店铺和相似度检索，视频引用能直接跳到命中位置。

[查看实机操作视频 · 25.6 秒](docs/media/walkthrough.mp4)　[快速启动](docs/QUICKSTART.md)　[接口清单](docs/API.md)　[工程实现](docs/ENGINEERING.md)　[验收记录](docs/VERIFICATION.md)

![多模态素材库的操作工作台](docs/media/overview.png)

## 运行自己的实例

需要 Linux、Bash、Docker Engine 和 Compose 插件、Buildx、Python 3、OpenSSL、GNU coreutils 与 flock。使用能读取此私有仓库的 GitHub 账号。Docker 会构建前后端并准备 PostgreSQL，首次启用 CLI 时会下载本地模型。无需在宿主机安装 Node 或单独维护 PostgreSQL。

```bash
git clone https://github.com/along315/atlas-assets.git
cd atlas-assets
./scripts/atlas.sh up
./scripts/atlas.sh admin owner shop-a 管理员
./scripts/atlas.sh status
curl -fsS http://127.0.0.1:8618/health
```

打开 [本机工作台](http://127.0.0.1:8618/)，使用刚创建的账号和交互输入的口令登录。默认仅监听回环地址。远程部署需要 HTTPS 代理，按[正式部署与恢复](docs/QUICKSTART.md)初始化。

导入自有素材，填写商品、责任人、标签及可回答的问题。审核发布后在召回对比中查排名，再在投放预览中核对图片数量和视频片段。更换向量算法后按店铺重算索引。

[业务模型配置](docs/TEXT_MODEL.md) · [合成媒体](docs/samples/README.md)

## 复现视频中的案例

在另一份全新克隆的仓库目录里运行下面的命令。若本机已运行当前项目，先停止前一实例或在首次启动时加上 `--port 新端口`。样本只写入全新的本机验收库，不能导入已经创建管理员的实例。

```bash
./scripts/atlas.sh up --offline
./scripts/atlas.sh seed --prompt
./scripts/atlas.sh status
```

用 `admin-a` 和刚设置的样本口令登录。B 店账号为 `admin-b`，两店数据彼此隔离。录制使用合成数据和显式离线的模型配置。

1. 在「全部素材」按 TRAVEL-01 筛选，切到已发布视频，进入素材详情并按时间锚点播放。
2. 打开「召回对比」，提交「远行服务包有几份指南？可以看图和讲解视频吗？」，比较人工文本与增强索引的排名和余弦相似度。
3. 在「投放预览」提交相同问题，查看实际展示的素材，核对最多三张图、一条视频的限制。

录制不改动素材及发布状态，检索结果取自当前服务。

[打开或下载 MP4](docs/media/walkthrough.mp4) · [重跑浏览器场景](e2e/README.md)

![多模态素材库的案例结果](docs/media/result.png)

## 技术栈与调用链

| 层次 | 实现 |
|---|---|
| 浏览器 | React 19、TypeScript、Vite、Node.js 22 构建，依赖见 [package-lock.json](web/package-lock.json) |
| 应用 | Python 3.12、FastAPI、SQLAlchemy、psycopg、httpx、Argon2，会话与页面同源 |
| 数据 | PostgreSQL 17、pgvector，独立数据库与文件卷。SQLite 用于隔离回归 |
| 专项依赖 | pgvector 1024 维向量、HNSW 余弦索引、FFmpeg、Pillow、HTTP Range |
| 模型 | Ollama CLI 默认使用 `qwen2.5:3b`，也支持兼容 Chat Completions 的 AppKey |
| 发布 | Docker 多阶段构建、非 root 运行、Compose 健康检查、GitHub Actions |

```mermaid
flowchart LR
    A["素材导入与稳定片段"] --> B["人工审核、向量化和版本校验"] --> C["检索对比与时间点投放"]
    B --> D["本店业务记录与审计"]
```

部署文本模型可参与摘要和问题增强。嵌入、RapidOCR、视觉理解和语音转写都有独立配置。仅启用本地文字模型不会自动识别图片或转写音频。

模型参数存放在本机 `runtime.env`。使用 AppKey 时，先执行 `./scripts/atlas.sh init --mode appkey --model 模型名`，通过安全编辑器设置 `ATLAS_LLM_BASE_URL` 和 `ATLAS_LLM_APPKEY`，再执行 `./scripts/atlas.sh up`。已有实例直接编辑原配置。禁止提交密钥。详见[模型接入和失败语义](docs/MODELS.md)。

## 执行脚本

| 命令 | 作用 |
|---|---|
| `./scripts/atlas.sh config` | 校验配置，不输出完整密钥 |
| `./scripts/atlas.sh test` | 构建页面并在隔离容器中运行后端测试 |
| `./scripts/atlas.sh logs app` | 查看近期应用日志 |
| `./scripts/atlas.sh backup` | 短暂停止业务，备份数据库和文件卷 |
| `./scripts/atlas.sh restore 备份目录 restore-check` | 在新项目和空卷里恢复，不覆盖原实例 |
| `./scripts/atlas.sh down` | 停止本仓容器，保留数据卷 |

直接开发可先安装[系统依赖](docs/OPERATIONS.md)，再运行以下命令。前端构建结果由 FastAPI 托管。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
(cd web && npm ci && npm run build)
```

## 交付范围

切换向量模型前先备份。运行 python -m app.reindex --shop shop-a 查看数量，暂停相关写入再加 --apply。不同模型的向量不混查。生产需评估存储容量、重算窗口和长视频转码负载。

- [产品目标与权限](docs/PRODUCT.md) · [分项验收设计](docs/DELIVERY.md) · [前端版本说明](web/docs/features/README.md)
- [后端版本与建库](versions/f-261228-atlas-assets/update.md) · [OpenAPI 文件](docs/openapi.json) · [运维手册](docs/OPERATIONS.md)
- 可选关联仓库　[对话数据工坊](https://github.com/along315/atlas-conversations) · [工具运行时](https://github.com/along315/atlas-harness) · [智能商品顾问](https://github.com/along315/atlas-advisor) · [内容创作工作室](https://github.com/along315/atlas-studio) · [直播切片](https://github.com/along315/atlas-clips)
- 实现参考　[pgvector](https://github.com/pgvector/pgvector) · [RapidOCR](https://github.com/RapidAI/RapidOCR)。具体采用范围和取舍见[工程说明](docs/ENGINEERING.md)。
