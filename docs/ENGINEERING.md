# 多模态素材库后端工程说明

> 文中测试数量是各模块开发时的阶段记录。整仓构建、浏览器场景和补充专项测试见[版本验收记录](VERIFICATION.md)。

本仓独立实现商品素材的导入、人工审核、分段、检索、投放和回流。依据验收清单 P08-01 至 P08-05 及 E03、E05、E06，来源页为简历第 7 页的转述。租约、双向量、片段时间轴和离线算法是本项目的设计选择。

## 运行与首次复现

使用 Python 3.12、Pillow、pgvector Python 客户端、FFmpeg 和 FFprobe。FFmpeg 需提供 H.264、AAC 和 MP3 编码器。系统部署、Cookie、数据库初始化、代理认证和备份见 [运维手册](OPERATIONS.md)。素材仅取自 [合成样本目录](samples/README.md)。

在空的隔离目录使用以下命令。预先通过环境配置一次性 `ATLAS_SEED_PASSWORD`，最少 12 位。仅本机 HTTP 演示时关闭 Secure Cookie。已有正式账号的库禁止装入演示样本。

```bash
python -m pip install -r requirements-dev.txt
ffmpeg -version
ffprobe -version
export ATLAS_DATA_DIR="$PWD/runtime/assets-demo"
export ATLAS_SECURE_COOKIE=0
export ASSET_ENHANCE_MODE=local
unset ASSET_EMBEDDING_MODEL
python -m app.bootstrap --seed
python -m uvicorn app.main:app --host 127.0.0.1 --port 8618 --no-access-log
```

首次初始化创建两店账号和素材，由调用者提交整个事务。P08 的 `seed(session, shop_id)` 按来源判重，不覆盖人工修订或撤回。测试通过 `tests/conftest.py` 建立专用临时库，无需先启动 HTTP 服务。复现实验建议新建空的 `ATLAS_DATA_DIR`，不重用上一个演示库。

1. 使用 admin-a 登录。在商品 TRAVEL-01 下查看一条已发布文本、一张已发布图片、两段已发布视频、三张待审图片及一个失效原片记录。B 店使用独立的一份指南记录和片中单册画面。
2. 检索「里面有几份指南？能看看图和讲解视频吗？今天多少钱？」。候选有两个不同的视频 ID。投放只选 125 秒开始的指南数量片段。价格由调用方的定价服务提供，素材库不返回金额。
3. 撤回已发布图片。以访客身份重查并请求原来的媒体地址，图片应退出结果，旧链接返回 404。B 店记录保持原状。
4. 上传新的图片，保存标题、检索问题、商品和维护信息。待审阶段只有运营与审核人员可以预览。批准后先检索，再执行增强，查看同一问题的两组分数。修改人工信息后重新进入待审。
5. 在视频详情调整同源清单。重切后使用旧片段 URL 读取应失败。逐条批准新段，原片保留在受限存储中。回流到 P02 需配置同店服务凭据，P02 必须独立审核。

## 调用链与持久化

```mermaid
sequenceDiagram
  participant U as 运营或 P07、P09
  participant A as P08 素材库
  participant DB as 业务库
  participant R as 审核人员
  participant C as P06 顾问
  participant D as P02 对话工坊
  U->>A: 提交来源编号、商品、人工描述与文件
  A->>A: 认证、分块限量、校验、清理元数据、计算向量
  A->>DB: 同一事务保存来源、待审记录及版本快照
  R->>A: 批准当前版本
  A->>DB: 按店铺、主键、状态和版本更新
  C->>A: 按当前店铺查询商品并投放
  A->>DB: 限制授权范围，检索同模型空间
  A-->>C: 人工说明、素材编号与受权媒体路径
  C->>A: 代理 Range 读取
  A->>DB: 再检查归属、状态、版本及字节范围
  R->>A: 请求回流
  A->>DB: 领取有截止时间的处理租约
  A->>D: 发送已批准的人工说明与稳定来源版本
  D-->>A: 返回待审回执
  A->>DB: 核对版本与令牌后记录回执
```

