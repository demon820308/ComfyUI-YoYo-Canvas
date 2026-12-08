---
name: fix-workflow
description: ComfyUI 工作流报错诊断与节点修复 SOP（端口类型、缺失模型、连线排查）
scope: comfyui
---

# 工作流报错诊断与修复 SOP

当用户要求排查或修复 ComfyUI 工作流报错时，按以下顺序执行：

1. **读取现状**：调用 `get_canvas` 查看当前工作流结构与报错节点周边连线。
2. **核对节点规格**：对报错节点及其上下游节点调用 `get_node_info`，检查：
   - 必需输入（required inputs）是否遗漏或类型不匹配（如 `IMAGE` vs `LATENT`、`CLIP` vs `CONDITIONING`）。
   - Widget 取值是否在允许枚举范围内（采样器、调度器、模型文件名等）。
3. **核对本地资源**：若报错涉及 checkpoint / lora / vae / controlnet / clip / unet 找不到，调用 `list_models` 列出本地真实文件名，替换为存在的匹配模型；若本地完全缺失同类模型，明确告知用户需要下载什么模型，不要乱填不存在的文件名。
4. **最小化修复**：优先只修改出错的连线、参数或替换单个坏节点，保持用户其余节点与提示词不变。
5. **清晰总结**：汇报「报错根因 → 修改了哪些节点/参数 → 是否建议重新运行验证」。
