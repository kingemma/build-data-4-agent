# ADR-003: M2 视频与 CUA 压缩走本地 clone + 离线可验收双轨

- 状态：已采纳（M2）
- 日期：2026-12-04

## 背景

PRD §2 要求视频与 CUA 走"集成 + 改造"（vus / OpenCUA），
§5.3 进一步要求所有开源组件本地 clone、固定 commit、禁止公网 pip / docker pull，
§7.2/§7.3 给出压缩目标，§11 M2 要求三项 DoD 可验证。

官方核实：VideoPipe 是 C++17 框架且无 Python SDK，当前 Windows 环境无法完成
Ubuntu/GStreamer/OpenCV 编译；vus 是 Python 包 `vus`，三层压缩与 640px/3×3/token
估算齐全，但运行依赖 opencv-python 下载超时未装；OpenCUA 主仓含
`data/data-process/` DataProcessor，`tool/` 是 AgentNetTool submodule。

## 决策

1. 按 §5.3 实际 clone `video-understanding-skill` 与 `OpenCUA` 到 `third_party/`，
   固定 commit 登记于 `MANIFEST.yaml`；AgentNetTool submodule 因网络 EOF 只做
   部分检出，记录 commit 并注明未用于 M2。VideoPipe 只登记不调用。
2. vus 以 `uv pip install -e ./third_party/video-understanding-skill --no-deps`
   本地安装；缺 cv2 时 `VideoCompressor(use_local_vus=True)` 抛业务异常 fail-closed，
   不静默回退公网。默认验收走离线帧夹具，输出契约与真实 vus 路径一致。
3. OpenCUA 主仓无 `pyproject.toml`，不强行造包；通过 `sys.path` 引入
   `data/data-process/src`，复用其 `Trajectory` / `GUIAction` schema 做校验。
   `use_local_opencua=True` 时走真实 schema，默认走离线夹具。
4. 实现 §7.4 异步 `Compressor` 协议；视频压缩器输出 ≤30 代表帧、时间轴字幕、
   运动段与 token 估算；CUA 压缩器实现动作归约、状态-动作匹配与版本化过滤策略。
5. `describe_video` / `replay_trajectory` 从 M1 的"不可用"改为真实实现，
   仍走同一身份 → scope → OTel span → provenance → 审计链路。

## 备选

- 公网 pip 安装 vus / OpenCUA：违反 §5.3。
- 在 Windows 上编译 VideoPipe：官方依赖链不满足，且 M2 DoD 不要求直播管线。
- 只返回 M1 的 `CAPABILITY_UNAVAILABLE`：不满足 M2 DoD。
- 把原始轨迹直接用于 SFT：PRD §7.3 明确禁止。

## 后果

- 正面：M2 三项 DoD 在无 GPU / 无模型权重环境可重复验证；本地组件 commit 可审计。
- 负面：视频与 CUA 的主路径仍是离线夹具，真实 vus / OpenCUA 只验证了导入与 schema。
- 风险：AgentNetTool submodule 未完整检出；VideoPipe 未构建；
  vus 运行依赖未装；§5.3 启动制品校验与 §5.1 Retryable 降级仍未实现。