| 存储 | 职责与约束 |
| --- | --- |
| `asset_sources` | `(shop_id,source,external_id)` 唯一。保存净化后的源文件、内容指纹、时长及当前分段代次。重放核对原导入参数与原文件字节，不受后来运营修改影响 |
| `rag_assets` | 三种模态共用。每个独立区间拥有 UUID。店铺、来源、代次、起点和终点构成唯一约束。保留两组向量、模型标识、状态、租约及切段产物，列表延迟加载大字段 |
| `asset_revisions` | 店铺、素材、版本为复合主键，版本变化时追加人工信息、实际模型、增强结果、审核意见和处理人。历史不发媒体地址 |
| `atlas_audit` | 记录审核、重切、任务、拒绝以及命中的素材 ID 和版本。检索记录含模型、维度、后端、耗时和请求 ID。回流成功记录下游回执。无查询正文、二进制、上游报错原文或模型凭据 |

新库由共用入口注册模型后创建。PostgreSQL 需预先启用 vector 扩展，建议使用 0.8.1 或更高版本以支持过滤后的迭代扫描。Compose 初始化在业务用户接管前启用扩展。已有旧版表的部署须先核对字段及约束，`create_all` 只补缺失表，不能自动完成既有表的结构变更。当前是首个表结构基线，未执行线上升级或历史回填。

### 权限与接口

所有路径以 `/api` 开头。身份取服务端 Cookie 或已配置的按店服务令牌。声明其他店铺会收到 403，读取不可见素材返回 404。审核与编辑竞争时过期版本返回 409。需要追查跨店请求时使用响应头 `X-Request-ID` 对照审核事件的 `detail.request_id`。

| 接口 | 输入和权限 | 结果 |
| --- | --- | --- |
| `GET /assets`、`GET /assets/{id}` | 运营、审核或管理员。列表支持 q、kind、status、product_id、limit、offset | 工作台字段含来源、负责人、维护人、分类与标签、检索文本、版本、审核及处理状态。全店 counts 与筛选后 total 分开 |
| `GET /assets/{id}/history` | 同上。before 为排他版本上界，limit 默认 20 | 按版本降序返回审核快照 |
| `POST /assets/import` | 运营、管理员，或绑定的上游服务。表单必填 product_id、title、description、source、external_id。可传 file、owner、maintainer、category、逗号分隔 tags、retrieval_text | 无文件为文本。相同来源同参数重放返回初始 ID，异参撞号 409。服务只得 id 与 duplicate |
| `PATCH /assets/{id}` | 运营、管理员。JSON 含 version 和改动的人工字段，tags 为数组 | 内容变化立即退出公开检索，清空旧任务结果并转待审 |
| `POST /assets/{id}/review` | 审核、管理员。version、action 和可选 note | approve、reject、withdraw。允许重新批准已撤回或驳回记录，retired 永久只读 |
| `GET/POST /assets/{id}/segments` | 读同工作台，写同运营。version 和完整 segments，单段含 start_sec、end_sec、title、retrieval_text | 同一清单重放复用旧 ID。修改清单整体生成新代次，按时间重叠最多的原片段继承维护人和人工说明，返回 items |
| `POST /assets/{id}/enhance`、`POST /assets/{id}/sync` | 均传 version。增强限运营、管理员，回流额外允许审核 | 读 enhancement_status/error 和 sync_status/error 判断外部操作结果。失败可重试 |
| `GET /search`、`GET /delivery` | 已登录用户。获准读取的服务可访问 search。q 必填，product_id 默认 TRAVEL-01，limit 为 1–100 | search 返回正分的审核候选。delivery 执行阈值和数量约束。无可信文字时消费方须展示 fallback |
| `GET /search/compare` | 管理角色，同检索参数 | before 按人工向量，after 按当前增强向量，使用同一查询向量 |
| `GET/HEAD /media/{id}`、`GET/HEAD /assets/{id}/preview` | 前者每次核实已发布状态，后者仅工作台角色可用 | 支持单区间、开放结尾及后缀 Range，超界 416。响应 private, no-store |

`ATLAS_SERVICES_JSON` 中 atlas-studio 或 P07 只能提交 source=P07 的图片，atlas-clips 或 P09 只能提交 source=P09 的视频。atlas-advisor、atlas-harness 及对应 P06、P04 只允许查候选与读取公开媒体。P06 通过 search 取候选，在顾问端执行对客投放限制。未知服务拒绝。浏览器访问 P06 时需要 P06 用本店服务凭据代理媒体，保留 Range、状态码、Content-Range、Content-Type 与时间锚点。禁止透传用户 Cookie 或把服务令牌交给浏览器。

