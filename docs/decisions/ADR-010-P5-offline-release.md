# ADR-010：P5 离线发布闭环与残留阻塞

## 背景

M3 的 `verify_offline.sh` 只检查已安装依赖下的测试与构建，未覆盖依赖清单、启动制品、前端包体与真实 OTel 导出。P5 目标是把发布链路变成可审计的 fail-closed 流程。

## 决策

- 新增 `verify_runtime_artifacts()`：生产启动时校验 MANIFEST，禁止 `pending` / `registered_only` / `NONCOMPLIANT` 组件，并比对已 clone 项目 HEAD。
- `verify_offline.sh` 的禁公网扫描扩展到 `pyproject.toml`、`web/package.json`、`third_party/MANIFEST.yaml`。
- 生产配置增加 OTLP exporter SDK 前置检查，缺 SDK 时拒绝启动。
- 前端路由改为动态 `import()`，七个子页面拆为独立 chunk。
- Docker 基础镜像、vendor 缓存与真实 OTel Collector 后端因禁止联网无法本地构建，保持阻塞并登记。

## 备选

- 只保留现有脚本检查：无法证明生产启动制品可信，否决。
- 允许远程基础镜像：违反 PRD §5.3。
- 忽略 P4/P5 阻塞并宣称完整产品：属于伪完成，否决。

## 后果

- 可离线验证的发布链路已闭合：测试、M0–M3 评测、禁公网扫描、前端构建、MANIFEST 校验均通过。
- 完整上线仍需解除 P4/P5 制品阻塞：本地 clone、本地基础镜像、vendor 缓存、C++/Go/Rust 工具链和 OTel 后端。
