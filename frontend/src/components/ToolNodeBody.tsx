// The tool node card body （视频抽帧 / 提取音频 / 视频配乐 / 逆推
// 提示词）: the compact controls on the card itself, plus the
// per-node tool options state that the card and the 说明 panel
// (ToolPanel.tsx) share — option choices persist as a page
// preference (localStorage), like the image quick-tools config.

import { useEffect, useState } from "react";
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
import { isToolNodeType } from "../node-utils";

export type ToolRunOptions = {
  framesAction?: FramesAction;
  grid?: FrameGrid;
  firstOffsetSec?: number;
  lastOffsetSec?: number;
  loopAudio?: boolean;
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

const AUDIO_CUE_RE =
  /(?:声音|音色|嗓音|女声|男声|童声|口音|语调|语速|旁白|配音|台词|说话|音乐|配乐|BGM|背景音|环境音|音效|voice|vocal|tone|timbre|accent|music|bgm|sound|audio|sfx|dialogue|narrator)/i;

const STRUCTURED_KEY_RE =
  /^(?:[-*•]\s*)?["']?[a-zA-Z][a-zA-Z0-9_-]{1,32}["']?\s*[:=]\s*/;
const CJK_RE = /[\u4e00-\u9fff]/;
const LATIN_RE = /[A-Za-z]/;

function truncateAtBoundary(text: string, maxLen: number): string {
  if (text.length <= maxLen) return text;
  const cut = text.slice(0, maxLen);
  for (const sep of ["。", "；", ". ", "; ", " "]) {
    const idx = cut.lastIndexOf(sep);
    if (idx >= Math.floor(maxLen / 2)) {
      const end = sep === "。" || sep === "；" ? idx + 1 : idx;
      return cut.slice(0, end).replace(/[ ,;；，]+$/, "");
    }
  }
  return cut.replace(/[ ,;；，]+$/, "");
}

function isEnglishDominant(text: string): boolean {
  return Boolean(text) && LATIN_RE.test(text) && !CJK_RE.test(text);
}

export function extractAudioCues(prevPrompt: string, maxLen = 480): string {
  const raw = prevPrompt.trim();
  if (!raw) return "";
  const parts = raw
    .split(/[\n。；;，]+/)
    .map((p) => p.trim())
    .filter(Boolean);
  const picked: string[] = [];
  const seen = new Set<string>();
  for (const p of parts) {
    if (!AUDIO_CUE_RE.test(p)) continue;
    const cleaned = p.replace(STRUCTURED_KEY_RE, "").replace(/^["'`\s]+|["'`\s]+$/g, "");
    if (cleaned && !seen.has(cleaned)) {
      seen.add(cleaned);
      picked.push(cleaned);
    }
  }
  if (picked.length === 0) return "";
  const joiner = isEnglishDominant(raw) ? "; " : "；";
  let out = "";
  for (const seg of picked) {
    const cand = out ? `${out}${joiner}${seg}` : seg;
    if (cand.length <= maxLen) {
      out = cand;
    } else if (!out) {
      out = truncateAtBoundary(seg, maxLen);
      break;
    } else {
      break;
    }
  }
  return out;
}

export function buildVideoRelayPreviewPrompt(ownPrompt: string, prevVideoPrompt = ""): string {
  const own = ownPrompt.trim();
  const audioCues = extractAudioCues(prevVideoPrompt);
  const useEn = isEnglishDominant(own || prevVideoPrompt);
  if (useEn) {
    const audioClause =
      audioCues && !own.includes(audioCues) ? `Audio continuity: ${audioCues}. ` : "";
    if (own) {
      const sep = /[.!?。！？]$/.test(own) ? "" : ".";
      return `Continue seamlessly from the reference last frame: ${own}${sep} ${audioClause}Maintain consistent character appearance, voice timbre, lighting, style, and ambient sound without abrupt cuts.`;
    }
    return `Continue seamlessly from the reference last frame, preserving composition, character appearance, lighting, and scene. ${audioClause}Evolve subtle motion and camera movement naturally without repeating completed actions or abrupt cuts.`;
  }
  const audioClause = audioCues && !own.includes(audioCues) ? `声音延续：${audioCues}。` : "";
  if (own) {
    const sep = /[。！？.!?]$/.test(own) ? "" : "。";
    return `紧接参考图（原视频尾帧）画面自然续接：${own}${sep}${audioClause}保持人物外观、声音音色、画风、光影与环境音效连贯一致。`;
  }
  return `紧接参考图（原视频尾帧）的画面构图、人物外观、声音音色、光影色调与场景，${audioClause}顺畅自然地延续当前状态并继续演绎后续细微动作与镜头运动，保持画面与声音连贯、节奏自然，不要重复前段已完成的动作，也不要突兀跳切。`;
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
  onPatchNode,
  onRun,
}: {
  node: CanvasNode;
  inputs: CanvasNode[];
  generating: boolean;
  feedback?: NodeRunFeedback;
  hasWorkflowOutput?: boolean;
  onPatchNode?: (id: string, patch: Partial<CanvasNode>) => void;
  onRun: (node: CanvasNode, options?: ToolRunOptions) => void;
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
        const r = await fetch("/agent/skills");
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
    <div className="flex h-full flex-col gap-1.5 px-2.5 pb-2">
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
        (() => {
          const previewPrompt = buildVideoRelayPreviewPrompt(node.prompt, videoInput?.prompt ?? "");
          const audioCues = extractAudioCues(videoInput?.prompt ?? "");
          return (
        <>
          <textarea
            value={node.prompt}
            onChange={(e) => onPatchNode?.(node.id, { prompt: e.target.value })}
            onPointerDown={stopPd}
            placeholder="续接提示词（留空则自动延续原视频）"
            rows={2}
            className="w-full flex-1 resize-none rounded border border-[var(--border)] bg-[var(--surface-2)] px-2 py-1 text-xs text-[var(--text)] placeholder:text-[var(--dim)] focus:border-[var(--accent)] focus:outline-none"
            aria-label="视频接力提示词"
          />
          <div
            onPointerDown={stopPd}
            className="rounded border border-[var(--border)]/70 bg-[var(--surface-2)]/70 px-2 py-1 text-[10px] leading-4 text-[var(--dim)]"
          >
            <div className="mb-0.5 flex items-center justify-between gap-1">
              <span className="font-medium text-[var(--text)]/80">
                传给后置的 Prompt 预览{audioCues ? "（含前置声音延续）" : ""}
              </span>
              <button
                type="button"
                onClick={() =>
                  onPatchNode?.(node.id, {
                    prompt: node.prompt.trim()
                      ? audioCues && !node.prompt.includes(audioCues)
                        ? `${node.prompt.trim()}，${audioCues}`
                        : node.prompt
                      : previewPrompt,
                  })
                }
                className="shrink-0 rounded bg-[var(--surface-3)] px-1.5 py-0.5 text-[10px] text-[var(--text)] hover:bg-[var(--accent)] hover:text-[var(--accent-ink)]"
              >
                {node.prompt.trim() && audioCues && !node.prompt.includes(audioCues)
                  ? "追加声音词"
                  : "填入编辑"}
              </button>
            </div>
            <p className="line-clamp-3 break-words select-text" title={previewPrompt}>
              {previewPrompt}
            </p>
          </div>
          {hasWorkflowOutput ? (
            <p className="rounded bg-[var(--surface-2)] px-2 py-1 text-[11px] leading-4 text-[var(--dim)]">
              已连接工作流 · 运行右侧工作流时自动提取尾帧并注入提示词
            </p>
          ) : (
            <p className="rounded border border-dashed border-[var(--border)] bg-[var(--surface-2)] px-2 py-1.5 text-[11px] leading-4 text-[var(--dim)]">
              请从右侧拖线连入 ComfyUI 工作流节点，运行工作流时自动提取尾帧并注入续接提示词
            </p>
          )}
          {hint}
        </>
          );
        })()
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
          let parsedCfg: { mode?: string; profileId?: string; skillNames?: string[] } = {};
          const rawContent = (node.content ?? "").trim();
          if (rawContent.startsWith("{")) {
            try {
              const obj = JSON.parse(rawContent);
              if (obj && typeof obj === "object") parsedCfg = obj;
            } catch {
              // ignore malformed json
            }
          } else if (rawContent === "reverse" || rawContent === "expand" || rawContent === "custom") {
            parsedCfg.mode = rawContent;
          }
          const mode =
            parsedCfg.mode === "reverse" || parsedCfg.mode === "expand"
              ? parsedCfg.mode
              : parsedCfg.mode === "three-view" || parsedCfg.mode === "custom"
                ? "three-view"
                : imgCount > 0
                  ? "reverse"
                  : "expand";
          const profileId = parsedCfg.profileId ?? "";
          const skillNames = Array.isArray(parsedCfg.skillNames) ? parsedCfg.skillNames : [];
          const saveLlmCfg = (next: {
            mode?: string;
            profileId?: string;
            skillNames?: string[];
            prompt?: string;
          }) => {
            onPatchNode?.(node.id, {
              content: JSON.stringify({
                mode: next.mode ?? mode,
                profileId: next.profileId !== undefined ? next.profileId : profileId,
                skillNames: next.skillNames !== undefined ? next.skillNames : skillNames,
              }),
              ...(next.prompt !== undefined ? { prompt: next.prompt } : {}),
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
                <div className="flex items-center gap-1">
                  {(
                    [
                      ["reverse", "反推"],
                      ["expand", "扩写"],
                      ["three-view", "生成三视图"],
                    ] as const
                  ).map(([k, label]) => (
                    <button
                      key={k}
                      type="button"
                      onPointerDown={stopPd}
                      onClick={() =>
                        saveLlmCfg({
                          mode: k,
                          ...(k === "reverse" ? { skillNames: [] } : {}),
                          ...(k === "three-view" && !(node.prompt ?? "").trim()
                            ? { prompt: "生成三视图人物设定卡 16:9" }
                            : {}),
                        })
                      }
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
              {(mode === "expand" || mode === "three-view") && skills.length > 0 ? (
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
                value={node.prompt ?? ""}
                onPointerDown={stopPd}
                onChange={(e) => onPatchNode?.(node.id, { prompt: e.target.value })}
                placeholder={
                  mode === "reverse"
                    ? "可选补充要求，如：输出英文电影镜头提示词…"
                    : mode === "expand"
                      ? "输入简短画面想法，或连入左侧文本节点…"
                      : "生成三视图人物设定卡 16:9"
                }
                rows={3}
                className="min-h-[54px] w-full flex-1 resize-none rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-2 py-1.5 text-xs leading-4 text-[var(--text)] outline-none focus:border-[var(--accent)]"
              />
              <button
                type="button"
                onClick={() => onRun(node, undefined)}
                onPointerDown={stopPd}
                disabled={running}
                className={runBtnClass(
                  "llm",
                  `flex items-center justify-center gap-1.5 rounded-md px-2 py-1 text-xs ${RUN_PRIMARY} disabled:opacity-40 ${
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
