// tool-dispatch.ts — 工具节点执行：抽帧/提取音频/配乐/逆推四个工具
// 节点的确定性 ffmpeg 流水线与产物落地（attachProducedFile）。
// runToolDispatch 只做分发路由，各工具分支为独立函数（批次 S2 从 generation-dispatch.ts 整段搬移并按分支提取，分支逻辑逐字不变）

import { z, type Ctx } from "@hatch/space-sdk";
import { Contracts } from "@space/privileged";
import { type Db, type NodeRow, type ProjectRow } from "./contracts";
import { collectInputs } from "./generation-context";
import { getNodeRow, getProjectRow, attachResultNode, recordMediaAsset, markFailed } from "./graph-helpers";
import { expandHome, isInProjectDir } from "./project-dirs";
import { ensurePoster, ensureProxy, mirrorNodeMedia } from "./queue-sweep";

export type GenDispatch = {
  status: "done" | "working" | "failed";
  error: string | null;
};

// Tool nodes (runToolNode): deterministic media tools over connected
// inputs, executed through the ffmpeg sidecar — no model generation.
// They share the generation run-state fields wholesale: markWorking
// stamps genStartedAt server-side, success lands through
// attachResultNode (which marks the tool node done), failures land
// through markFailed with a visible reason, and processQueue's orphan
// sweep (recoverStaleWorking) covers tool nodes exactly like
// generation nodes — a tool node stuck in "working" for over 10
// minutes with no background task becomes a retryable failure.

/** Prompt-reverse sends the linked image to vision inference as a
 * downscaled copy when the original is large (long edge capped at
 * 2048px, payload at ~3MB): full-size originals (e.g. a 1920×3416
 * frame grid at 7.4MB) made the platform call fail outright. The
 * canvas file itself is never modified — only the copy sent at
 * click time is shrunk （抽帧产出不压，Wei 2026-11-15 拍板 B 方案
 */
const REVERSE_SEND_MAX_EDGE = 1536;
const REVERSE_SEND_MAX_BYTES = 1 * 1024 * 1024;

/** Reads a produced file from the project directory, stores it as a
 * blob, probes its real size, and attaches it as a result node. */
export async function attachProducedFile(
  ctx: Ctx,
  db: Db,
  source: NodeRow,
  args: {
    filePath: string;
    type: "image" | "video" | "audio";
    title: string;
  },
): Promise<string> {
  const file = await ctx.executePrivileged(Contracts.readMediaFile, {
    path: args.filePath,
  });
  let genSize: string | null = null;
  let durationSeconds: number | null = null;
  try {
    const probe = await ctx.executePrivileged(Contracts.probeMediaFile, {
      path: args.filePath,
    });
    if (probe.width && probe.height) {
      genSize = `${probe.width}x${probe.height}`;
    }
    durationSeconds = probe.durationSeconds;
  } catch {
    // Measurement is best-effort here; the file itself is the result.
  }
  const resultId = crypto.randomUUID();
  const blobKey = `media/${source.projectId}/${resultId}`;
  await ctx.blobs.put(blobKey, Buffer.from(file.dataBase64, "base64"), {
    contentType: file.contentType,
  });
  const landedId = await attachResultNode(db, source, {
    id: resultId,
    type: args.type,
    mediaBlobKey: blobKey,
    mimeType: file.contentType,
    filePath: expandHome(args.filePath),
    genSize,
    durationSeconds,
    title: args.title,
    content: "",
    prompt: "",
  });
  // Produced media enters the asset library under its kind, exactly
  // like generated media does — this is the channel the tool nodes
  // （提取音频 / 视频抽帧 / 视频配乐）and the image editors land
  // through, and it previously skipped the library entirely, which is
  // why extracted audio never showed up under an 音频 group.
  const landedRow = await getNodeRow(db, landedId);
  if (landedRow) {
    await recordMediaAsset(db, landedRow, { title: args.title, prompt: "" });
  }
  if (args.type === "video" && landedRow) {
    // Playback proxy (V1) for produced videos (e.g. 视频配乐 results),
    // best-effort like everywhere else: a failed transcode never
    // fails the tool run, and the queue sweep retries it later.
    try {
      await ensureProxy(ctx, db, landedRow);
    } catch {
      // Proxy is a playback aid, not part of the tool result.
    }
  }
  return landedId;
}