### 审核、并发与恢复

- 人工信息可独立发布。审核、编辑、增强完成和失效都由数据库条件更新复核当前店铺、ID、版本和状态。回流、增强共用 300 秒租约，领取成功先提交再做外部工作。人工修改或撤回清除旧租约。结果回写还需匹配未过期的同一令牌。进程崩溃后工作台将到期任务显示为可重试。
- P02 请求只带 source=P08、external_id=素材 UUID、version、product_id、question 和人工 description 对应的 text。丢失回执时按相同三元组重新投递。下游接收的旧版本仍可由回执追溯。P08 撤回不会删除其他系统已收到的记录，P02 的再审核和撤销由其独立处理。
- 导入文件限 64 MiB，multipart 总量限 65 MiB，普通文本表单限 64 KiB。应用在读取正文前检查长度，每个数据块交给表单解析器前再计数。单进程同时处理两次上传，繁忙返回 429。反向代理也应设置 65 MiB 请求体上限、读取超时及并发限制，并关闭带查询串的访问日志。
- 图片按实际内容解码后移除 EXIF、文本块并重新编码。视频只保留选中音画轨，移除章节和容器元数据。时长上限 6 小时，4K 以内，单批最多 32 段。区间为毫秒精度的左闭右开，允许空档，禁止重叠。视频切段按精确起点重编码，首个有效画面为关键帧。前面只补一个 0 秒黑帧以维持绝对时间轴，拖动不能读取同源其他片段。P09 已裁好的文件按自身 0 秒起算。
- 重切先准备全部片段，产物合计最多 128 MiB。失败保持原清单，成功时同一事务增加来源代次、撤销旧片段并释放其衍生文件、插入待审新段。原始净化文件供之后重切，撤回后仍保留内部复核材料。当前没有自动到期销毁策略，也不具备远程收回客户已下载副本的能力。

## 检索与模型配置

生产字段 `embedding` 与 `manual_embedding` 均为 `vector(1024)`。当前向量建部分 HNSW 索引 `ix_asset_cosine`，使用 `vector_cosine_ops`，作用于 approved。按店、商品、模型、状态和模态分开取候选，避免图片挤掉文字。实际 SQL 按原始余弦距离升序和 LIMIT 查询，应用层转换成相似度。事务内开启 strict_order 和 ef_search=100。过滤后的近似检索可能少于请求条数，不放宽权限补齐。人工对照走精确计算。SQLite 使用相同向量的单位向量内积，按批扫描限定范围并保留各模态前 K。

投放按原始分数执行文字 ≥ 0.35、图片 ≥ 0.40、视频 ≥ 0.42。分数相同按稳定 ID 排序，按 ID 与版本去重。每次至多三图一视频，存在可信文字时为其保留名额。未命中可信文字时返回保守说明。检索不缓存媒体链接，展示和下载分开校验。

