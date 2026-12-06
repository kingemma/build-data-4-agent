# ADR-009：P4 本地真实组件阻塞

## 背景

P4 目标是让 vus、OpenCUA、VideoPipe、Graphiti 与基础设施服务进入真实端到端链路。但当前用户约束为“禁止联网 + 严格 PRD 栈”，且本机检查结果如下：

- 缺 `third_party/fastmcp`、`third_party/graphiti`、`third_party/VideoPipe`。
- 缺 `third_party/kafka`、`third_party/minio`、`third_party/qdrant`、`third_party/opentelemetry-collector`。
- `cv2`、`numpy`、`graphiti_core` 均未安装。
- OpenCUA `AgentNetTool` submodule 仍为 partial checkout。

## 决策

P4 不标记为完成。真实组件接入保持 fail-closed：

- 视频继续走离线夹具；`use_local_vus=True` 因缺 `cv2/numpy` 拒绝启动。
- CUA 只做 OpenCUA schema 校验；未过滤原始轨迹禁止进入 SFT。
- Graphiti 生产客户端缺 SDK 时不创建；P1 工厂已 fail-closed。
- Kafka/MinIO/Qdrant/OTel Collector 未本地构建时不进入生产装配。
- VideoPipe 在 Windows 环境无法构建 C++17 产物，登记环境阻塞。

## 备选

- 临时允许联网 clone：用户明确禁止，需重新授权。
- 用公网 pip/docker 镜像替代本地构建：违反 PRD §5.3。
- 用夹具冒充真实组件：属于伪完成，否决。

## 后果

完整产品交付被外部制品阻塞；解除阻塞需要：用户允许首次联网或预置本地 clone/vendor 缓存，并提供可构建 C++/Go/Rust 工具链与非 Windows 构建环境。