/** An image node whose real file can feed the ffmpeg image tools:
 * has a file, and the file sits inside its project's directory. */
export async function imageSourceFile(
  db: Db,
  nodeId: string,
): Promise<
  | { node: NodeRow; project: ProjectRow; filePath: string }
  | { error: string }
> {
  const node = await getNodeRow(db, nodeId);
  if (!node || node.type !== "image") return { error: "图片节点不存" };
  const project = await getProjectRow(db, node.projectId);
  if (!project) return { error: "项目不存" };
  if (!node.filePath) {
    return {
      error: `图片：${node.title}」还没有文件落盘到项目目录，暂时无法处理（等它落盘完成后重试）`,
    };
  }
  if (!isInProjectDir(project, node.filePath)) {
    return { error: `图片：${node.title}」的文件不在本项目目录内，无法处理` };
  }
  return { node, project, filePath: expandHome(node.filePath) };
}

async function resolveUsableFile(
  ctx: Ctx,
  db: Db,
  project: ProjectRow,
  row: NodeRow,
): Promise<{ row: NodeRow; filePath: string } | null> {
  let filePath = row.filePath;
  if (filePath && isInProjectDir(project, filePath)) {
    try {
      await ctx.executePrivileged(Contracts.probeMediaFile, {
        path: expandHome(filePath),
      });
      return { row, filePath: expandHome(filePath) };
    } catch {
      // File missing on disk; fall through to re-mirror from blob if possible.
      filePath = null;
    }
  }
  if (!filePath && row.mediaBlobKey) {
    const ok = await mirrorNodeMedia(ctx, db, row, 1, true);
    if (ok) {
      const updated = await getNodeRow(db, row.id);
      if (updated?.filePath && isInProjectDir(project, updated.filePath)) {
        return { row: updated, filePath: expandHome(updated.filePath) };
      }
    }
  }
  return null;
}

/** A video node whose real file can feed ffmpeg tools: mirrors
 * blob-only or missing-on-disk media into the project directory when
 * needed, and verifies the file sits inside its project's directory. */
export async function videoSourceFile(
  ctx: Ctx,
  db: Db,
  nodeId: string,
): Promise<
  | { node: NodeRow; project: ProjectRow; filePath: string }
  | { error: string }
> {
  const node = await getNodeRow(db, nodeId);
  if (!node || node.type !== "video") return { error: "视频节点不存" };
  const project = await getProjectRow(db, node.projectId);
  if (!project) return { error: "项目不存" };
  const resolved = await resolveUsableFile(ctx, db, project, node);
  if (!resolved) {
    if (node.filePath && !isInProjectDir(project, node.filePath)) {
      return { error: `视频：${node.title}」的文件不在本项目目录内，无法处理` };
    }
    return {
      error: `视频：${node.title}」还没有文件落盘到项目目录，暂时无法处理（等它落盘完成后重试）`,
    };
  }
  return {
    node: resolved.row,
    project,
    filePath: resolved.filePath,
  };
}

type ToolFail = { status: "failed"; error: string };

async function toolFail(
  db: Db,
  nodeId: string,
  message: string,
): Promise<ToolFail> {
  await markFailed(db, nodeId, message);
  return { status: "failed", error: message };
}

/** A connected input that can feed a file-based tool: right type, has
 * a file (mirroring blob-only media into the project directory first),
 * and the file sits inside this project's directory. Returns either
 * the row or the precise reason it cannot be used. */
