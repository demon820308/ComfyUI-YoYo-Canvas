// The tool node card body （视频抽帧 / 提取音频 / 视频配乐 / 逆推
// 提示词）: the compact controls on the card itself, plus the
// per-node tool options state that the card and the 说明 panel
// (ToolPanel.tsx) share — option choices persist as a page
// preference (localStorage), like the image quick-tools config.

import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { IconCheck } from "../icons";
import {
  EMPTY_RUN_FEEDBACK,
  RUN_DONE,
  RUN_FAILED,
  RUN_FAILED_OUTLINE,
  RUN_MODE,
  RUN_PRESS,
  RUN_PRIMARY,
  RUN_RUNNING,
  RUN_SIBLING_DIM,
  RunSpinner,
  msOf,
  useElapsedSeconds,
  type NodeRunFeedback,
} from "./run-feedback";
import {
  FRAME_GRID_OPTIONS,
  TOOL_INPUT_HINT,
  type CanvasNode,
  type FrameGrid,
  type FramesAction,
} from "../types";
import {
  buildVideoRelayPreviewPrompt,
  collectVideoRelayPromptInput,
  DEFAULT_RELAY_LAST_OFFSET_SEC,
  extractAudioCues,
  isToolNodeType,
  parseVideoRelayConfig,
} from "../node-utils";

export { buildVideoRelayPreviewPrompt, DEFAULT_RELAY_LAST_OFFSET_SEC, extractAudioCues };

export function parseVideoRelayLastOffset(content: string | null | undefined): number {
  return parseVideoRelayConfig(content).lastOffsetSec;
}

export type ToolRunOptions = {
  framesAction?: FramesAction;
  grid?: FrameGrid;
  firstOffsetSec?: number;
  lastOffsetSec?: number;
  loopAudio?: boolean;
  relayAction?: "ai-prompt";
  h3Format?: boolean;
  noDialogue?: boolean;
};

type ToolOptionsState = {
  grid: FrameGrid;
  firstOffset: string;
  lastOffset: string;
  loopAudio: boolean;
  helpDismissed: boolean;
};

const DEFAULT_OPTIONS: ToolOptionsState = {
  grid: "auto",
  firstOffset: "0",
  lastOffset: "0.05",
  loopAudio: true,
  helpDismissed: true,
};

const optionsKey = (nodeId: string) => `yoyo-lite-tool-options-v1:${nodeId}`;

export function readToolOptions(nodeId: string): ToolOptionsState {
  try {
    const raw = window.localStorage.getItem(optionsKey(nodeId));
    if (!raw) return DEFAULT_OPTIONS;
    const parsed = JSON.parse(raw) as Partial<ToolOptionsState>;
    return {
      grid: FRAME_GRID_OPTIONS.some((o) => o.grid === parsed.grid)
        ? (parsed.grid as FrameGrid)
        : DEFAULT_OPTIONS.grid,
      firstOffset:
        typeof parsed.firstOffset === "string"
          ? parsed.firstOffset
          : DEFAULT_OPTIONS.firstOffset,
      lastOffset:
        typeof parsed.lastOffset === "string"
          ? parsed.lastOffset
          : DEFAULT_OPTIONS.lastOffset,
      loopAudio:
        typeof parsed.loopAudio === "boolean"
          ? parsed.loopAudio
          : DEFAULT_OPTIONS.loopAudio,
      helpDismissed: parsed.helpDismissed !== false,
    };
  } catch {
    return DEFAULT_OPTIONS;
  }
}

export function writeToolOptions(nodeId: string, opts: ToolOptionsState) {
  try {
    window.localStorage.setItem(optionsKey(nodeId), JSON.stringify(opts));
  } catch {
    // Preference is best-effort.
  }
}

/** Options state shared by the node card's controls. The panel's
 * help-dismiss flag lives in the same record; the panel merges its
 * writes so the two never clobber each other. */
function useToolOptions(nodeId: string) {
  const [opts, setOpts] = useState<ToolOptionsState>(() =>
    readToolOptions(nodeId),
  );
  useEffect(() => {
    writeToolOptions(nodeId, opts);
  }, [nodeId, opts]);
  const patch = (p: Partial<ToolOptionsState>) =>
    setOpts((cur) => ({ ...cur, ...p }));
  return { opts, patch };
}

const parseSec = (v: string, fallback: number) => {
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? n : fallback;
};

