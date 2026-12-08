// Actions for YoYo画布 — 纯编排层（批次 S2）：只汇总各域注册对象成
// Actions 注册表，不含任何 handler 业务逻辑。各域实现在
// server/src/actions/ 下：projects / graph / assets / prompts /
// generation / media-edit / package。数据全部在本空间自有
// 表内（projects / canvas_nodes / canvas_edges / assets / prompts），
// 项目工作目录在 ~/workspace/yoyo-canvas-projects 下。

import { defineAction, z, type ActionsModule } from "@hatch/space-sdk";
import { AssetsActions } from "./actions/assets";
import { GenerationActions } from "./actions/generation";
import { GenerationRecordsActions } from "./actions/generation-records";
import { GraphActions } from "./actions/graph";
import { MediaEditActions } from "./actions/media-edit";
import { PackageActions } from "./actions/package";
import { ProjectsActions } from "./actions/projects";
import { PromptsActions } from "./actions/prompts";

const WorkflowSummarySchema = z.object({
  id: z.string(),
  name: z.string(),
  source: z.string().optional(),
  ports: z.array(
    z.object({
      key: z.string().optional(),
      name: z.string(),
      kind: z.enum(["image", "video", "audio", "text", "number", "select", "media"]),
      role: z.string().optional(),
      nodeId: z.string(),
      defaultValue: z.unknown().optional(),
      optional: z.boolean().optional(),
      bypassed: z.boolean().optional(),
      missingFile: z.boolean().optional(),
      advanced: z.boolean().optional(),
      unit: z.string().optional(),
      step: z.number().optional(),
      min: z.number().optional(),
      max: z.number().optional(),
      options: z.array(z.unknown()).optional(),
    }),
  ),
  outputs: z.array(
    z.object({
      name: z.string(),
      nodeId: z.string(),
      classType: z.string().optional(),
      kind: z.string().optional(),
      isSaveNode: z.boolean().optional(),
      defaultEnabled: z.boolean().optional(),
    }),
  ),
  warnings: z.array(z.string()).optional(),
  updatedAt: z.number(),
});

const WorkflowActions = {
  listWorkflows: defineAction({
    description: "Lists local and imported ComfyUI workflows.",
    request: z.object({}),
    response: z.object({
      workflows: z.array(WorkflowSummarySchema),
    }),
    async handler() {
      return { workflows: [] };
    },
  }),
  importWorkflow: defineAction({
    description: "Imports a ComfyUI workflow JSON into the workflow library.",
    request: z.object({
      name: z.string(),
      workflow: z.record(z.string(), z.unknown()),
      api: z.record(z.string(), z.unknown()).optional(),
    }),
    response: z.object({
      workflow: WorkflowSummarySchema,
    }),
    async handler() {
      return {
        workflow: { id: "", name: "", ports: [], outputs: [], updatedAt: 0 },
      };
    },
  }),
  runWorkflowNode: defineAction({
    description: "Runs a workflow node against local ComfyUI.",
    request: z.object({ nodeId: z.string() }),
    response: z.object({
      status: z.enum(["done", "working", "failed"]),
      error: z.string().nullable(),
    }),
    async handler() {
      return { status: "working" as const, error: null };
    },
  }),
};

export const Actions = {
  ...ProjectsActions,
  ...GraphActions,
  ...AssetsActions,
  ...PromptsActions,
  ...GenerationActions,
  ...GenerationRecordsActions,
  ...MediaEditActions,
  ...PackageActions,
  ...WorkflowActions,
} satisfies ActionsModule;