async function usableFileInput(
  ctx: Ctx,
  db: Db,
  project: ProjectRow,
  inputs: NodeRow[],
  want: "video" | "audio",
  toolLabel: string,
): Promise<{ row: NodeRow; filePath: string } | { error: string }> {
  const ofType = inputs.filter((r) => r.type === want);
  const row = ofType[0];
  if (!row) {
    return {
      error: `${toolLabel}需要连入一：${want === "video" ? "视频" : "音频"}节点：请：${want === "video" ? "视频" : "音频"}节点连到此节点左侧端口`,
    };
  }
  const resolved = await resolveUsableFile(ctx, db, project, row);
  if (!resolved) {
    if (row.filePath && !isInProjectDir(project, row.filePath)) {
      return {
        error: `连入：${want === "video" ? "视频" : "音频"}：${row.title}」的文件不在本项目目录内，无法处理`,
      };
    }
    return {
      error: `连入：${want === "video" ? "视频" : "音频"}：${row.title}」还没有文件落盘到项目目录，暂时无法处理（等它落盘完成后重试）`,
    };
  }
  return resolved;
}

/** Per-run tool options, chosen in the node's panel: which frame
 * extraction to run and its grid/offsets, whether composed audio
 * loops, and which prompt-reverse mode to produce. All optional 
 * absent options reproduce the tools' default behavior. */
export type ToolRunOptions = {
  framesAction?: "first" | "last" | "grid";
  grid?: "auto" | "3x2" | "3x3" | "4x3" | "4x4";
  firstOffsetSec?: number;
  lastOffsetSec?: number;
  loopAudio?: boolean;
};

/** 视频抽帧 / 提取音频分支（共用连入视频的定位与校验，再按节点类型分流）。批次 S2 从 runToolDispatch 整段提取，分支逻辑逐字不变。*/
async function runFramesExtractTool(
  ctx: Ctx,
  db: Db,
  node: NodeRow,
  project: ProjectRow,
  inputs: NodeRow[],
  options: ToolRunOptions,
  outDir: string,
  tag: string,
): Promise<GenDispatch> {
  const label = node.type === "video-frames" ? "视频抽帧" : "提取音频";
  const found = await usableFileInput(ctx, db, project, inputs, "video", label);
  if ("error" in found) return toolFail(db, node.id, found.error);
  const video = found.row;
  if (node.type === "video-frames") {
    const gridSpec =
      options.grid === "3x3"
        ? { gridCols: 3, gridRows: 3, gridAuto: false }
        : options.grid === "4x3"
          ? { gridCols: 4, gridRows: 3, gridAuto: false }
          : options.grid === "4x4"
            ? { gridCols: 4, gridRows: 4, gridAuto: false }
            : options.grid === "auto"
              ? { gridCols: 3, gridRows: 2, gridAuto: true }
              : { gridCols: 3, gridRows: 2, gridAuto: false };
    const frames = await ctx.executePrivileged(Contracts.extractFrames, {
      input: found.filePath,
      outputDir: outDir,
      baseName: `frames-${tag}`,
      mode: options.framesAction ?? "all",
      firstOffsetSec: options.firstOffsetSec ?? 0,
      lastOffsetSec: options.lastOffsetSec ?? 0.05,
      ...gridSpec,
    });
    const base = video.title || "视频";
    if (frames.firstPath) {
      await attachProducedFile(ctx, db, node, {
        filePath: frames.firstPath,
        type: "image",
        title: `${base} · 首帧`,
      });
    }
    if (frames.lastPath) {
      await attachProducedFile(ctx, db, node, {
        filePath: frames.lastPath,
        type: "image",
        title: `${base} · 尾帧`,
      });
    }
    if (frames.gridPath) {
      await attachProducedFile(ctx, db, node, {
        filePath: frames.gridPath,
        type: "image",
        title:
          options.grid && options.grid !== "3x2"
            ? `${base} · 抽帧表`
            : `${base} · 六宫格`,
      });
    }
    return { status: "done", error: null };
  }
  const extracted = await ctx.executePrivileged(Contracts.extractAudio, {
    input: found.filePath,
    outputDir: outDir,
    fileName: `audio-${tag}.mp3`,
  });
  await attachProducedFile(ctx, db, node, {
    filePath: extracted.path,
    type: "audio",
    title: `${video.title || "视频"} · 音频`,
  });
  return { status: "done", error: null };
}

