# ComfyUI-YoYo-Canvas

Pure local, zero-cloud infinite visual canvas plugin for ComfyUI (runs in-process in Python without Bun runtime or Muse bridge), featuring:

- Top-bar pull-down infinite visual canvas (`/yoyo_canvas_lite/`)
- **ComfyUI Workflow Nodes**: Directly load local ComfyUI workflows, import JSON, or sync from the active ComfyUI editor; auto-bind upstream canvas nodes (images, text, videos, audio, masks, video-relay) and land outputs back on canvas
- **Local FFmpeg / Pillow Media Tools**: Crop, grid split, Lanczos/bilinear/nearest upscale, mask drawing, video frame extraction (first/last/contact-sheet), audio extraction, video-audio composition, and multi-video merge
- **Project Packages & Coexistence**: Full `.yoyo-canvas.zip` import/export compatibility (bidirectional with `ComfyUI-YoYo-Canvas`), fully isolated routes/data/UI/node classes so Lite can coexist side-by-side with the full edition

## Installation (Comfy Registry / ComfyUI-Manager)

- **Comfy CLI**: `comfy node install comfyui-yoyo-canvas`
- **ComfyUI-Manager**: Search for **`ComfyUI YoYo Canvas`** and install.
- **Optional Companion Node (for AI Prompt & Canvas Agent)**: `comfy node install comfyui-localagent` (or install **`ComfyUI LocalAgent`** via ComfyUI-Manager).

---

纯本地、零云端依赖的 **YoYo无限画布 Lite** ComfyUI 插件，运行在 ComfyUI 进程内（不依赖 Bun 运行时，不含 Muse 云端桥、3737 端口或隧道服务），核心功能：

- 顶部抽屉式无限画布（`/yoyo_canvas_lite/`），可与原版 `ComfyUI-YoYo-Canvas` 并行共存
- **ComfyUI 工作流节点**：自动扫描本地工作流、支持 JSON 导入与当前编辑器双向同步、自动识别端口并支持 `YoYoLiteInput*` / `YoYoLiteOutput`（同时兼容旧版 `YoYoInput*` / `YoYoOutput`）标记节点
- **本地 FFmpeg / Pillow 工具集**：图片裁剪 / 宫格切分 / 放大 / 无损蒙版绘制、视频抽帧（首帧/尾帧/多规格抽帧表）/ 音频提取 / 视频配乐 / 多视频合并 / 视频接力工作流预处理
- **项目包互通**：支持 `.yoyo-canvas.zip` 导出与导入（可无缝导入原版项目包）

## 安装与运行

1. 将本目录放入 `ComfyUI/custom_nodes/ComfyUI-YoYo-Canvas/`。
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

可参考 `example_workflows/yoyo_txt2img_example.json`。
