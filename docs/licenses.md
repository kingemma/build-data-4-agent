# 第三方许可证汇总

由 `third_party/MANIFEST.yaml` 汇总，上线前逐一复核。

| 组件 | 许可证 | 状态 |
|---|---|---|
| video-understanding-skill (vus) | MIT | 本地 clone；SenseVoice 权重为 FunASR 模型许可，需单独核对 |
| OpenCUA | MIT | 本地 clone；AgentNetTool submodule 部分检出 |
| FastMCP (mcp) | MIT | 公网 pip 安装，待本地 clone |
| Graphiti | Apache-2.0 | 公网 pip extra，待本地 clone |
| VideoPipe | Apache-2.0 | 仅登记，未编译 |
| mcp-toolbox | Apache-2.0 | 待 clone |
| airbyte | MIT（连接器各异） | 待 clone，需逐连接器核对 |
| kafka | Apache-2.0 | 待 clone |
| minio | AGPL-3.0 | 待 clone，商用需评估 |
| qdrant | Apache-2.0 | 待 clone |
| opentelemetry-collector | Apache-2.0 | 待 clone |
| ScaleCUA | Apache-2.0 | 待 clone |

> PRD §12 R1/R2 尚未完成：Airbyte 连接器 LICENSE 与 SenseVoice 权重许可必须在商用前确认。
