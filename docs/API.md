# HTTP 接口索引

以下列表从应用路由生成。参数、请求结构和响应类型请导入 [OpenAPI 文档](openapi.json)。接口按会话授权，未登录返回 401，无操作权限时返回 403。浏览器修改请求须来自允许的来源，凭据不要放入 URL。

| 方法 | 路径 | 处理说明 |
|---|---|---|
| GET | `/health` | 无参数，检查数据库连通性后返回状态字典，数据库异常使探针失败 |
| POST | `/api/auth/login` | 校验 Login、Request 来源和 Session，给 Response 设置 Cookie，返回身份字典，失败抛 401 或 429 |
| POST | `/api/auth/logout` | 从 Request 读取令牌，在 Session 和 Response 同时撤销，返回状态字典，数据库异常回滚 |
| GET | `/api/auth/me` | 返回 Actor 身份字典，身份缺失由依赖抛 401 |
| GET | `/api/audit` | 按 Actor 店铺从 Session 分页读取审计，整数 limit 和 offset 限制范围，可选追踪串筛选；返回字典，越权或参数无效抛 HTTPException |
| GET | `/ready` | 接收 Request，仅返回包含 ready 布尔值的 JSONResponse，未就绪为 503，无预期异常 |
| GET | `/api/admin/readiness` | 按 Request 与已认证管理员 me（Actor）实时核验本店，返回字典，未登录或越权由依赖抛 HTTPException |
| GET | `/api/assets-capabilities` | 按 me（Actor 管理身份）查看识别和索引部署状态，返回 dict，不执行模型调用，越权由依赖抛 HTTPException |
| GET | `/api/assets` | 查询管理列表 |
| POST | `/api/assets/import` | 鉴权后限流读取 Request，使用 Session、Actor 返回素材 dict，超限抛 HTTPException 413，繁忙抛 429 |
| GET | `/api/assets/{asset_id}` | 读取 asset_id（str），参数还含 Request、Session、Actor，返回工作台 dict，越权或不存在抛 HTTPException |
| PATCH | `/api/assets/{asset_id}` | 更新 asset_id（str），参数为 Edit 人工字段、Request、Session、Actor，返回 dict，越权或版本过期抛 HTTPException |
| GET | `/api/assets/{asset_id}/history` | 读取 asset_id（str）的历史 |
| POST | `/api/assets/{asset_id}/review` | 审核 asset_id（str） |
| GET | `/api/assets/{asset_id}/segments` | 按 asset_id（str）、Request、Session、Actor 查询当前视频清单，返回 dict，非视频或越权抛 HTTPException |
| POST | `/api/assets/{asset_id}/segments` | 按 asset_id（str）、Split、Request、Session、Actor 原子重切，返回片段 dict，校验或并发失败抛 HTTPException |
| HEAD | `/api/media/{asset_id}` | 按 asset_id（str）、Request、Session 和 Actor 下载已批准媒体，返回 Response，越权或范围无效抛 HTTPException |
| GET | `/api/media/{asset_id}` | 按 asset_id（str）、Request、Session 和 Actor 下载已批准媒体，返回 Response，越权或范围无效抛 HTTPException |
| HEAD | `/api/assets/{asset_id}/preview` | 按 asset_id（str）、Request、Session 和运营 Actor 预览工作版本，返回 Response，越权或范围无效抛 HTTPException |
| GET | `/api/assets/{asset_id}/preview` | 按 asset_id（str）、Request、Session 和运营 Actor 预览工作版本，返回 Response，越权或范围无效抛 HTTPException |
| GET | `/api/search` | 检索全部已批准候选 |
| GET | `/api/delivery` | 按阈值投放 |
| GET | `/api/search/compare` | 比较人工与增强排序 |
| POST | `/api/assets/{asset_id}/enhance` | 增强 asset_id（str），附 EnhanceRequest、Request、Session 和 Actor，返回含处理状态的 dict，版本或租约冲突抛 HTTPException |
| POST | `/api/assets/{asset_id}/sync` | 回流 asset_id（str），附 Revision、Request、Session 和 Actor，返回含回执状态的 dict，越权或版本冲突抛 HTTPException |
| POST | `/api/assets/{asset_id}/segments/auto` | 用 asset_id（str）、AutoSplit、Request、Session 与 Actor 生成分段 dict，越权、时间异常、识别或冲突抛 HTTPException |
| POST | `/api/assets/{asset_id}/reindex` | 为 asset_id（str）指定的 Revision 重新生成向量，输入 Request、Session 和 Actor，返回 dict，越权或冲突抛 HTTPException |
| POST | `/api/assets/rescan` | 按 Rescan、Request、Session 和 Actor 进行有界重扫，返回逐条结果 dict，整批越权或重复编号抛 HTTPException |
