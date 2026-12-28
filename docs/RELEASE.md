# 多模态素材库五轮复审与复验

## 本轮变更

**素材增强与重建索引**　生产检索需配置向量模型。支持 OCR、视觉描述、基于转写或字幕的分段建议、逐条重扫和向量版本核对。人工说明与机器补充分别保存。

专项复验包含本机 RapidOCR、Vosk、BGE、Qwen3-VL 和真实 PostgreSQL 多模态版本快照。视觉推理用 CPU 延长测试时限，慢机器需按实测耗时设置 ASSET_VL_TIMEOUT_SECONDS。查询计划检查区分默认计划和禁用顺序扫描后的诊断计划。

## 核对方法

| 轮次 | 复核内容 | 入口 |
|---|---|---|
| 1 | 逐条核对需求、已实现路径、前置条件和明确限制 | [产品目标](PRODUCT.md) · [业务复核](BUSINESS_REVIEW.md) |
| 2 | 分开验证新店资料与样例数据，检查页面和实际接口 | [前端复核](FRONTEND_REVIEW.md) · [操作记录](VERIFICATION.md) |
| 3 | 校验店铺权限、异常处理、服务依赖与错误状态 | [部署复核](DEPLOYMENT_REVIEW.md) · [就绪条件](READINESS.md) |
| 4 | 隔离容器安装及从上一版本数据库升级，验证回退前提 | [升级手册](UPGRADE.md) · [验收程序](../acceptance/verify_release.py) |
| 5 | 重跑仓内测试、前端构建与浏览器流程，核对截图和版本 | [回归记录](VERIFICATION.md) · [录制流程](../e2e/case.py) |

## 本地复验结果

- Python 3.12 常规测试通过 168 项，另有 12 项需要显式开启环境或模型。常规计数不含这些专项。Node.js 22 通过 TypeScript 检查和 Vite 生产构建。
- 两次独立容器检查分别以新库和上版库启动，检查正式模式、空店业务和账号隔离。检查脚本使用临时 PostgreSQL 17 数据库，不连接部署数据库。升级复测需要完整 Git 历史。
- 使用本机 HTTPS、全新库和首个管理员，经 Chrome 登录、读取管理诊断、检查 390 像素窄屏、退出会话。[空店实拍](media/production.png)与[合成案例录屏](media/walkthrough.mp4)来自不同实例。
- **空店就绪结果**　未配置生产向量服务，embedding 检查失败，按预期拒绝流量。

从仓库根目录执行下列命令。需要可用的 Docker Engine、Buildx、Bash、OpenSSL 与镜像源。先检查环境资源，重复执行会重新构建镜像和创建临时数据库。

```bash
./scripts/verify-release.sh fresh
./scripts/verify-release.sh upgrade
```

[模型配置](MODELS.md)提供 CLI 与 AppKey 的接入方式。[快速启动](QUICKSTART.md)说明端口、账号和运行脚本。[接口明细](API.md)用于核对输入输出。

## 部署边界

投用前根据素材授权安装模型，验证检索质量、撤回传播、容量和媒体处理时延。 本次仅使用隔离环境、合成数据和授权的本机模型。上线前应在目标环境验证受信任证书、访问控制、备份还原、模型授权和真实并发容量。
