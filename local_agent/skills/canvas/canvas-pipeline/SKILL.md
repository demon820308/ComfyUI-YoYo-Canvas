---
name: canvas-pipeline
description: YoYo 画布多节点复合链路串联规范（工作流绑定、视频抽帧/接力、局部重绘、合成）
scope: canvas
---

# YoYo 画布多节点复合链路规范

当用户需要在画布上搭建多步骤创作流水线（如「文生图 → 局部重绘 → 图生视频 → 抽帧接力 → 视频合成」）时：

1. **先查端口再配置**：
   - 涉及 `workflow` 节点前必须调用 `canvas_list_workflows`，核实 `workflowId`、输入端口名及类型（文本/图片/视频），确保 `content` 中 `bindings` 与上游节点类型匹配。
2. **常用节点职责与衔接**：
   - `text` / `llm-prompt` → 输出文本提示词，连接到 `workflow` 节点的提示词输入。
   - `workflow` → 执行 ComfyUI 生图/生视频，产物可继续连到下游节点。
   - `image-mask` → 对上游图像进行蒙版/区域处理，再接入重绘工作流。
   - `video-frames` / `video-relay` → 从上游视频抽帧或尾帧接力，串联下一段视频生成。
   - `audio-extract` / `video-compose` → 提取音频或将多段视频与音轨合成为成片。
3. **从左到右流式排布**：
   - 链路按执行顺序从左到右排布，相邻步骤横向间距 `420`，分支节点纵向间距 `340`，并用 `canvas_connect` 完整连线。
4. **执行前汇总**：建好整条链路后，用简洁步骤列表告知用户各节点编号与连线关系，待确认后再按顺序触发 `canvas_run_node`。