function VideoRelayBody({
  node,
  inputs,
  videoInput,
  downstreamVideo,
  hasWorkflowOutput,
  running,
  elapsed,
  fb,
  runBtnClass,
  onPatchNode,
  onRun,
  onMergeRelayVideos,
}: {
  node: CanvasNode;
  inputs: CanvasNode[];
  videoInput: CanvasNode | undefined;
  downstreamVideo?: CanvasNode | null;
  hasWorkflowOutput: boolean;
  running: boolean;
  elapsed: number;
  fb: NodeRunFeedback;
  runBtnClass: (key: string, base: string) => string;
  onPatchNode?: (id: string, patch: Partial<CanvasNode>) => void;
  onRun: (node: CanvasNode, options?: ToolRunOptions) => void;
  onMergeRelayVideos?: (videos: CanvasNode[]) => void;
}) {
  const stopPd = (e: React.PointerEvent) => e.stopPropagation();
  const { lastOffsetSec, wrapPrompt, h3Format, noDialogue } = parseVideoRelayConfig(node.content);
  const [offsetText, setOffsetText] = useState(() => String(lastOffsetSec));
  const [duration, setDuration] = useState<number | null>(null);
  const [aiCompleted, setAiCompleted] = useState(false);
  const wasRunningRef = useRef(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);

  useEffect(() => {
    if (fb.flash?.kind === "done" && fb.flash.key === "relay") {
      setAiCompleted(true);
    }
  }, [fb.flash]);

  useEffect(() => {
    if (wasRunningRef.current && !running && node.genStatus === "done") {
      setAiCompleted(true);
    }
    wasRunningRef.current = running;
  }, [running, node.genStatus]);

  useEffect(() => {
    setOffsetText((cur) => {
      const n = Number(cur);
      return Number.isFinite(n) && n === lastOffsetSec ? cur : String(lastOffsetSec);
    });
  }, [lastOffsetSec]);

  const videoSrc = videoInput?.proxyUrl ?? videoInput?.mediaUrl ?? null;

  const seekToRelayFrame = (el: HTMLVideoElement | null, offset: number) => {
    if (!el || el.readyState < 1) return;
    const dur = el.duration;
    if (!Number.isFinite(dur) || dur <= 0) return;
    setDuration(dur);
    const target = Math.max(0, Math.min(Math.max(0, dur - 0.01), dur - Math.max(0.01, offset)));
    if (Math.abs(el.currentTime - target) > 0.002) {
      try {
        el.currentTime = target;
      } catch {
        // Ignore seek failures while media metadata is still settling.
      }
    }
  };

  useEffect(() => {
    setDuration(null);
  }, [videoSrc]);

  useEffect(() => {
    seekToRelayFrame(videoRef.current, lastOffsetSec);
  }, [videoSrc, lastOffsetSec]);

  const combinedInputPrompt = collectVideoRelayPromptInput(node, inputs);
  const previewPrompt = buildVideoRelayPreviewPrompt(
    combinedInputPrompt,
    videoInput?.prompt ?? "",
    wrapPrompt,
    noDialogue,
  );
  const audioCues = extractAudioCues(videoInput?.prompt ?? "", 480, noDialogue);
  const targetSec =
    duration != null ? Math.max(0, duration - Math.max(0.01, lastOffsetSec)) : null;

  const saveRelayConfig = (next: {
    lastOffsetSec?: number;
    wrapPrompt?: boolean;
    h3Format?: boolean;
    noDialogue?: boolean;
  }) => {
    onPatchNode?.(node.id, {
      content: JSON.stringify({
        lastOffsetSec: next.lastOffsetSec ?? lastOffsetSec,
        wrapPrompt: next.wrapPrompt ?? wrapPrompt,
        h3Format: next.h3Format ?? h3Format,
        noDialogue: next.noDialogue ?? noDialogue,
      }),
    });
  };

  return (
    <>
      {videoSrc ? (
        <div
          onPointerDown={stopPd}
          className="relative h-20 w-full shrink-0 overflow-hidden rounded border border-[var(--border)] bg-black/70"
        >
          <video
            ref={videoRef}
            src={videoSrc}
            poster={videoInput?.posterUrl ?? undefined}
            muted
            playsInline
            preload="metadata"
            onLoadedMetadata={(e) => seekToRelayFrame(e.currentTarget, lastOffsetSec)}
            onLoadedData={(e) => seekToRelayFrame(e.currentTarget, lastOffsetSec)}
            className="pointer-events-none h-full w-full object-contain"
          />
          <span className="pointer-events-none absolute right-1 bottom-1 rounded bg-black/70 px-1.5 py-0.5 text-[10px] leading-tight text-white/90">
            {targetSec != null && duration != null
              ? `尾帧 ${targetSec.toFixed(2)}s / ${duration.toFixed(2)}s`
              : `尾帧 -${lastOffsetSec}s`}
          </span>
        </div>
      ) : null}
      <div className="flex flex-wrap items-center justify-between gap-1.5 text-[11px] text-[var(--dim)]">
        <label className="flex items-center gap-1">
          尾帧倒推
          <input
            type="number"
            min={0}
            step={0.05}
            value={offsetText}
            onChange={(e) => {
              const raw = e.target.value;
              setOffsetText(raw);
              const n = Number(raw);
              if (raw.trim() !== "" && Number.isFinite(n) && n >= 0) {
                saveRelayConfig({ lastOffsetSec: n });
              }
            }}
            onBlur={() => {
              const n = Number(offsetText);
              if (offsetText.trim() === "" || !Number.isFinite(n) || n < 0) {
                setOffsetText(String(lastOffsetSec));
              }
            }}
            onPointerDown={stopPd}
            className="w-14 rounded border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-0.5 text-[11px] text-[var(--text)]"
            aria-label="尾帧倒推（秒）"
          />
          秒
        </label>
        <label
          onPointerDown={stopPd}
          className={`flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] select-none ${
            aiCompleted
              ? "cursor-not-allowed border-[var(--border)]/50 bg-[var(--surface-2)]/50 text-[var(--dim)]/50"
              : wrapPrompt
                ? "cursor-pointer border-[var(--accent)]/70 bg-[var(--accent)]/15 font-medium text-[var(--accent)]"
                : "cursor-pointer border-[var(--border)] bg-[var(--surface-2)] text-[var(--dim)] hover:text-[var(--text)]"
          }`}
          title={
            aiCompleted
              ? "AI 续写已生成完整提示词，自动禁用续接约束；手动编辑输入框后可重新启用"
              : wrapPrompt
                ? "开启：传给下游工作流前，自动加上「紧接尾帧、保持外观/光影/声音连贯」的固定约束"
                : "关闭：文本框内容直接传给下游工作流"
          }
        >
          <input
            type="checkbox"
            checked={!aiCompleted && wrapPrompt}
            disabled={aiCompleted}
            onChange={(e) => saveRelayConfig({ wrapPrompt: e.target.checked })}
            className="h-3 w-3 accent-(--accent)"
          />
          续接约束
        </label>
      </div>
      <textarea
        value={node.prompt}
        onChange={(e) => {
          setAiCompleted(false);
          onPatchNode?.(node.id, { prompt: e.target.value });
        }}
        onPointerDown={stopPd}
        placeholder="续接提示词（可连入左侧文本节点，留空则自动延续）"
        rows={2}
        className={`node-scroll min-h-[52px] w-full flex-1 resize-none rounded border bg-[var(--surface-2)] px-2 py-1 text-xs text-[var(--text)] placeholder:text-[var(--dim)] focus:border-[var(--accent)] focus:outline-none transition-colors ${
          aiCompleted
            ? "border-emerald-500 ring-1 ring-emerald-500/40"
            : "border-[var(--border)]"
        }`}
        aria-label="视频接力提示词"
      />
      <div
        onPointerDown={stopPd}
        className="shrink-0 rounded border border-[var(--border)]/70 bg-[var(--surface-2)]/70 px-2 py-1 text-[10px] leading-4 text-[var(--dim)]"
      >
        <div className="mb-1 flex flex-wrap items-center justify-between gap-1">
          <div className="flex items-center gap-1">
            <label
              className={`flex cursor-pointer items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] select-none ${
                noDialogue
                  ? "border-[var(--accent)]/70 bg-[var(--accent)]/15 font-medium text-[var(--accent)]"
                  : "border-[var(--border)] bg-[var(--surface-2)] text-[var(--dim)] hover:text-[var(--text)]"
              }`}
              title="开启后，自动禁止角色开口说话（普通格式末尾追加 no dialogue...；H3 格式写入 overall_soundscape），并同步约束 AI 续写"
            >
              <input
                type="checkbox"
                checked={noDialogue}
                onChange={(e) => saveRelayConfig({ noDialogue: e.target.checked })}
                className="h-3 w-3 accent-(--accent)"
              />
              无对白
            </label>
            <label
              className={`flex cursor-pointer items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] select-none ${
                h3Format
                  ? "border-[var(--accent)]/70 bg-[var(--accent)]/15 font-medium text-[var(--accent)]"
                  : "border-[var(--border)] bg-[var(--surface-2)] text-[var(--dim)] hover:text-[var(--text)]"
              }`}
              title="开启后，点击「AI 续写」将按内置 minimax-h3 技能输出标准 H3 多模态结构（I2VA）"
            >
              <input
                type="checkbox"
                checked={h3Format}
                onChange={(e) => saveRelayConfig({ h3Format: e.target.checked })}
                className="h-3 w-3 accent-(--accent)"
              />
              H3 格式
            </label>
          </div>
          <button
            type="button"
            disabled={!videoInput || running}
            onClick={() => {
              setAiCompleted(false);
              onRun(node, { relayAction: "ai-prompt", lastOffsetSec, h3Format, noDialogue });
            }}
            className={
              aiCompleted && !running
                ? `flex items-center gap-1 rounded px-2 py-0.5 text-[10px] font-medium ${RUN_DONE}`
                : runBtnClass(
                    "relay",
                    `flex items-center gap-1 rounded px-2 py-0.5 text-[10px] font-medium ${RUN_PRIMARY} disabled:opacity-40 ${
                      node.genStatus === "failed" && !fb.flash ? RUN_FAILED_OUTLINE : ""
                    }`,
                  )
            }
            title={
              aiCompleted
                ? "AI 续写结果已填入上方输入框（手动编辑后恢复默认，或点击重新续写）"
                : "让 AI 观察尾帧与前段提示词，自动生成下一段续写词"
            }
          >
            {aiCompleted && !running ? (
              <>
                <IconCheck size={10} />
                已填入
              </>
            ) : running ? (
              <>
                <RunSpinner size={10} />
                续写中{elapsed >= 1 ? ` ${elapsed}s` : "…"}
              </>
            ) : (
              "AI 续写"
            )}
          </button>
        </div>
        <div className="mb-0.5 flex items-center justify-between gap-1 border-t border-[var(--border)]/50 pt-1">
          <span className="font-medium text-[var(--text)]/80">输出预览</span>
          {(!node.prompt.trim() || (audioCues && !node.prompt.includes(audioCues))) ? (
            <button
              type="button"
              onClick={() => {
                setAiCompleted(false);
                onPatchNode?.(node.id, {
                  prompt: node.prompt.trim()
                    ? `${node.prompt.trim()}，${audioCues}`
                    : previewPrompt,
                });
              }}
              className="shrink-0 rounded border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--text)] hover:border-[var(--accent)] hover:text-[var(--accent)]"
            >
              {node.prompt.trim() ? "追加声音词" : "填入编辑"}
            </button>
          ) : null}
        </div>
        <p className="line-clamp-3 break-words select-text" title={previewPrompt}>
          {previewPrompt}
        </p>
      </div>
      {node.genStatus === "failed" && node.genError ? (
        <p className="shrink-0 truncate rounded border border-red-500/40 bg-red-500/10 px-2 py-1 text-[10px] text-red-400" title={node.genError}>
          {node.genError}
        </p>
      ) : null}
      {videoInput && downstreamVideo && onMergeRelayVideos ? (
        <button
          type="button"
          onClick={() => onMergeRelayVideos([videoInput, downstreamVideo])}
          onPointerDown={stopPd}
          className="flex shrink-0 items-center justify-center gap-1 rounded-md bg-emerald-600 px-2 py-1 text-[11px] font-medium text-white transition-colors hover:bg-emerald-500 active:brightness-95"
          title={`合并「${videoInput.title}」与「${downstreamVideo.title}」（自动裁掉接缝重复首帧）`}
        >
          与前段去重帧拼接
        </button>
      ) : hasWorkflowOutput ? (
        <p className="shrink-0 rounded bg-[var(--surface-2)] px-2 py-1 text-[11px] leading-4 text-[var(--dim)]">
          已连接工作流 · 运行右侧工作流时自动提取尾帧并注入提示词
        </p>
      ) : (
        <p className="shrink-0 rounded border border-dashed border-[var(--border)] bg-[var(--surface-2)] px-2 py-1.5 text-[11px] leading-4 text-[var(--dim)]">
          请从右侧拖线连入 ComfyUI 工作流节点，运行工作流时自动提取尾帧并注入续接提示词
        </p>
      )}
    </>
  );
}

