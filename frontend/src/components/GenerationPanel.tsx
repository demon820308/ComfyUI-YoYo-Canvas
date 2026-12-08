import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import {
  IconBookOpen,
  IconMaximize,
  IconMinimize,
  IconPlus,
  IconX,
  NODE_TYPE_ICON,
} from "../icons";
import {
  NODE_TYPE_LABEL,
  type CanvasNode,
  type ReferenceInfo,
} from "../types";
import { classifyMaskFromUpstreams } from "./mask-helpers";

/** Pure-local prompt & references editor for image / video / audio nodes.
 * No cloud/Muse dispatch: media nodes store prompt notes & references and
 * feed into ComfyUI workflow nodes or local FFmpeg/Pillow tools. */
export function GenerationPanel({
  node,
  references,
  candidates,
  inputsByNodeId,
  onPatch,
  onDisconnect,
  onConnectNode,
}: {
  node: CanvasNode;
  references: ReferenceInfo[];
  candidates: CanvasNode[];
  inputsByNodeId?: Map<string, CanvasNode[]>;
  onPatch: (patch: Partial<CanvasNode>) => void;
  onDisconnect: (edgeId: string) => void;
  onConnectNode: (nodeId: string) => void;
}) {
  const mode = node.type === "video" ? "video" : node.type === "audio" ? "audio" : "image";
  const maskCandidateRef =
    mode === "image"
      ? references.find((r) => r.node.type === "image-mask") ?? null
      : null;
  const maskUpstreams = maskCandidateRef
    ? inputsByNodeId?.get(maskCandidateRef.node.id) ?? []
    : [];
  const { maskRef } = classifyMaskFromUpstreams(
    mode === "image" ? references : [],
    maskUpstreams,
  );

  const [expanded, setExpanded] = useState(false);
  const [showPicker, setShowPicker] = useState(false);
  const [showPrompts, setShowPrompts] = useState(false);
  const promptRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    const el = promptRef.current;
    if (!el) return;
    if (expanded) {
      el.style.height = "";
      return;
    }
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 240)}px`;
  }, [node.id, node.prompt, expanded]);

  // Auto-fill prompt once when a text/sticky-note is connected into an empty prompt
  const connectedText = references
    .filter((r) => r.node.type === "text" || r.node.type === "sticky-note")
    .map((r) => r.node.content.trim())
    .filter(Boolean)
    .join("\n");
  const autoFilledKeyRef = useRef<string>("");
  useEffect(() => {
    if (!connectedText) {
      autoFilledKeyRef.current = "";
      return;
    }
    const key = `${node.id}:${connectedText}`;
    if (autoFilledKeyRef.current === key) return;
    autoFilledKeyRef.current = key;
    if (!node.prompt.trim()) {
      onPatch({ prompt: connectedText });
    }
  }, [node.id, node.prompt, connectedText, onPatch]);

  const promptsQuery = useQuery({
    queryKey: ["prompts"],
    queryFn: () => api.listPrompts({}),
    enabled: showPrompts,
  });
  const savedPrompts = promptsQuery.data?.prompts ?? [];

  const connectedIds = new Set(references.map((r) => r.node.id));
  const pickable = candidates.filter(
    (c) =>
      c.id !== node.id &&
      !connectedIds.has(c.id) &&
      c.type !== "group" &&
      c.type !== "workflow",
  );

  const placeholder =
    mode === "video"
      ? "记录视频提示词或分镜说明（可连入右侧 Comfyui工作流节点）…"
      : mode === "audio"
        ? "记录音频提示词或配乐备注（可连入右侧 Comfyui工作流节点）…"
        : "记录图片提示词或画面备注（可连入右侧 Comfyui工作流节点）…";

  return (
    <div className="flex flex-col gap-2.5">
      {/* References strip */}
      <div>
        <div className="mb-1 flex items-center justify-between">
          <span className="text-[11px] font-medium text-[var(--dim)]">参考内容</span>
          <span className="text-[11px] text-[var(--dim)]">
            {references.length ? `${references.length} 个` : "无"}
          </span>
        </div>
        <div className="flex items-center gap-2 overflow-x-auto pb-1">
          {references.map((ref) => {
            const Icon = NODE_TYPE_ICON[ref.node.type];
            const thumb =
              ref.node.type === "image" || ref.node.type === "image-mask"
                ? ref.node.mediaUrl
                : ref.node.type === "video"
                  ? ref.node.posterUrl
                  : null;
            return (
              <div
                key={`${ref.edgeId}:${ref.node.id}`}
                className="group/ref relative h-12 w-12 shrink-0 overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--surface-3)]"
                title={ref.node.title}
              >
                {thumb ? (
                  <img src={thumb} alt={ref.node.title} className="h-full w-full object-cover" />
                ) : (
                  <span className="flex h-full w-full flex-col items-center justify-center gap-0.5 text-[var(--dim)]">
                    {Icon ? <Icon size={16} /> : null}
                    <span className="max-w-full truncate px-0.5 text-[9px]">
                      {NODE_TYPE_LABEL[ref.node.type]}
                    </span>
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => onDisconnect(ref.edgeId)}
                  className="absolute right-0 top-0 flex h-4 w-4 items-center justify-center rounded-full bg-black/70 text-white opacity-0 transition-opacity hover:bg-black focus-visible:opacity-100 group-hover/ref:opacity-100"
                  aria-label={`断开参考 ${ref.node.title}`}
                >
                  <IconX size={10} />
                </button>
              </div>
            );
          })}
          <button
            type="button"
            onClick={() => setShowPicker((v) => !v)}
            className="flex h-12 w-12 shrink-0 items-center justify-center rounded-lg border border-dashed border-[var(--border)] text-[var(--dim)] hover:border-[var(--accent)] hover:text-[var(--accent)]"
            aria-label="添加参考节点"
            title="连接画布中的其他节点作为参考"
          >
            <IconPlus size={16} />
          </button>
        </div>
        {showPicker ? (
          <div className="mt-1.5 max-h-36 overflow-y-auto rounded-lg border border-[var(--border)] bg-[var(--surface-2)] p-1.5">
            {pickable.length === 0 ? (
              <p className="px-2 py-1 text-xs text-[var(--dim)]">画布上没有可连入的节点</p>
            ) : (
              pickable.map((c) => (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => {
                    onConnectNode(c.id);
                    setShowPicker(false);
                  }}
                  className="flex w-full items-center justify-between rounded px-2 py-1 text-left text-xs hover:bg-[var(--hover)]"
                >
                  <span className="truncate">{c.title}</span>
                  <span className="ml-2 shrink-0 text-[10px] text-[var(--dim)]">
                    {NODE_TYPE_LABEL[c.type]}
                  </span>
                </button>
              ))
            )}
          </div>
        ) : null}
      </div>

      {maskRef ? (
        <p className="rounded-lg border border-[var(--border)] bg-[var(--surface-2)] px-2.5 py-1.5 text-[11px] text-[var(--dim)]">
          已连入蒙版节点「{maskRef.node.title}」：可将原图与蒙版节点分别连入右侧「Comfyui工作流」的图像与遮罩端口。
        </p>
      ) : null}

      {/* Prompt textarea */}
      <textarea
        ref={promptRef}
        value={node.prompt}
        onChange={(e) => onPatch({ prompt: e.target.value })}
        placeholder={placeholder}
        rows={expanded ? 8 : 3}
        aria-label="提示词"
        className={`w-full resize-none rounded-lg border border-[var(--border)] bg-[var(--surface-2)] px-2.5 py-2 text-sm leading-6 outline-none placeholder:text-[var(--dim)] focus:border-[var(--accent)] ${
          expanded ? "min-h-[200px]" : "min-h-[72px] max-h-[240px]"
        }`}
      />

      {/* Bottom utility bar */}
      <div className="flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="flex h-7 items-center gap-1 rounded-md border border-[var(--border)] px-2 text-xs text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
          aria-label={expanded ? "收起输入框" : "展开输入框"}
        >
          {expanded ? <IconMinimize size={13} /> : <IconMaximize size={13} />}
          <span>{expanded ? "收起" : "展开"}</span>
        </button>
        <div className="relative">
          <button
            type="button"
            onClick={() => setShowPrompts((v) => !v)}
            className="flex h-7 items-center gap-1 rounded-md border border-[var(--border)] px-2 text-xs text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
          >
            <IconBookOpen size={13} />
            <span>提示词库</span>
          </button>
          {showPrompts ? (
            <div className="absolute bottom-[calc(100%+6px)] left-0 z-50 max-h-48 w-64 overflow-y-auto rounded-lg border border-[var(--border)] bg-[var(--surface)] p-1.5 shadow-[var(--shadow)]">
              {savedPrompts.length === 0 ? (
                <p className="px-2 py-1.5 text-xs text-[var(--dim)]">提示词库为空</p>
              ) : (
                savedPrompts.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => {
                      const next = node.prompt.trim()
                        ? `${node.prompt.trim()}\n${p.content}`
                        : p.content;
                      onPatch({ prompt: next });
                      setShowPrompts(false);
                    }}
                    className="flex w-full flex-col rounded px-2 py-1.5 text-left hover:bg-[var(--hover)]"
                  >
                    <span className="truncate text-xs font-medium">{p.title}</span>
                    <span className="line-clamp-2 text-[11px] text-[var(--dim)]">{p.content}</span>
                  </button>
                ))
              )}
            </div>
          ) : null}
        </div>
        <span className="ml-auto text-[11px] text-[var(--dim)]">
          纯本地模式 · 连入 Comfyui工作流节点执行生成
        </span>
      </div>
    </div>
  );
}
