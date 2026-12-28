# P08 素材业务专项复审

## 第一轮 · 对照需求和已发布代码

比对原始材料中素材检索、识别与投放流程、验收索引及 P08-01 至 P08-05。仅复述功能范围，测试数据全部为合成内容。

| 验收项 | 已发布实现实查 | 需要补证或修复 |
| --- | --- | --- |
| 01 | `asset_search.candidates` 原先逐模态发三次查询，默认可进入特征分桶，表有两列 1024 维向量及 HNSW。 | 三模态共享一个查询快照，生产禁用离线分桶和示例来源，重建不同版本的索引。 |
| 02 | `asset_store.editorial` 有责任人等人工字段，原 `retrieval_text` 只存问题，拼接内容仅存在于内存中。 | 分离人工问题与拼接索引原文，验证更换商品、未知商品、未审和撤回，保留管理侧可见性。 |
| 03 | `asset_ai.enhance_content` 具备远端协议和独立 OCR 进程，共享摘要只接收人工文字，离线色调和时长均不产生识别结果。 | 补可复现的本机 OCR、真实语音识别、兼容推理服务、能力检查与失败重扫。实际模型与协议测试分开报告。 |
| 04 | `asset_store.apply_split` 已有原子换代、同源重复提交和区间授权，缺失语音时间轴自动建议。 | 补整片 ASR、带时标字幕导入、预演及确认，检验同源并发、绝对时间、片段回放和重新切段失效。 |
| 05 | `select_delivery` 已按原分数含等值比较并限制图、视频数量，缺少可信文字时有保守提示。 | 复验边界与快速撤回，检索和媒体读均复核当前发布状态。 |

在项目隔离目录安装识别依赖，先对仓内合成 PNG 运行 RapidOCR，实读到中英文标题与商品编号。此时尚未验证应用接口。未使用真实业务数据或付费端点。

## 第二轮 · 空库、人工和真实输入

在每个用例重建的空库中上传自制的蓝牙音箱说明、铭牌图片及合成讲解视频。先验证未审不可见，审核后按商品查询，人工重绑商品时旧地址立即失效。数据库的 `manual_question` 只存人工问题，`retrieval_text` 顺序拼接问题、标题、说明、分类、标签和可选的识别补充。责任人、维护人和商品编号用于管理或筛选，不进入模型请求。管理接口继续用 `retrieval_text` 表示可编辑的问题，`index_text` 用于查看实际拼接内容，公开响应和回流各自按白名单裁剪。

- 首批 `pytest -q tests/test_business_evolution.py` 的 12 个用例通过，包括不发布的字幕建议、两段真实裁切、毫秒锚点、撤销整片下载、失败及跨店拒绝。前一版测试 `pytest -q tests/test_domain*.py tests/test_acceptance.py` 在项目专用 PostgreSQL 16.2、pgvector 0.8.1 以及隔离 SQLite 下共 46 项通过，包含真实计划检查。该结果对应当轮改动，后文列明复跑范围。
- 已在授权的本机 Ollama 上直接请求 `POST /v1/embeddings`，发送 `bge-m3:latest`、单条中文合成问题和 `dimensions=1024`，实际回包模型名与 1024 维一致。仅这一请求成功不能证明排序质量。未使用远端付费模型。
- 针对原缺失的自动分段，`/api/assets/{id}/segments/auto` 可从标准字幕、Vosk 或支持时间戳的语音端点读取整片。建议阶段不建资产，确认后按原片绝对时间一次换代，旧编号不再有公开权限。重复应用同一有效清单复用当前片段，旧版本提交被拒绝。字幕建议是待审核的标题、问题，不能视为人工校正后的逐字稿。

## 第三轮 · 权限、异常与并发复查

- 强制服务身份只走已授权的读或导入路由。导入、发布、公开媒体、回流和检索对生产示例来源另设保护。生产无向量模型及固定版本时明确拒绝检索、导入和发布，管理页和紧急撤回保持可用。非生产缺少商品时只允许本店唯一的已审商品，多个候选须明确指定，任何显式商品都按原值过滤。
- 每条增强领取限时租约，写回同时比对店铺、版本、状态、令牌、到期时间。分段在 ASR 前后对照全组版本，最终原片代次和每个被替换片段都做条件更新。重建索引期间不持有数据库连接，撤回或编辑优先于晚到计算。批量重扫先用一条有界 ID 查询复核全批权限，再逐条独立提交，失败返回分项结果。
- 严格校验分段时标、键值类型、越界、重叠、最大段数。拒绝外网明文传输、回显凭据、空或错误维度向量、非有限值、模型名不符和整列常数。不同模型版本隔离检索。外部供应商对不同输入返回同一个非恒定向量的情况仍须用业务标注集监控。

