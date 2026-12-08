---
name: workflow-architecture
description: Flux / SDXL / Wan / LTX 等主流架构的标准 ComfyUI 节点拓扑与参数规范
scope: comfyui
---

# 主流生图/生视频架构搭建规范

搭建或改造主流模型工作流时，先用 `search_nodes` 和 `list_models` 确认本地可用节点与模型，再遵循对应架构要点：

## 1. Flux 系列（Dev / Schnell / Kontext）
- **模型加载**：区分单文件 Checkpoint（`CheckpointLoaderSimple`）与分体式（`UNETLoader` / `DiffusionModelLoader` + `DualCLIPLoader`[t5xxl + clip_l] + `VAELoader`）。
- **引导参数**：优先使用 `FluxGuidance`（Dev 常用 `3.5`），`KSampler` / `SamplerCustomAdvanced` 中 CFG 通常设 `1.0`；`Schnell` 步数 `4~8`，`Dev` 步数 `20~28`。
- **分辨率**：宽、高尽量为 16 的倍数（推荐 `1024x1024`、`896x1152`、`1152x896`）。

## 2. SDXL 系列
- 常用分辨率 `1024x1024` 或等面积比例（如 `832x1216`、`1216x832`）；CFG `5~7.5`，步数 `20~30`，常用 `euler` / `dpmpp_2m` + `karras` / `normal`。

## 3. 视频模型（Wan / LTX / HunyuanVideo 等）
- 务必先调用 `get_node_info` 确认对应 Video 节点对帧数（通常为 `4k+1`，如 `49`、`81`）、分辨率（通常为 16 或 32 的倍数）和 VAE/CLIP 的要求。
- 避免盲目拉高帧数和分辨率导致显存溢出（OOM）；若用户未指定尺寸，优先采用保守可跑通的默认分辨率与帧数并告知用户。