/** 视频配乐分支。批次 S2 从 runToolDispatch 整段提取，分支逻辑逐字不变。*/
async function runVideoComposeTool(
  ctx: Ctx,
  db: Db,
  node: NodeRow,
  project: ProjectRow,
  inputs: NodeRow[],
  options: ToolRunOptions,
  outDir: string,
  tag: string,
): Promise<GenDispatch> {
  const videoFound = await usableFileInput(ctx, db, project, inputs, "video", "视频配乐");
  if ("error" in videoFound) return toolFail(db, node.id, videoFound.error);
  const audioFound = await usableFileInput(ctx, db, project, inputs, "audio", "视频配乐");
  if ("error" in audioFound) return toolFail(db, node.id, audioFound.error);
  const composed = await ctx.executePrivileged(Contracts.composeVideo, {
    videoInput: videoFound.filePath,
    audioInput: audioFound.filePath,
    outputDir: outDir,
    fileName: `composed-${tag}.mp4`,
    loopAudio: options.loopAudio ?? true,
  });
  const resultId = await attachProducedFile(ctx, db, node, {
    filePath: composed.path,
    type: "video",
    title: `${videoFound.row.title || "视频"} · 配乐版`,
  });
  // Poster for the composed result (best-effort, like deliveries).
  try {
    const resultRow = await getNodeRow(db, resultId);
    if (resultRow) await ensurePoster(ctx, db, resultRow);
  } catch {
    // Poster is a stand-in still, not part of the tool result.
  }
  return { status: "done", error: null };
}

/** Build the continuation prompt for 视频接力, anchoring on the extracted
 * last frame without repeating the previous video's completed actions. */
export function buildVideoRelayPrompt(
  userPrompt: string,
  sourcePrompt = "",
  wrapPrompt = false,
): string {
  const user = userPrompt.trim();
  if (user && !wrapPrompt) {
    return user;
  }
  if (user) {
    return `紧接参考图（原视频尾帧）画面自然续接：${user}。保持人物外观、画风、光影与场景连贯一致。`;
  }
  void sourcePrompt;
  return `紧接参考图（原视频尾帧）的画面构图、人物外观、光影色调与场景，顺畅自然地延续当前状态并继续演绎后续细微动作与镜头运动，保持画面连贯、节奏自然，不要重复前段已完成的动作，也不要突兀跳切。`;
}

export async function runToolDispatch(
  ctx: Ctx,
  db: Db,
  node: NodeRow,
  options: ToolRunOptions = {},
): Promise<GenDispatch> {
  const project = await getProjectRow(db, node.projectId);
  if (!project) return toolFail(db, node.id, "项目不存在");
  const inputs = await collectInputs(db, node);
  const outDir = expandHome(project.workspaceDir);
  const tag = node.id.slice(0, 8);
  try {
    if (node.type === "video-frames" || node.type === "audio-extract") {
      return await runFramesExtractTool(ctx, db, node, project, inputs, options, outDir, tag);
    }
    if (node.type === "video-relay") {
      return await toolFail(db, node.id, "视频接力需连接右侧 ComfyUI 工作流节点，并在工作流节点上运行");
    }
    if (node.type === "video-compose") {
      return await runVideoComposeTool(ctx, db, node, project, inputs, options, outDir, tag);
    }
    return await toolFail(db, node.id, "不是工具节点");
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return await toolFail(db, node.id, message);
  }
}