| 环境设置 | 行为 |
| --- | --- |
| 默认不填 ASSET_EMBEDDING_MODEL | 本地 atlas-zh-features-v2，以通用字词、同义概念、确定性分桶计算 1024 维向量。人工字段与可答问题分别归一化，以 0.6 与 0.4 合成。增强补充向量权重 0.7 |
| ASSET_EMBEDDING_MODEL、ASSET_EMBEDDING_REVISION | 两者一起设置，按固定模型及部署版本隔离，使用兼容 `/embeddings` 接口，指定 dimensions=1024。拒收维度异常、非有限数与全零向量 |
| ASSET_ENHANCE_MODE=shared | 默认按需增强，读取 ATLAS_LLM_MODE。cli（默认）或 appkey 只摘要人工文字，offline 走本地特征提取。导入、审核和本地召回不调用文本模型，详见[文字增强与索引维护](TEXT_MODEL.md) |
| ASSET_ENHANCE_MODE=local | 显式指定本地特征提取。图片计算实际尺寸、画幅和平均颜色，视频只补时间信息及人工摘要，文字抽取人工主题词。不会运行 OCR、视觉模型或语音识别 |
| ASSET_ENHANCE_MODE=connected | 图片由独立 RapidOCR 进程和 Qwen-VL 描述共同补充。视频只抽取当前段 16 kHz 单声道 64 kbps MP3，转写后过滤敏感句，再归纳摘要。单次 ASR 上限 40 分钟 |
| ASSET_AI_BASE_URL、ASSET_AI_API_KEY | 兼容接口的 HTTPS 根路径及受信凭据。图片用 ASSET_VL_MODEL，默认 qwen-vl-plus。摘要默认 ASSET_SUMMARY_PROVIDER=direct，ASSET_SUMMARY_MODEL 默认 qwen-plus |
| ASSET_ASR_BASE_URL、ASSET_ASR_API_KEY、ASSET_ASR_MODEL | 转写单独使用 HTTPS 端点和凭据。模型默认 whisper-1，接口为 `/audio/transcriptions` |
| ASSET_SUMMARY_PROVIDER=atlas | 已过滤的转写可交给共用 `app.llm.complete`，超时 40 秒。共用运行时处于 offline 时明确报错，不切换供应商 |

