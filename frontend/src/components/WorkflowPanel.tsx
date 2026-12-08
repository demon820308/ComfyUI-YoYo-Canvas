import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { CanvasNode, ReferenceInfo } from "../types";
import {
  computeResolutionPreview,
  formatPortDefault,
  matchesPortKind,
  numericInputStep,
  parseWorkflowContent,
  portKeyOf,
  resolveConnectedMediaSize,
  saveRememberedOutputs,
  type WorkflowNodeContent,
  type WorkflowSummary,
} from "./workflow-utils";
import { WidthHeightPresetBar } from "./WidthHeightPresetBar";

export function WorkflowPanel({
  node,
  references,
  onPatch,
  onDisconnect,
  onRun,
  busy,
}: {
  node: CanvasNode;
  references: ReferenceInfo[];
  onPatch: (patch: Partial<CanvasNode>) => void;
  onDisconnect: (edgeId: string) => void;
  onRun: () => void;
  busy: boolean;
}) {
  const { data } = useQuery({
    queryKey: ["yoyo-workflows"],
    queryFn: () => api.listWorkflows({}),
    staleTime: 10_000,
  });
  const workflows = (data?.workflows ?? []) as WorkflowSummary[];
  const cfg = useMemo(() => parseWorkflowContent(node.content), [node.content]);
  const selectedWf = useMemo(
    () => workflows.find((w) => w.id === cfg.workflowId) ?? null,
    [workflows, cfg.workflowId],
  );
  const [showAdvanced, setShowAdvanced] = useState(false);

  const inputs = useMemo(() => references.map((r) => r.node), [references]);
  const resolutionPreview = useMemo(() => {
    if (!selectedWf) return null;
    const arPort = selectedWf.ports.find((p) => p.role === "aspect_ratio");
    const mpPort = selectedWf.ports.find((p) => p.role === "megapixels");
    if (!arPort || !mpPort) return null;
    const arVal = String(cfg.values?.[portKeyOf(arPort)] ?? cfg.values?.[arPort.name] ?? arPort.defaultValue ?? "");
    const mpVal = Number(cfg.values?.[portKeyOf(mpPort)] ?? cfg.values?.[mpPort.name] ?? mpPort.defaultValue ?? 0);
    return computeResolutionPreview(arVal, mpVal);
  }, [selectedWf, cfg.values]);

  const saveCfg = (next: WorkflowNodeContent) => {
    onPatch({ content: JSON.stringify(next) });
  };

  if (!selectedWf) {
    return (
      <div className="space-y-2 text-xs text-[var(--dim)]">
        <p>尚未选择工作流。请在上方「Comfyui工作流」卡片内选择本地工作流、导入 JSON 或读取当前 ComfyUI 编辑器工作流。</p>
      </div>
    );
  }

  const mainPorts = selectedWf.ports.filter((p) => !p.advanced);
  const advPorts = selectedWf.ports.filter((p) => p.advanced);
  const enabledOutIds = new Set(
    cfg.enabledOutputs ??
      selectedWf.outputs
        .filter((o) => o.defaultEnabled !== false)
        .map((o) => o.nodeId),
  );

  const renderPortRow = (port: (typeof selectedWf.ports)[number]) => {
    const pk = portKeyOf(port);
    const candidates = inputs.filter((n) => matchesPortKind(n, port.kind));
    const boundId = cfg.bindings?.[pk] ?? cfg.bindings?.[port.name] ?? "";
    const directVal = cfg.values?.[pk] ?? cfg.values?.[port.name];
    const defaultStr = formatPortDefault(port);

    return (
      <div
        key={pk}
        className="flex flex-col gap-1 rounded-xl border border-[var(--border)] bg-[var(--surface-2)] p-2.5"
      >
        <div className="flex items-center justify-between gap-2">
          <span className="flex min-w-0 items-center gap-1.5">
            {port.nodeId ? (
              <span
                className="shrink-0 rounded bg-[var(--surface-3)] px-1 py-0.5 text-[10px] font-medium tabular-nums text-[var(--dim)]"
                title={`ComfyUI 节点 #${port.nodeId}`}
              >
                #{port.nodeId}
              </span>
            ) : null}
            <span className="truncate text-xs font-medium text-[var(--text)]">{port.name}</span>
          </span>
          <div className="flex items-center gap-1">
            {port.unit ? (
              <span className="rounded bg-[var(--surface-3)] px-1.5 py-0.5 text-[10px] text-[var(--dim)]">
                {port.unit === "sec" ? "秒" : "帧"}
              </span>
            ) : null}
            <span className="rounded bg-[var(--surface-3)] px-1.5 py-0.5 text-[10px] text-[var(--dim)]">
              {port.kind}
            </span>
          </div>
        </div>

        {port.kind !== "number" && port.kind !== "select" ? (
          <select
            value={boundId}
            onChange={(e) => {
              const nextBindings = { ...(cfg.bindings ?? {}) };
              if (e.target.value) nextBindings[pk] = e.target.value;
              else delete nextBindings[pk];
              saveCfg({ ...cfg, bindings: nextBindings });
            }}
            className="w-full rounded-lg border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-xs text-[var(--text)]"
          >
            <option value="">
              {port.kind === "text"
                ? "使用默认值 / 下方输入"
                : port.bypassed
                  ? "未启用（连入上游后自动激活）"
                  : "使用工作流默认媒体"}
            </option>
            {candidates.map((c) => (
              <option key={c.id} value={c.id}>
                {c.seq != null ? `#${c.seq} ` : ""}
                {c.title}
              </option>
            ))}
          </select>
        ) : null}

        {!boundId && port.kind === "text" ? (
          <textarea
            rows={port.role === "prompt" ? 3 : 2}
            value={directVal !== undefined ? String(directVal) : ""}
            placeholder={defaultStr || "输入文本（留空则沿用工作流默认值）…"}
            onChange={(e) => {
              const nextValues = { ...(cfg.values ?? {}), [pk]: e.target.value };
              saveCfg({ ...cfg, values: nextValues });
            }}
            className="w-full resize-y rounded-lg border border-[var(--border)] bg-[var(--surface)] px-2 py-1.5 text-xs leading-5 text-[var(--text)] outline-none focus:border-[var(--accent)]"
          />
        ) : null}

        {port.kind === "select" ? (
          <div className="space-y-1">
            <select
              value={directVal !== undefined ? String(directVal) : defaultStr}
              onChange={(e) => {
                const nextValues = { ...(cfg.values ?? {}), [pk]: e.target.value };
                saveCfg({ ...cfg, values: nextValues });
              }}
              className="w-full rounded-lg border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-xs text-[var(--text)]"
            >
              {(port.options ?? []).map((opt) => (
                <option key={String(opt)} value={String(opt)}>
                  {String(opt)}
                </option>
              ))}
            </select>
            {resolutionPreview && port.role === "aspect_ratio" ? (
              <p className="text-[11px] tabular-nums text-[var(--dim)]">
                输出分辨率：{resolutionPreview.width} × {resolutionPreview.height}
              </p>
            ) : null}
          </div>
        ) : null}

        {!boundId && port.kind === "number" ? (
          <input
            type="number"
            step={numericInputStep(port)}
            min={port.min}
            max={port.max}
            value={directVal !== undefined ? String(directVal) : ""}
            placeholder={defaultStr || "默认值"}
            onChange={(e) => {
              const nextValues = { ...(cfg.values ?? {}), [pk]: e.target.value };
              saveCfg({ ...cfg, values: nextValues });
            }}
            className="w-full rounded-lg border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-xs text-[var(--text)] outline-none focus:border-[var(--accent)]"
          />
        ) : null}
      </div>
    );
  };

  return (
    <div className="space-y-3 text-xs">
      <div className="flex items-center justify-between gap-2">
        <div className="min-w-0">
          <p className="truncate text-sm font-medium text-[var(--text)]">{selectedWf.name}</p>
          <p className="text-[11px] text-[var(--dim)]">
            已连入 {references.length} 个上游节点 · 识别 {selectedWf.ports.length} 个输入端口
          </p>
        </div>
        <button
          type="button"
          disabled={busy || node.genStatus === "working"}
          onClick={onRun}
          className="shrink-0 rounded-lg bg-[var(--accent)] px-3 py-1.5 text-xs font-medium text-[var(--accent-ink)] hover:brightness-110 disabled:opacity-40"
        >
          ▶ 运行工作流
        </button>
      </div>

      {references.length > 0 ? (
        <div className="flex flex-wrap gap-1.5">
          {references.map((r) => (
            <span
              key={r.edgeId}
              className="inline-flex items-center gap-1 rounded-full border border-[var(--border)] bg-[var(--surface-2)] px-2 py-0.5 text-[11px]"
            >
              <span>{r.node.seq != null ? `#${r.node.seq} ` : ""}{r.node.title}</span>
              <button
                type="button"
                onClick={() => onDisconnect(r.edgeId)}
                className="text-[var(--dim)] hover:text-red-400"
                aria-label={`断开 ${r.node.title}`}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      ) : null}

      {(() => {
        const wPort = mainPorts.find((p) => p.role === "width");
        const hPort = mainPorts.find((p) => p.role === "height");
        const hasNativeArMp =
          selectedWf.ports.some((p) => p.role === "aspect_ratio") &&
          selectedWf.ports.some((p) => p.role === "megapixels");
        if (!wPort || !hPort || hasNativeArMp) return null;
        const wKey = portKeyOf(wPort);
        const hKey = portKeyOf(hPort);
        const curW = Number(cfg.values?.[wKey] ?? cfg.values?.[wPort.name] ?? wPort.defaultValue ?? 0);
        const curH = Number(cfg.values?.[hKey] ?? cfg.values?.[hPort.name] ?? hPort.defaultValue ?? 0);
        return (
          <WidthHeightPresetBar
            width={curW}
            height={curH}
            sourceSize={resolveConnectedMediaSize(inputs, cfg.bindings)}
            onApply={(nextW, nextH) => {
              saveCfg({
                ...cfg,
                values: { ...(cfg.values ?? {}), [wKey]: nextW, [hKey]: nextH },
              });
            }}
          />
        );
      })()}

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {mainPorts.map(renderPortRow)}
      </div>

      {advPorts.length > 0 ? (
        <div className="space-y-2">
          <button
            type="button"
            onClick={() => setShowAdvanced((v) => !v)}
            className="text-[11px] font-medium text-[var(--dim)] hover:text-[var(--text)]"
          >
            {showAdvanced ? "收起高级参数 ▴" : `展开高级参数（${advPorts.length} 项）▾`}
          </button>
          {showAdvanced ? (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {advPorts.map(renderPortRow)}
            </div>
          ) : null}
        </div>
      ) : null}

      {selectedWf.outputs.length > 0 ? (
        <div className="space-y-1.5 border-t border-[var(--border)] pt-2">
          <p className="text-[11px] font-medium text-[var(--dim)]">输出上板设置（勾选的节点完成后会自动连线到右侧）</p>
          <div className="flex flex-wrap gap-2">
            {selectedWf.outputs.map((out) => {
              const checked = enabledOutIds.has(out.nodeId);
              return (
                <label
                  key={out.nodeId}
                  className="flex cursor-pointer items-center gap-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface-2)] px-2 py-1 text-[11px]"
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(e) => {
                      const next = new Set(enabledOutIds);
                      if (e.target.checked) next.add(out.nodeId);
                      else next.delete(out.nodeId);
                      const nextList = [...next];
                      saveRememberedOutputs(selectedWf.id, nextList);
                      saveCfg({ ...cfg, enabledOutputs: nextList });
                    }}
                  />
                  <span className="rounded bg-[var(--surface-3)] px-1 py-0.5 text-[10px] font-medium tabular-nums text-[var(--dim)]">
                    #{out.nodeId}
                  </span>
                  <span>{out.name}</span>
                  <span className="text-[10px] text-[var(--dim)]">({out.classType ?? out.kind ?? "out"})</span>
                </label>
              );
            })}
          </div>
        </div>
      ) : null}
    </div>
  );
}