### 可部署的模型配置

`GET /api/assets-capabilities` 只检查配置完整性，不调用模型。向量、OCR、视觉、语音、摘要可分开部署。系统默认共享增强只处理人工文字，选择 `ocr`、`vision`、`transcribe` 或 `ASSET_ENHANCE_MODE=connected` 才执行对应的识别。权重、环境与密钥均不提交仓库。

1. 真实向量可在应用所在主机或同一容器网络命名空间运行已部署的 Ollama。下例中的版本须替换为运维已验证的固定模型摘要或版本。生产切换版本后通过 `/api/assets/rescan` 分批重建旧向量，未重建的不同空间记录不会参与召回。主机上的回环地址在容器中不可直接复用。

   ```sh
   export ASSET_EMBEDDING_BASE_URL=http://127.0.0.1:11544/v1
   export ASSET_EMBEDDING_MODEL=bge-m3:latest
   export ASSET_EMBEDDING_REVISION="$DEPLOYED_MODEL_REVISION"
   ```

   远端可配支持 1024 维的 [text-embedding-v3](https://help.aliyun.com/zh/model-studio/embedding) 等服务。使用 `ASSET_EMBEDDING_BASE_URL` 和 `ASSET_EMBEDDING_API_KEY`。视觉和摘要分别用 `ASSET_VL_*`、`ASSET_SUMMARY_*` 的 `BASE_URL`、`API_KEY`、`MODEL` 三项，端点未设时这三种服务继承 `ASSET_AI_BASE_URL` 和 `ASSET_AI_API_KEY`。语音服务单独使用 `ASSET_ASR_*`。远端必须为认证 HTTPS，本机明文仅允许指定端口的 127.0.0.1 或 ::1。所有服务都不跟随跳转。只有配置的服务会收到操作需要的对应输入，部署方须事先确定素材外发授权。

2. 在业务解释器之外安装轻量识别进程。构建环境与应用应有相同系统 ABI。若容器使用只读 /models，请在相同镜像基线按最终路径准备解释器及模型，避免挂载宿主机不匹配的虚拟环境。

   ```sh
   python -m venv /models/recognition
   /models/recognition/bin/python -m pip install rapidocr-onnxruntime==1.4.4 onnxruntime==1.23.2 vosk==0.3.45
   export ASSET_RAPIDOCR_ENGINE=bundled
   export ASSET_RAPIDOCR_PYTHON=/models/recognition/bin/python
   "$ASSET_RAPIDOCR_PYTHON" -I app/asset_ocr.py --check < docs/samples/guide.png
   export ASSET_ASR_BACKEND=vosk
   export ASSET_VOSK_PYTHON=/models/recognition/bin/python
   export ASSET_VOSK_MODEL=/models/vosk-model-small-cn-0.22
   ```

   [RapidOCR 发行包](https://pypi.org/project/rapidocr-onnxruntime/1.4.4/) 随包提供三组 ONNX 模型，子进程核对每个文件摘要，低于 0.75 的行不入索引。另支持 ENGINE 为 custom 的自管权重部署，详见 ENGINEERING.md。[Vosk 中文小模型](https://alphacephei.com/vosk/models) 采用 Apache-2.0，解压前核对本轮使用的 zip 摘要 `3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba`。研读 [Vosk 官方识别样例源码](https://github.com/alphacep/vosk-api/blob/master/python/example/test_simple.py) 及 [Apache-2.0 许可](https://github.com/alphacep/vosk-api/blob/master/COPYING)。本实现独立抽取 16 kHz 单声道采样，通过带词时间的语句首尾计算窗口偏移，流结束时排空残余语句。进程仅继承固定线程配置、程序路径和指定权重，不继承服务凭据。

3. 外部语音采用 [音频转写协议](https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create)，自动分段要求服务支持 verbose_json 和 segments，普通转写只需要 text。摘要默认走直接接口，亦可用 `ASSET_SUMMARY_PROVIDER=atlas` 复用共享文本运行时。视觉采用 [Qwen-VL 多模态协议](https://help.aliyun.com/zh/model-studio/vision)，发送净化后的 PNG。不会把本地文件路径或原始对象地址发到浏览器。

## 第四轮 · 专项测试复验

- 实际 OCR 首轮已读出铭牌，但将相邻英文词合成了一个词，原查询含空格，离线搜索返回空。修正分词逻辑，保留单词及去空格短语，离线模型标识升为 `atlas-zh-features-v3`，原断言不变再次执行。识别得到 `BLUESOUND`，`BLUE SOUND` 增强前无结果，增强后目标排首位，分数约 0.2031，仍低于图片自动投放阈值，不能作为生产命中承诺。已有开发库需重建旧版离线索引。
- 初次整片本机语音在资源紧张时触发固定 160 秒超时，修复为最长 180 秒一窗、按窗长设置有上限的等待时间，并按视频长度预留处理租约。对同一完整合成视频保留原时间轴与条数断言重跑。
- 第三轮综合执行发现一个测试口径错误。上传回执比详情多一个 `duplicate`，现先单独断言导入无重放，再比较失败前后两次完整的详情响应。该轮 PostgreSQL 实表升级两遍、回退与三模态单条查询均通过。
- 本机 Qwen3-VL 首次加载内存不足，缩短上下文后加载成功，但完整合成图的直接请求超过 120 秒，未收到有效描述。按主会话资源限制已停用本仓模型进程，不重开大模型。视觉响应映射、拒绝上游错误、敏感句过滤与语音摘要协议由隔离传输测试验证，尚未完成真实视觉输出或付费供应商验收。
- 修复后执行 `pytest -q -s tests/test_business_evolution.py tests/test_domain_processing.py::test_external_contracts tests/test_domain_postgres.py`，设置项目专用 `P08_TEST_POSTGRES_URL`、`P08_TEST_RECOGNITION_PYTHON` 和 `P08_TEST_VOSK_MODEL`。27 项通过，2 项按资源限制跳过，耗时 120.65 秒。Vosk 从完整合成语音实际生成五个区间，依次为 0.454–28.53、30.09–58.95、60.12–89.28、90.6–118.98、120–139.14 秒。核验的是时序、非空识别与预演无写入，未测真实说话人识别准确率。小样本默认计划为顺扫排序，禁顺扫和显式排序的诊断计划命中 `ix_asset_cosine`，两者均有记录。

## 第五轮 · 复读修改与负例验证

复查旧导入指纹与回流字段。导入指纹仍仅包含原人工资料和文件，重复提交不会用增强结果替换人工问题。检索、重建与管理详情区分本地特征和服务模型，模型失败不改原索引。补充多商品情况下省略或重复 product_id 的拒绝路径、零命中商品、同批增强重放和强制重扫用例。保留原有阈值与数量断言，不对分数四舍五入后放行。

第五轮针对多商品选择、生产断配置撤回、晚到重建、错误向量、三种阈值上下与等值、数量上限、三模态锚点和增强前后排序执行 10 个用例，全部通过，耗时 18.40 秒。对业务模块与专项测试做 AST 文档字符串检查，共 131 个类和函数，未发现缺失。各轮选集存在重叠，不将通过次数相加作为独立测试总数。

- 升级脚本为 `versions/f-261228-atlas-assets/upgrade-business.sql`。维护窗口停写并备份，运行脚本后复查人工问题与各模态记录，再启用新服务。回退恢复人工检索字段并移除新增列。自动测试在 PostgreSQL 专用临时表中两次应用脚本，回退后比较旧记录所有字段，包含审核状态、版本和二进制内容。已发布的大表应另在预发布副本核对维护窗口与锁等待。
- 最终未验证的实机用例是 `test_real_embedding_retrieval_and_revision` 与 `test_live_vision_and_ocr`，仅在资源足够且分别显式设置 `P08_TEST_EMBEDDING=1` 和 `P08_TEST_VISION=1` 时使用回环模型。前者限定 11544 端口的 BGE，后者限定 11888 端口的 Qwen3-VL 及上述 OCR 解释器。模型配置完整只意味着可发起请求，不能证明模型已加载。
- 自动识别与批处理为有界的同步调用。长视频多窗推理、单进程并发上限、模型服务超时与反向代理等待时间需在目标硬件上联合验证。人工字幕、审核撤回和失败重扫均可独立使用。识别错误或无字幕区间仍需审核人员复核。
