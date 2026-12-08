// Pure-local Lite generation action contracts (queue inspection, stale sweep, stop, poster, local tool run).

import { defineAction, z } from "@hatch/space-sdk";
import { Contracts } from "@space/privileged";
import { asc, eq, inArray } from "drizzle-orm";
import * as schema from "../schema";
import {
  genKindEnum,
  genResult,
  genStatusEnum,
  nodeType,
  okResponse,
  TOOL_TYPES,
} from "./contracts";
import { getNodeRow, markWorking } from "./graph-helpers";
import {
  genEngineSchema,
  inferGenerationEngine,
  recordGenerationOutcome,
} from "./generation-records";
import { ensurePoster, recoverStaleWorking } from "./queue-sweep";
import { runToolDispatch } from "./tool-dispatch";

export const GenerationActions = {
  runToolNode: defineAction({
    description:
      "Runs a local FFmpeg tool node (video-frames / audio-extract / video-compose) over its connected inputs.",
    request: z.object({
      projectId: z.string(),
      nodeId: z.string(),
      options: z
        .object({
          framesAction: z.enum(["first", "last", "grid"]).optional(),
          grid: z.enum(["auto", "3x2", "3x3", "4x3", "4x4"]).optional(),
          firstOffsetSec: z.number().min(0).max(600).optional(),
          lastOffsetSec: z.number().min(0).max(600).optional(),
          loopAudio: z.boolean().optional(),
          relayAction: z.enum(["ai-prompt"]).optional(),
          h3Format: z.boolean().optional(),
          noDialogue: z.boolean().optional(),
        })
        .optional(),
    }),
    response: genResult,
    privileged: [
      Contracts.extractFrames,
      Contracts.extractAudio,
      Contracts.composeVideo,
      Contracts.probeMediaFile,
      Contracts.readMediaFile,
      Contracts.makePoster,
      Contracts.makePlaybackProxy,
      Contracts.mirrorBlobToFile,
    ],
    async handler(ctx, args) {
      const db = ctx.db<typeof schema>();
      const node = await getNodeRow(db, args.nodeId);
      if (!node || node.projectId !== args.projectId || !TOOL_TYPES.has(node.type)) {
        return { status: "failed" as const, error: "工具节点不存在" };
      }
      await markWorking(db, node.id, { genKind: "tool" });
      const fresh = (await getNodeRow(db, node.id)) ?? node;
      const result = await runToolDispatch(ctx, db, fresh, args.options ?? {});
      if (result.status === "done") {
        await db
          .update(schema.canvasNodes)
          .set({
            genStatus: "done",
            genError: null,
            genStartedAt: null,
            status: "success",
            updatedAt: new Date(),
          })
          .where(eq(schema.canvasNodes.id, node.id));
      }
      ctx.invalidateQueries();
      return { status: result.status, error: result.error };
    },
  }),

  listGenerationRequests: defineAction({
    description:
      "Lists nodes across all projects whose workflow or local tool run is queued or working.",
    request: z.object({}),
    response: z.object({
      requests: z.array(
        z.object({
          projectId: z.string(),
          projectName: z.string(),
          nodeId: z.string(),
          nodeSeq: z.number().nullable(),
          nodeTitle: z.string(),
          nodeType: nodeType,
          genKind: genKindEnum.nullable(),
          genEngine: genEngineSchema.nullable(),
          genStatus: genStatusEnum,
          genStartedAt: z.string().nullable(),
          prompt: z.string(),
          genRatio: z.string().nullable(),
          genSize: z.string().nullable(),
          genDuration: z.number().nullable(),
          genError: z.string().nullable(),
          progress: z
            .object({
              state: z.string(),
              value: z.number(),
              max: z.number(),
              percent: z.number(),
              node: z.string().nullable(),
            })
            .nullable()
            .optional(),
        }),
      ),
    }),
    async handler(ctx) {
      const db = ctx.db<typeof schema>();
      const rows = await db
        .select()
        .from(schema.canvasNodes)
        .where(inArray(schema.canvasNodes.genStatus, ["queued", "working"]))
        .orderBy(asc(schema.canvasNodes.updatedAt));
      const projectRows = await db.select().from(schema.projects);
      const names = new Map(projectRows.map((p) => [p.id, p.name]));
      return {
        requests: rows.map((n) => ({
          projectId: n.projectId,
          projectName: names.get(n.projectId) ?? "",
          nodeId: n.id,
          nodeSeq: n.seq,
          nodeTitle: n.title,
          nodeType: n.type,
          genKind: n.genKind,
          genEngine: inferGenerationEngine(n),
          genStatus: n.genStatus,
          genStartedAt: n.genStartedAt ? n.genStartedAt.toISOString() : null,
          prompt: n.prompt,
          genRatio: n.genRatio,
          genSize: n.genSize,
          genDuration: n.genDuration,
          genError: n.genError,
        })),
      };
    },
  }),

  processQueue: defineAction({
    description: "Recovers stale working tasks in pure-local Lite mode.",
    request: z.object({}),
    response: z.object({
      ok: z.literal(true),
      dispatched: z.number(),
      processed: z.number(),
      recovered: z.number(),
      mirrored: z.number(),
      pendingMirrors: z.number(),
      remaining: z.number(),
      framesRepaired: z.number(),
    }),
    async handler(ctx) {
      const db = ctx.db<typeof schema>();
      const recovered = await recoverStaleWorking(db);
      ctx.invalidateQueries();
      return {
        ok: true as const,
        dispatched: 0,
        processed: 0,
        recovered,
        mirrored: 0,
        pendingMirrors: 0,
        remaining: 0,
        framesRepaired: 0,
      };
    },
  }),

  stopGeneration: defineAction({
    description: "Stops an in-flight workflow or local tool run.",
    request: z.object({ projectId: z.string(), nodeId: z.string() }),
    response: okResponse,
    handler: async (ctx, args): Promise<z.infer<typeof okResponse>> => {
      const db = ctx.db<typeof schema>();
      const node = await getNodeRow(db, args.nodeId);
      if (!node || node.projectId !== args.projectId) {
        throw new Error("stopGeneration: node not found");
      }
      if (node.genStatus === "queued" || node.genStatus === "working") {
        await recordGenerationOutcome(db, node, {
          status: node.genStatus === "queued" ? "cancelled" : "stopped",
        });
        await db
          .update(schema.canvasNodes)
          .set({
            genStatus: "idle",
            genError: null,
            genTaskId: null,
            genClaimToken: null,
            genStartedAt: null,
            status: "idle",
            updatedAt: new Date(),
          })
          .where(eq(schema.canvasNodes.id, node.id));
        ctx.invalidateQueries();
      }
      return { ok: true };
    },
  }),

  preparePoster: defineAction({
    description: "Ensures a video node has its poster frame.",
    request: z.object({ nodeId: z.string() }),
    response: z.object({
      status: z.enum(["done", "skipped", "failed"]),
      error: z.string().nullable(),
    }),
    privileged: [Contracts.makePoster, Contracts.readMediaFile],
    async handler(ctx, args) {
      const db = ctx.db<typeof schema>();
      const node = await getNodeRow(db, args.nodeId);
      if (!node || node.type !== "video" || !node.filePath) {
        return { status: "skipped" as const, error: null };
      }
      if (node.posterBlobKey) {
        return { status: "skipped" as const, error: null };
      }
      try {
        const built = await ensurePoster(ctx, db, node);
        ctx.invalidateQueries();
        return { status: built ? ("done" as const) : ("skipped" as const), error: null };
      } catch (err) {
        return {
          status: "failed" as const,
          error: err instanceof Error ? err.message : String(err),
        };
      }
    },
  }),
};