/** The compact controls ON the tool node card (the upper half of the
 * spec sheets). Runs go through the same runToolNode path as before;
 * every control stops pointer-down propagation so pressing it never
 * starts a node drag. */
export function ToolNodeBody({
  node,
  inputs,
  generating,
  feedback,
  hasWorkflowOutput = false,
  downstreamVideo = null,
  onPatchNode,
  onRun,
  onMergeRelayVideos,
}: {
  node: CanvasNode;
  inputs: CanvasNode[];
  generating: boolean;
  feedback?: NodeRunFeedback;
  hasWorkflowOutput?: boolean;
  downstreamVideo?: CanvasNode | null;
  onPatchNode?: (id: string, patch: Partial<CanvasNode>) => void;
  onRun: (node: CanvasNode, options?: ToolRunOptions) => void;
  onMergeRelayVideos?: (videos: CanvasNode[]) => void;
}) {
  const { opts, patch } = useToolOptions(node.id);
  const { data: localAgentCfg } = useQuery({
    queryKey: ["local-agent-config"],
    queryFn: async () => {
      try {
        const r = await fetch("/local_agent/config");
        if (!r.ok) return null;
        return (await r.json()) as {
          active_profile?: string;
          profiles?: Record<
            string,
            { name?: string; model?: string; provider?: string; selected_models?: string[] }
          >;
        };
      } catch {
        return null;
      }
    },
    enabled: node.type === "llm-prompt",
    staleTime: 30_000,
  });
  const { data: localAgentSkills } = useQuery({
    queryKey: ["local-agent-skills"],
    queryFn: async () => {
      try {
        const r = await fetch("/agent/skills?scope=canvas");
        if (!r.ok) return [] as { name: string; description?: string; always?: boolean }[];
        const d = (await r.json()) as { skills?: { name: string; description?: string; always?: boolean }[] };
        return Array.isArray(d.skills) ? d.skills : [];
      } catch {
        return [] as { name: string; description?: string; always?: boolean }[];
      }
    },
    enabled: node.type === "llm-prompt",
    staleTime: 30_000,
  });
  const fb = feedback ?? EMPTY_RUN_FEEDBACK;
  // A run is live from the local click (feedback.activeKey) — not
  // only once the server's genStatus lands — so the buttons react
  // in the same frame as the press.
  const running =
    generating ||
    node.genStatus === "working" ||
    node.genStatus === "queued" ||
    fb.activeKey != null;
  const elapsed = useElapsedSeconds(
    msOf(node.genStartedAt) ?? fb.startedAt,
    running,
  );
  if (!isToolNodeType(node.type)) return null;
  /** Lifecycle classes for the run button named `key`: the running
   * one gets the sweeping dynamic orange + spinner treatment, a
   * settled one flashes green/red, siblings dim while a run lives. */
  const runBtnClass = (key: string, base: string) => {
    if (fb.flash && (fb.flash.key === key || fb.flash.key == null)) {
      return `${base} ${fb.flash.kind === "done" ? RUN_DONE : RUN_FAILED}`;
    }
    if (fb.activeKey === key) return `${base} ${RUN_RUNNING}`;
    if (running) return `${base} ${RUN_SIBLING_DIM}`;
    return base;
  };
  /** Button content for the run button named `key`: a check during
   * the done flash, a spinner while it is the running one. */
  const runBtnContent = (key: string, label: string) => {
    if (
      fb.flash?.kind === "done" &&
      (fb.flash.key === key || fb.flash.key == null)
    ) {
      return (
        <>
          <IconCheck size={12} />
          完成
        </>
      );
    }
    if (fb.activeKey === key) {
      return (
        <>
          <RunSpinner size={11} />
          {label}
        </>
      );
    }
    return label;
  };
  const framesOptions = (framesAction: FramesAction): ToolRunOptions => ({
    framesAction,
    grid: opts.grid,
    firstOffsetSec: parseSec(opts.firstOffset, 0),
    lastOffsetSec: parseSec(opts.lastOffset, 0.04),
  });
  const videoInput = inputs.find((n) => n.type === "video");
  const audioInput = inputs.find((n) => n.type === "audio");
  const imageInput = inputs.find((n) => n.type === "image" && Boolean(n.mediaUrl));
  const stopPd = (e: React.PointerEvent) => e.stopPropagation();
  const chipBtn = (active: boolean) =>
    `rounded-md px-1.5 py-1 text-[11px] ${
      active
        ? "bg-[var(--accent)] font-medium text-[var(--accent-ink)]"
        : "bg-[var(--surface-3)] text-[var(--dim)] hover:text-[var(--text)]"
    }`;
  const actionBtn = `flex flex-1 items-center justify-center gap-1 rounded-md px-1.5 py-1 text-xs ${RUN_PRIMARY} disabled:opacity-40`;
  const hint = (
    <p className="text-[11px] leading-4 text-[var(--dim)]">
      {TOOL_INPUT_HINT[node.type]}
    </p>
  );

  return (
    // No data-node-media here: clicks on the card's non-control
    // areas must still select the node and open the panel below it
    // (the gesture layer returns early inside media regions). Every
    // control stops pointer-down propagation itself, so pressing a
    // button/input never starts a node drag either.
    <div
      data-canvas-no-zoom
      data-text-scroll
      style={{ touchAction: "pan-y" }}
      onPointerDown={(e) => {
        if (
          e.target === e.currentTarget &&
          e.clientX >= e.currentTarget.getBoundingClientRect().left + e.currentTarget.clientWidth
        ) {
          e.stopPropagation();
        }
      }}
      className="node-scroll flex h-full min-h-0 flex-col gap-1.5 overflow-y-auto px-2.5 pb-2"
    >
      {node.type === "video-frames" ? (
        <>
          <div className="flex gap-1">
            <button
              type="button"
              onClick={() => onRun(node, framesOptions("first"))}
              onPointerDown={stopPd}
              disabled={running}
              className={runBtnClass("frames:first", actionBtn)}
              aria-label="取首帧"
            >
              {runBtnContent("frames:first", "取首帧")}
            </button>
            <button
              type="button"
              onClick={() => onRun(node, framesOptions("last"))}
              onPointerDown={stopPd}
              disabled={running}
              className={runBtnClass("frames:last", actionBtn)}
              aria-label="取尾帧"
            >
              {runBtnContent("frames:last", "取尾帧")}
            </button>
            <button
              type="button"
              onClick={() => onRun(node, framesOptions("grid"))}
              onPointerDown={stopPd}
              disabled={running}
              className={runBtnClass("frames:grid", actionBtn)}
              aria-label="生成抽帧表"
            >
              {runBtnContent("frames:grid", "抽帧表")}
            </button>
          </div>
          <div
            className="flex flex-wrap items-center gap-1"
            role="group"
            aria-label="抽帧表格数"
          >
            <span className="mr-0.5 text-[11px] text-[var(--dim)]">格数</span>
            {FRAME_GRID_OPTIONS.map((o) => (
              <button
                key={o.grid}
                type="button"
                onClick={() => patch({ grid: o.grid })}
                onPointerDown={stopPd}
                className={chipBtn(opts.grid === o.grid)}
                aria-pressed={opts.grid === o.grid}
                aria-label={`格数 ${o.label}`}
              >
                {o.label}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[var(--dim)]">
            <label className="flex items-center gap-1">
              首帧
              <input
                type="number"
                min={0}
                step={0.1}
                value={opts.firstOffset}
                onChange={(e) => patch({ firstOffset: e.target.value })}
                onPointerDown={stopPd}
                className="w-14 rounded border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-0.5 text-[11px] text-[var(--text)]"
                aria-label="首帧偏移（秒）"
              />
              秒
            </label>
            <label className="flex items-center gap-1">
              尾帧倒推
              <input
                type="number"
                min={0}
                step={0.01}
                value={opts.lastOffset}
                onChange={(e) => patch({ lastOffset: e.target.value })}
                onPointerDown={stopPd}
                className="w-14 rounded border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-0.5 text-[11px] text-[var(--text)]"
                aria-label="尾帧倒推（秒）"
              />
              秒
            </label>
          </div>
          {hint}
        </>
      ) : node.type === "video-relay" ? (
        <VideoRelayBody
          node={node}
          inputs={inputs}
          videoInput={videoInput}
          downstreamVideo={downstreamVideo}
          hasWorkflowOutput={hasWorkflowOutput}
          running={running}
          elapsed={elapsed}
          fb={fb}
          runBtnClass={runBtnClass}
          onPatchNode={onPatchNode}
          onRun={onRun}
          onMergeRelayVideos={onMergeRelayVideos}
        />
      ) : node.type === "video-compose" ? (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => onRun(node, { loopAudio: opts.loopAudio })}
              onPointerDown={stopPd}
              disabled={running}
              className={runBtnClass(
                "compose",
                `flex items-center gap-1.5 rounded-md px-2 py-1 text-xs ${RUN_PRIMARY} disabled:opacity-40 ${
                  node.genStatus === "failed" && !fb.flash
                    ? RUN_FAILED_OUTLINE
                    : ""
                }`,
              )}
              aria-label="合成新视频"
            >
              {fb.flash?.kind === "done" && fb.flash.key === "compose" ? (
                <>
                  <IconCheck size={12} />
                  完成
                </>
              ) : running ? (
                <>
                  <RunSpinner size={11} />
                  合成中{elapsed >= 1 ? ` ${elapsed}s` : "…"}
                </>
              ) : (
                "合成新视频"
              )}
            </button>
            <label
              className="flex cursor-pointer items-center gap-1.5 text-[11px] text-[var(--dim)]"
              onPointerDown={stopPd}
            >
              <input
                type="checkbox"
                checked={opts.loopAudio}
                onChange={(e) => patch({ loopAudio: e.target.checked })}
                className="h-3.5 w-3.5 accent-(--accent)"
                aria-label="音频不足时循环"
              />
              音频不足时循环
            </label>
          </div>
          <p
            className="truncate text-[11px] text-[var(--dim)]"
            title={`视频 ${videoInput ? videoInput.title : "未连入"} | 音频 ${audioInput ? audioInput.title : "未连入"}`}
          >
            视频 {videoInput ? "✓" : "×"} | 音频 {audioInput ? "✓" : "×"}
          </p>
          <p className="text-[11px] leading-4 text-[var(--dim)]">
            原视频静音，换成选中的音频（时长短会自动循环）。
          </p>
          <p className="text-[11px] leading-4 text-[var(--dim)]">
            v1.2.1 · 本地 ffmpeg
          </p>
        </>
      ) : node.type === "audio-extract" ? (
        <>
          <div>
            <button
              type="button"
              onClick={() => onRun(node, undefined)}
              onPointerDown={stopPd}
              disabled={running}
              className={runBtnClass(
                "extract",
                `flex items-center gap-1.5 rounded-md px-2 py-1 text-xs ${RUN_PRIMARY} disabled:opacity-40 ${
                  node.genStatus === "failed" && !fb.flash
                    ? RUN_FAILED_OUTLINE
                    : ""
                }`,
              )}
              aria-label="提取音频"
            >
              {fb.flash?.kind === "done" && fb.flash.key === "extract" ? (
                <>
                  <IconCheck size={12} />
                  完成
                </>
              ) : running ? (
                <>
                  <RunSpinner size={11} />
                  提取中{elapsed >= 1 ? ` ${elapsed}s` : "…"}
                </>
              ) : (
                "提取音频"
              )}
            </button>
          </div>
          {hint}
        </>
      ) : node.type === "image-mask" ? (
        <>
          <div className="flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={() => onRun(node, undefined)}
              onPointerDown={stopPd}
              disabled={running || !imageInput}
              className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs ${RUN_PRIMARY} disabled:opacity-40`}
              aria-label={node.mediaUrl ? "编辑蒙版" : "绘制蒙版"}
            >
              {node.mediaUrl ? "编辑蒙版" : "绘制蒙版"}
            </button>
            <span className="truncate text-[11px] text-[var(--dim)]">
              {imageInput ? `原图：${imageInput.title}` : "未连入图片"}
            </span>
          </div>
          {node.mediaUrl ? (
            <div className="min-h-0 flex-1 overflow-hidden rounded-md border border-[var(--border)] bg-black/50">
              <img
                src={node.mediaUrl}
                alt={node.title}
                className="h-full w-full object-contain"
                draggable={false}
              />
            </div>
          ) : (
            hint
          )}
        </>
      ) : node.type === "llm-prompt" ? (
        (() => {
          const imgCount = inputs.filter((n) => n.type === "image" || n.type === "image-mask" || n.type === "video").length;
          const txtCount = inputs.filter((n) => n.type === "text" || n.type === "sticky-note").length;
          let parsedCfg: {
            mode?: string;
            profileId?: string;
            skillNames?: string[];
            threeViewPreset?: "normal" | "ghost";
            prompts?: Record<string, string>;
          } = {};
          const rawContent = (node.content ?? "").trim();
          if (rawContent.startsWith("{")) {
            try {
              const obj = JSON.parse(rawContent);
              if (obj && typeof obj === "object") parsedCfg = obj;
            } catch {
              // ignore malformed json
            }
          } else if (
            rawContent === "reverse" ||
            rawContent === "expand" ||
            rawContent === "three-view" ||
            rawContent === "custom"
          ) {
            parsedCfg.mode = rawContent;
          }
          const mode =
            parsedCfg.mode === "reverse" ||
            parsedCfg.mode === "expand" ||
            parsedCfg.mode === "three-view" ||
            parsedCfg.mode === "custom"
              ? parsedCfg.mode
              : imgCount > 0
                ? "reverse"
                : "expand";
          const threeViewPreset: "normal" | "ghost" =
            parsedCfg.threeViewPreset === "ghost" ? "ghost" : "normal";
          const profileId = parsedCfg.profileId ?? "";
          const skillNames = Array.isArray(parsedCfg.skillNames) ? parsedCfg.skillNames : [];
          const promptsByMode: Record<string, string> =
            parsedCfg.prompts && typeof parsedCfg.prompts === "object"
              ? { ...parsedCfg.prompts }
              : {};
          const activePrompt =
            promptsByMode[mode] !== undefined ? promptsByMode[mode] : (node.prompt ?? "");
          const saveLlmCfg = (next: {
            mode?: string;
            profileId?: string;
            skillNames?: string[];
            threeViewPreset?: "normal" | "ghost";
            prompt?: string;
          }) => {
            const nextMode = next.mode ?? mode;
            const nextPrompts: Record<string, string> = {
              ...promptsByMode,
              [mode]: activePrompt,
            };
            if (next.prompt !== undefined) {
              nextPrompts[nextMode] = next.prompt;
            }
            const nextPromptValue = nextPrompts[nextMode] ?? "";
            onPatchNode?.(node.id, {
              content: JSON.stringify({
                mode: nextMode,
                profileId: next.profileId !== undefined ? next.profileId : profileId,
                skillNames: next.skillNames !== undefined ? next.skillNames : skillNames,
                threeViewPreset: next.threeViewPreset ?? threeViewPreset,
                prompts: nextPrompts,
              }),
              prompt: nextPromptValue,
            });
          };
          const profileEntries = Object.entries(localAgentCfg?.profiles ?? {});
          const modelChoices = profileEntries.flatMap(([id, p]) => {
            const models =
              Array.isArray(p.selected_models) && p.selected_models.length > 0
                ? p.selected_models
                : [p.model || ""];
            return models.map((m) => {
              const value = models.length === 1 && !p.selected_models?.length ? id : m ? `${id}::${m}` : id;
              const baseLabel = p.name || m || id;
              const label = m && p.name && p.name !== m ? `${p.name} (${m})` : baseLabel;
              return { value, label, pid: id, model: m };
            });
          });
          const activePid = localAgentCfg?.active_profile || profileEntries[0]?.[0] || "";
          const effectiveProfileId =
            (profileId && modelChoices.some((c) => c.value === profileId)
              ? profileId
              : profileId && modelChoices.find((c) => c.pid === profileId)?.value) ??
            (modelChoices.find((c) => c.pid === activePid)?.value || modelChoices[0]?.value || "");
          const skills = localAgentSkills ?? [];
          return (
            <>
              <div className="flex flex-wrap items-center justify-between gap-1">
                <div className="flex flex-wrap items-center gap-1">
                  {(
                    [
                      ["reverse", "反推"],
                      ["expand", "扩写"],
                      ["three-view", "三视图"],
                      ["custom", "技能/自定义"],
                    ] as const
                  ).map(([k, label]) => (
                    <button
                      key={k}
                      type="button"
                      onPointerDown={stopPd}
                      onClick={() => saveLlmCfg({ mode: k })}
                      className={chipBtn(mode === k)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                <span className="text-[10px] text-[var(--dim)]">
                  {imgCount > 0 || txtCount > 0 ? `已连 ${imgCount}图 ${txtCount}文` : "无上游输入"}
                </span>
              </div>
              {modelChoices.length > 0 ? (
                <select
                  value={effectiveProfileId}
                  onPointerDown={stopPd}
                  onChange={(e) => saveLlmCfg({ profileId: e.target.value })}
                  className="w-full rounded border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-0.5 text-[11px] text-[var(--text)]"
                  aria-label="选择模型"
                >
                  {modelChoices.map((c) => (
                    <option key={c.value} value={c.value}>
                      {c.label}
                    </option>
                  ))}
                </select>
              ) : null}
              {mode === "three-view" ? (
                <div className="flex items-center gap-1">
                  {(
                    [
                      ["normal", "正常模版 · 16:9"],
                      ["ghost", "幽灵模版 · 16:9"],
                    ] as const
                  ).map(([preset, label]) => (
                    <button
                      key={preset}
                      type="button"
                      onPointerDown={stopPd}
                      onClick={() => saveLlmCfg({ threeViewPreset: preset })}
                      className={chipBtn(threeViewPreset === preset)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              ) : null}
              {skills.length > 0 && mode !== "three-view" ? (
                <select
                  value={skillNames[0] ?? ""}
                  onPointerDown={stopPd}
                  onChange={(e) =>
                    saveLlmCfg({ skillNames: e.target.value ? [e.target.value] : [] })
                  }
                  className="w-full rounded border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-0.5 text-[11px] text-[var(--text)]"
                  aria-label="选择技能"
                >
                  <option value="">不使用技能（默认）</option>
                  {skills.map((s) => (
                    <option key={s.name} value={s.name} title={s.description || s.name}>
                      /{s.name}
                    </option>
                  ))}
                </select>
              ) : null}
              <textarea
                value={activePrompt}
                onPointerDown={stopPd}
                onChange={(e) => saveLlmCfg({ prompt: e.target.value })}
                placeholder={
                  mode === "reverse"
                    ? "可选补充要求，如：输出英文电影镜头提示词…"
                    : mode === "expand"
                      ? "输入简短画面想法，或连入左侧文本节点…"
                      : mode === "three-view"
                        ? "可选补充角色特征，默认套用 16:9 三视图模版…"
                        : "输入自定义指令，或配合上方 Skill 使用…"
                }
                rows={3}
                className="min-h-[36px] w-full flex-1 resize-none rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-2 py-1.5 text-xs leading-4 text-[var(--text)] outline-none focus:border-[var(--accent)]"
              />
              <button
                type="button"
                onClick={() => onRun(node, undefined)}
                onPointerDown={stopPd}
                disabled={running}
                className={runBtnClass(
                  "llm",
                  `flex shrink-0 items-center justify-center gap-1.5 rounded-md px-2 py-1 text-xs ${RUN_PRIMARY} disabled:opacity-40 ${
                    node.genStatus === "failed" && !fb.flash ? RUN_FAILED_OUTLINE : ""
                  }`,
                )}
                aria-label="生成提示词"
              >
                {fb.flash?.kind === "done" ? (
                  <>
                    <IconCheck size={12} />
                    已生成文本卡片
                  </>
                ) : running ? (
                  <>
                    <RunSpinner size={11} />
                    生成中{elapsed >= 1 ? ` ${elapsed}s` : "…"}
                  </>
                ) : (
                  "生成提示词"
                )}
              </button>
            </>
          );
        })()
      ) : null}
    </div>
  );
}
