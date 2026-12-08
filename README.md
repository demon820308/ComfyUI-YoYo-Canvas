# ComfyUI-YoYo-Canvas

![ComfyUI YoYo Canvas](./assets/yoyo-canvas-hero.jpg)

> **Dual-Canvas Creation for ComfyUI — Native Node Workflows × Infinite Visual Canvas × Built-in AI Agent**  
> **Pure Local · Native Integration · Fully Customizable**

**ComfyUI-YoYo-Canvas** is a pure local, zero-cloud infinite visual canvas plugin that runs directly in-process inside ComfyUI (no Bun runtime, no cloud bridge, no external tunneling). Click **「YoYo画布」** on the ComfyUI top bar to pull down the infinite canvas anytime, seamlessly combining ComfyUI's node graph with visual media organization and an AI creation assistant.

## Core Features

1. **Dual-Canvas Creation (ComfyUI Native + YoYo Infinite Canvas)**
   - Pull-down infinite visual canvas (`/yoyo_canvas_lite/`) integrated right into the ComfyUI top bar.
   - Freely organize images, videos, audio, text, masks, workflow nodes, and media tool nodes on one visual board.

2. **Built-in YoYo Agent (LLM + Skills)**
   - Built-in AI assistant supporting OpenAI and Anthropic compatible models (no separate plugin required).
   - Understands canvas context, references nodes via `@`, invokes Skills via `/`, and assists with workflow analysis, prompt engineering, and storyboard/pipeline execution.

3. **ComfyUI Workflow Bidirectional Sync**
   - Automatically scans local ComfyUI workflows, supports JSON import, and syncs bidirectionally with the active ComfyUI editor.
   - Automatically detects inputs/outputs and binds upstream canvas nodes (images, text, videos, audio, masks, video-relay), landing generated results directly back on the canvas.

4. **Local FFmpeg / Pillow Media Tools**
   - Image crop, grid split, Lanczos/bilinear/nearest upscale, and lossless mask drawing.
   - Video frame extraction (first/last/contact-sheet), audio extraction, video-audio composition, multi-video merge, and video-relay preprocessing.

5. **Fully Customizable & Extensible**
   - **Workflows & Nodes**: Plug in any standard ComfyUI workflow or customize explicit ports with `YoYoLiteInput*` / `YoYoLiteOutput` marker nodes.
   - **Agent Skills**: Extend and customize AI capabilities under `local_agent/skills/` (comes with `canvas-pipeline`, `prompt-reverse`, `storyboard`, `fix-workflow`, `workflow-architecture`, etc.).
   - **Project Packages**: Bidirectional `.yoyo-canvas.zip` import/export compatibility, plus full route/data/UI/node-class isolation.

## Installation (Comfy Registry / ComfyUI-Manager)

- **Comfy CLI**: `comfy node install comfyui-yoyo-canvas`
- **ComfyUI-Manager**: Search for **`ComfyUI YoYo Canvas`** and install (YoYo Agent with OpenAI/Anthropic LLM & Skills is built in—no separate plugin required).

---

# 中文说明

**纯本地、零云端依赖的双画布 ComfyUI 插件** —— 在 ComfyUI 进程内原生运行（无需 Bun 运行时，不含云端桥接、外部端口或隧道服务）。点击 ComfyUI 顶栏 **「YoYo画布」** 按钮即可随时下拉/收起无限视觉画布，兼顾 ComfyUI 原生节点工作流与可视化画布创作。

## 核心功能

1. **ComfyUI 原生画布 × YoYo 无限画布（双画布创作）**
   - 顶部抽屉式无限画布（`/yoyo_canvas_lite/`），与 ComfyUI 原生节点编辑器无缝切换与共存。
   - 在画布上自由排布图像、视频、音频、文本、蒙版、工作流与媒体处理节点，所见即所得。

2. **内置 YoYo Agent（大模型 + Skills）**
   - 内置 AI 创作助手，支持 OpenAI / Anthropic 协议模型（无需额外安装 Agent 插件）。
   - 理解当前画布结构，支持 `@` 引用画布节点、`/` 调用内置或自定义 Skills（如 `canvas-pipeline`、`prompt-reverse`、`storyboard`、`fix-workflow`、`workflow-architecture` 等）。

3. **ComfyUI 工作流双向同步**
   - 自动扫描本地工作流、支持 JSON 导入与当前 ComfyUI 编辑器双向同步。
   - 自动识别节点端口并支持 `YoYoLiteInput*` / `YoYoLiteOutput`（同时兼容旧版 `YoYoInput*` / `YoYoOutput`）标记节点，自动绑定上游画布素材并将生成结果回传至画布。

4. **本地 FFmpeg / Pillow 媒体工具集**
   - 图像裁剪、宫格切分、多算法放大（Lanczos / bilinear / nearest）、无损蒙版绘制。
   - 视频抽帧（首帧 / 尾帧 / 多规格抽帧表）、音频提取、视频配乐、多视频合并与视频接力预处理。

5. **全面可定制 · 自由扩展**
   - **工作流与节点定制**：支持任意原生 ComfyUI 工作流及自定义端口标记节点。
   - **Agent Skills 扩展**：可在 `local_agent/skills/` 下自由扩展与定制专属创作技能。
   - **项目包互通与隔离**：支持 `.yoyo-canvas.zip` 导出与导入；路由、数据目录、UI 与节点类名完全隔离，可与原版并行共存。

## 安装与运行

1. 通过 ComfyUI-Manager 搜索 **`ComfyUI YoYo Canvas`** 安装，或将本目录放入 `ComfyUI/custom_nodes/ComfyUI-YoYo-Canvas/`。
2. 正常启动 ComfyUI（插件加载异常仅记日志，不影响 ComfyUI 启动）。
3. 点击 ComfyUI 顶栏 **「YoYo画布」** 按钮即可打开/收起画布抽屉。

> 注：前端已预编译在 `canvas_dist/` 中，运行期无需 Bun。如需修改前端源码，在 `frontend/` 目录下运行 `bun run build`。

## 数据目录与隔离

- 默认数据目录：`<ComfyUI>/user/yoyo_canvas_lite/`（可通过环境变量 `YOYO_CANVAS_LITE_DATA_DIR` 覆盖）。
- 本地工作流扫描目录：默认只读扫描 `<ComfyUI>/user/default/workflows/`（可通过 `YOYO_LITE_LOCAL_WORKFLOWS_DIR` 覆盖）。
- 所有 HTTP 路由（`/yoyo_canvas_lite/*`）、临时输入输出目录（`input/yoyo_canvas_lite/`、`output/yoyo_canvas_lite/`）、浏览器 `postMessage` / `localStorage` 及 ComfyUI 标记节点类名（`YoYoLite*`）均与原版完全隔离。

## 标记节点用法（可选）

普通 ComfyUI 工作流（`LoadImage` / `SaveImage` / `KSampler` 等）无需改造即可直接被工作流节点识别；如需显式指定端口，也可在分类 **`YoYo画布`** 下放置：

- `YoYoLiteInputImage`（图片输入，含 alpha → MASK）
- `YoYoLiteInputText`（文本输入）
- `YoYoLiteInputNumber`（数值输入）
- `YoYoLiteInputMedia`（视频/音频路径输入）
- `YoYoLiteOutput`（画布输出，支持 `images` / `file_path` / `text`）

可参考 [example_workflows/yoyo_txt2img_example.json](./example_workflows/yoyo_txt2img_example.json)。