直连适配器连接超时 5 秒、读写超时 35 秒，禁用重定向和环境代理，解析结果上限 2 MiB。上游失败保留可用人工信息和最近一次成功索引。更换向量空间时，未迁移的旧模型行自动排除。可在维护窗口按店执行[离线重算](TEXT_MODEL.md#按店重算旧索引)。不停机的大批量切换需另行安排双写和在线索引迁移。

### 可选 OCR 环境

联网图片增强使用独立解释器。基础镜像只带离线运行依赖。以下是隔离安装与验证命令，部署方需预先准备同一版本配套的中文检测、方向分类、中文识别 ONNX 权重，并从受信制品登记取得各自 SHA-256。核对模型及字典许可后以只读方式挂载权重目录。运行进程没有自动安装、下载权重或变更供应商的逻辑。

```bash
python -m venv /opt/atlas-ocr
/opt/atlas-ocr/bin/python -m pip install rapidocr==3.10.1 onnxruntime==1.23.2
/opt/atlas-ocr/bin/python -m pip check
export ASSET_RAPIDOCR_PYTHON=/opt/atlas-ocr/bin/python
export ASSET_RAPIDOCR_MODELS=/opt/atlas-ocr/models
export ASSET_RAPIDOCR_SHA256="$(cat /run/config/atlas-ocr-digests.json)"
"$ASSET_RAPIDOCR_PYTHON" -I app/asset_ocr.py --check < docs/samples/guide.png
```

目录内固定为 det.onnx、cls.onnx、rec.onnx。摘要配置是 JSON 对象，键分别为 det、cls、rec，值为已核验的 64 位十六进制摘要。校验不通过时在加载模型前终止。检查命令需返回 ready 为 true 且有效文本行数大于零。正常子进程只接收图片字节、受限环境和权重配置，推理超时 50 秒，保留置信度至少 0.75 的文字。生产应为进程禁用出站网络。摘要与图片中的敏感内容仍需人工核对，规则过滤无法代替内容合规审核或授权审查。

## 实现参考及取舍

- 研读 [pgvector v0.8.1 的 hnswscan.c](https://github.com/pgvector/pgvector/blob/v0.8.1/src/hnswscan.c) 中 GetScanItems、ResumeScanItems 和 hnswgettuple。初始分层搜索与后续补扫受扫描量和内存限制，因此按模态取候选并启用事务级迭代扫描，保留租户谓词，单独验证实际计划。查询形态参考 [官方 README](https://github.com/pgvector/pgvector/blob/v0.8.1/README.md)，原项目遵循 [PostgreSQL License](https://github.com/pgvector/pgvector/blob/v0.8.1/LICENSE)。
- 研读 [RapidOCR 的 main.py](https://github.com/RapidAI/RapidOCR/blob/main/python/rapidocr/main.py) 与 [输出结构](https://github.com/RapidAI/RapidOCR/blob/main/python/rapidocr/utils/output.py)。原实现分阶段加载检测、分类和识别模型。独立进程隔离模型依赖和超时，直接读取 txts 与 scores，代价是每次推理存在冷启动。原项目采用 [Apache-2.0](https://github.com/RapidAI/RapidOCR/blob/main/LICENSE)，模型权重另核许可。
- 请求映射核对了 [百炼视觉理解](https://help.aliyun.com/zh/model-studio/vision)、[向量化接口](https://help.aliyun.com/zh/model-studio/embedding) 和 [音频转写接口](https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create)。本仓独立编写适配器，未复制上游实现，也未分发模型或录音。

## 验收记录

```bash
pytest -q -s tests/test_domain*.py tests/test_acceptance.py tests/test_access.py
```

| 编号 | 输入、代码入口与观察证据 | 验证边界 |
| --- | --- | --- |
| P08-01 | `asset_search.ranked_sql`、`retrieve`。测试 `test_seed_three_modalities_and_anchor` 同一问题查出三模态和两个片段，SQLite 计划为 `SEARCH rag_assets USING INDEX ix_asset_scope (shop_id=? AND product_id=? AND status=?)` | SQLite 实测及 PostgreSQL 方言 SQL 编译。真实 HNSW 计划待验证 |
| P08-02 | `asset_store.register`、`domain.edit/review/media_response`。测试 `test_ownership_revisions_and_privacy`、`test_version_history_is_immutable` 验证转待审、改绑、跨店、敏感元数据、不可回放的旧链接和历史快照 | 本地真实 HTTP 应用及临时数据库 |
| P08-03 | `asset_ai.enhance_content`、`domain.process`。测试 `test_domain_processing.py` 验证索引重算、超时、租约、延迟写回、回流重试、权重摘要校验和模型请求结构 | 本地算法实测。HTTP 模拟传输和 OCR 进程替身只验证契约，未执行真实 OCR、云端视觉、语音和模型推理 |
| P08-04 | `asset_store.apply_split`、`asset_media.transcode`。测试 `test_split_repeat_precision_and_rollback`、`test_resegment_removes_old_public_fragment` 验证毫秒时间、重放、转码失败、重切撤销和 Range | 本地 FFmpeg 实际编码与 FFprobe 数据包检查 |
| P08-05 | `asset_search.select_delivery`。测试 `test_inclusive_thresholds`、`test_modality_caps_and_fallback`、`test_image_replay_review_range_withdraw` 覆盖三个阈值上下和等值、数量、文字保留、撤回 | 当前后端实测，顾问端联调需分开记录 |

合成素材实际长 140 秒。根据字幕选取 [20,35) 行前清单与 [125,130) 指南数量说明。首帧 0 秒为黑帧，第二个画面包为 125.000 秒关键帧，容器时长约 130 秒。验收原句在本地 v2 特征空间的候选分数按降序为视频 125 秒 0.72695、图片 0.51893、视频 20 秒 0.46641、文字 0.42909。最终投放保留一文一图和 125 秒视频。

增强小样本固定三个问题「蓝色调横版图片」「红色调竖版图片」「绿色调方形图片」，每题对应一张独立合成图，K=1，人工基线与增强共用同一余弦空间。目标相似度依次由 0、0、0 变为 0.49559、0.49559、0.51788，Recall@1 从 0/3 到 3/3。基线均无正分候选。这里只验证图像属性确实进入索引，小样本不能外推到业务召回率或简历历史结果。

真实计划复验需显式提供专用的 `P08_TEST_POSTGRES_URL`，驱动为 postgresql+psycopg，库需有 vector 扩展和临时表权限。运行 `pytest -q -s tests/test_domain_postgres.py`，测试在同一连接的临时表合成 256 条样本，输出默认计划和单独标注的索引诊断计划，结束回滚。未配置时真实计划用例跳过。测试不会默认使用应用数据库连接。

2026-12-28 使用 Python 3.12.16 与 pytest 9.2.0 执行上述三组测试，53 项通过、1 项跳过，耗时 61.75 秒。唯一跳过项为未提供独立 PostgreSQL 连接的真实执行计划测试。另有 pytest-asyncio 默认事件循环作用域的配置弃用警告。覆盖导入中审计不可写时回滚来源、素材和快照，以及不同维护人的相邻区间重切后各自保留说明。
