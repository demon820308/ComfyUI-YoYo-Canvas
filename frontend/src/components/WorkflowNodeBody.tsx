import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { BASE } from "../base";
import type { CanvasNode } from "../types";
import {
  buildRememberedResolutionValues,
  computeAutoBindings,
  computeResolutionPreview,
  formatNumericValue,
  formatPortDefault,
  isResolutionRole,
  loadRememberedOutputs,
  loadWorkflowUsage,
  matchesPortKind,
  numericInputStep,
  parseWorkflowContent,
  portKeyOf,
  recordWorkflowUsage,
  resolveConnectedMediaSize,
  saveRememberedResolutionPrefs,
  sortWorkflowsByUsage,
  workflowKindTag,
  type WorkflowNodeContent,
  type WorkflowSummary,
  type WorkflowUsageMap,
} from "./workflow-utils";
import { WidthHeightPresetBar } from "./WidthHeightPresetBar";

export type { WorkflowPort, WorkflowSummary } from "./workflow-utils";

export function WorkflowNodeBody({
  node,
  inputs,
  generating,
  onPatchNode,
  onRunWorkflow,
  onStopNode,
}: {
  node: CanvasNode;
  inputs: CanvasNode[];
  generating: boolean;
  onPatchNode: (id: string, patch: Partial<CanvasNode>) => void;
  onRunWorkflow: (node: CanvasNode) => void;
  onStopNode: (node: CanvasNode) => void;
}) {
  const queryClient = useQueryClient();
  const { data, refetch, isFetching } = useQuery({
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

  const [pickerOpen, setPickerOpen] = useState(false);
  const [usageMap, setUsageMap] = useState<WorkflowUsageMap>(() => loadWorkflowUsage());
  const [search, setSearch] = useState("");
  const [showParams, setShowParams] = useState(true);
  const [importing, setImporting] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [progress, setProgress] = useState<{
    percent: number;
    value: number;
    max: number;
    node: string | null;
  } | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const pendingComfySyncRef = useRef(false);
  const cfgRef = useRef(cfg);
  cfgRef.current = cfg;
  const inputsRef = useRef(inputs);
  inputsRef.current = inputs;

  const running = generating || node.genStatus === "working" || node.genStatus === "queued";
  const inComfyFrame = typeof window !== "undefined" && window.parent !== window;

  const activePromptId = cfg.lastPromptId || node.genTaskId || null;

  useEffect(() => {
    if (!running) {
      setProgress(null);
      return;
    }
    let alive = true;
    const poll = async () => {
      try {
        const qs = new URLSearchParams();
        if (activePromptId) qs.set("promptId", activePromptId);
        qs.set("nodeId", node.id);
        const resp = await fetch(`${BASE}/workflows/progress?${qs.toString()}`);
        if (!resp.ok) return;
        const d = await resp.json();
        if (alive && d?.progress) {
          setProgress({
            percent: Number(d.progress.percent ?? 0),
            value: Number(d.progress.value ?? 0),
            max: Number(d.progress.max ?? 0),
            node: d.progress.node ?? null,
          });
        }
      } catch {
        // ignore transient errors
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 800);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [running, activePromptId, node.id]);

  const saveCfg = (next: WorkflowNodeContent, title?: string) => {
    const patch: Partial<CanvasNode> = { content: JSON.stringify(next) };
    if (title) patch.title = title;
    onPatchNode(node.id, patch);
  };

  const selectWorkflow = (wf: WorkflowSummary) => {
    setUsageMap(recordWorkflowUsage(wf.id));
    setLocalError(null);
    setPickerOpen(false);
    setSearch("");
    const { bindings } = computeAutoBindings(wf, inputs, {});
    const core = wf.ports.filter((p) => !p.advanced);
    const mediaTextCount = core.filter((p) => p.kind !== "number" && p.kind !== "select").length;
    const textInputCount = core.filter((p) => p.kind === "text").length;
    const paramList = core.filter((p) => p.kind === "number" || p.kind === "select");
    const selectCount = paramList.filter((p) => p.kind === "select").length;
    const numCount = paramList.length - selectCount;
    const paramsHeight =
      paramList.length > 0
        ? 36 + selectCount * 48 + Math.ceil(numCount / 2) * 44
        : 0;
    const estimatedHeight =
      115 +
      mediaTextCount * 56 +
      textInputCount * 22 +
      paramsHeight;
    const nextHeight = Math.min(800, Math.max(280, estimatedHeight));
    const nextWidth = Math.max(node.width, 340);
    const rememberedOutputs = loadRememberedOutputs(
      wf.id,
      wf.outputs.map((o) => o.nodeId),
    );
    const rememberedResolutionValues = buildRememberedResolutionValues(wf.ports);
    onPatchNode(node.id, {
      title: wf.name.split("/").pop() || wf.name,
      width: nextWidth,
      height: nextHeight,
      content: JSON.stringify({
        workflowId: wf.id,
        bindings,
        values: rememberedResolutionValues,
        ...(rememberedOutputs !== undefined ? { enabledOutputs: rememberedOutputs } : {}),
        lastPromptId: null,
      }),
    });
  };

  // Auto-bind newly connected upstream nodes to matching ports
  useEffect(() => {
    if (!selectedWf) return;
    const current = cfg.bindings ?? {};
    const { bindings, changed } = computeAutoBindings(selectedWf, inputs, current);
    if (changed) {
      saveCfg({ ...cfg, bindings });
    }
  }, [selectedWf, inputs]);

  // Listen for active workflow from parent ComfyUI editor
  const pullActiveFromComfy = (preserveBindings: boolean) => {
    if (!inComfyFrame) return;
    setLocalError(null);
    setImporting(true);
    const onMessage = async (event: MessageEvent) => {
      if (event.origin !== window.location.origin) return;
      const d = event.data;
      if (!d || typeof d !== "object" || d.type !== "yoyo-lite:active-workflow") return;
      window.removeEventListener("message", onMessage);
      try {
        if (d.error) {
          setLocalError(String(d.error));
          return;
        }
        const res = await api.importWorkflow({
          name: String(d.name || "当前编辑器工作流"),
          workflow: (d.ui ?? d.api ?? {}) as Record<string, unknown>,
          api: d.api as Record<string, unknown> | undefined,
        });
        await queryClient.invalidateQueries({ queryKey: ["yoyo-workflows"] });
        const nextWf = res.workflow as WorkflowSummary;
        if (preserveBindings) {
          const curCfg = cfgRef.current;
          const { bindings } = computeAutoBindings(nextWf, inputsRef.current, curCfg.bindings ?? {});
          onPatchNode(node.id, {
            title: nextWf.name.split("/").pop() || nextWf.name,
            content: JSON.stringify({
              workflowId: nextWf.id,
              bindings,
              values: curCfg.values ?? {},
              ...(curCfg.enabledOutputs !== undefined ? { enabledOutputs: curCfg.enabledOutputs } : {}),
              lastPromptId: curCfg.lastPromptId ?? null,
            }),
          });
        } else {
          selectWorkflow(nextWf);
        }
      } catch (err) {
        setLocalError(err instanceof Error ? err.message : "读取当前工作流失败");
      } finally {
        setImporting(false);
      }
    };
    window.addEventListener("message", onMessage);
    window.parent.postMessage({ type: "yoyo-lite:request-active-workflow" }, window.location.origin);
    window.setTimeout(() => {
      window.removeEventListener("message", onMessage);
      setImporting(false);
    }, 5000);
  };

  const handlePullActiveFromComfy = () => pullActiveFromComfy(false);
  const handleSyncActiveFromComfy = () => pullActiveFromComfy(true);

  useEffect(() => {
    if (!inComfyFrame) return;
    const onDrawerOpened = (event: MessageEvent) => {
      if (event.origin !== window.location.origin) return;
      const d = event.data;
      if (!d || typeof d !== "object" || d.type !== "yoyo-lite:drawer-opened") return;
      if (pendingComfySyncRef.current) {
        pendingComfySyncRef.current = false;
        // For local disk workflows, refresh from disk instead of cloning a duplicate "已导入" copy
        if (cfgRef.current.workflowId?.startsWith("local:")) {
          void queryClient.invalidateQueries({ queryKey: ["yoyo-workflows"] });
        } else {
          pullActiveFromComfy(true);
        }
      }
    };
    window.addEventListener("message", onDrawerOpened);
    return () => window.removeEventListener("message", onDrawerOpened);
  }, [inComfyFrame, node.id, queryClient]);

  const handleImportFile = async (file: File) => {
    setLocalError(null);
    setImporting(true);
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as Record<string, unknown>;
      const baseName = file.name.replace(/\.json$/i, "") || "导入工作流";
      const res = await api.importWorkflow({ name: baseName, workflow: parsed });
      await queryClient.invalidateQueries({ queryKey: ["yoyo-workflows"] });
      selectWorkflow(res.workflow as WorkflowSummary);
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "导入工作流 JSON 失败");
    } finally {
      setImporting(false);
    }
  };

  const handleOpenInComfy = () => {
    if (!selectedWf) return;
    pendingComfySyncRef.current = true;
    window.parent.postMessage(
      { type: "yoyo-lite:open-workflow", workflowId: selectedWf.id },
      window.location.origin,
    );
  };

  const filteredWorkflows = useMemo(() => {
    const sorted = sortWorkflowsByUsage(workflows, usageMap);
    const q = search.trim().toLowerCase();
    if (!q) return sorted;
    return sorted.filter((w) => w.name.toLowerCase().includes(q));
  }, [workflows, usageMap, search]);

  const corePorts = useMemo(
    () => (selectedWf ? selectedWf.ports.filter((p) => !p.advanced) : []),
    [selectedWf],
  );
  const mediaAndTextPorts = useMemo(
    () => corePorts.filter((p) => p.kind !== "number" && p.kind !== "select"),
    [corePorts],
  );
  const paramPorts = useMemo(
    () => corePorts.filter((p) => p.kind === "number" || p.kind === "select"),
    [corePorts],
  );

  // Live resolution preview if workflow uses ResolutionSelector (aspect_ratio + megapixels)
  const resolutionPreview = useMemo(() => {
    const arPort = paramPorts.find((p) => p.role === "aspect_ratio");
    const mpPort = paramPorts.find((p) => p.role === "megapixels");
    if (!arPort || !mpPort) return null;
    const arKey = portKeyOf(arPort);
    const mpKey = portKeyOf(mpPort);
    const arVal = String(cfg.values?.[arKey] ?? cfg.values?.[arPort.name] ?? arPort.defaultValue ?? "");
    const mpVal = Number(cfg.values?.[mpKey] ?? cfg.values?.[mpPort.name] ?? mpPort.defaultValue ?? 0);
    return computeResolutionPreview(arVal, mpVal);
  }, [paramPorts, cfg.values]);

  return (
    <div
      data-canvas-no-zoom
      className="relative flex h-full min-h-0 flex-col gap-1.5 px-2.5 pb-2 text-xs"
      onPointerDown={(e) => e.stopPropagation()}
    >
      {/* Header row: searchable workflow selector + import + refresh + open */}
      <div className="flex shrink-0 items-center gap-1">
        <button
          type="button"
          onClick={() => {
            setPickerOpen((v) => {
              if (!v) setUsageMap(loadWorkflowUsage());
              return !v;
            });
          }}
          className="flex min-w-0 flex-1 items-center justify-between gap-1 rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-2 py-1 text-left text-xs text-[var(--text)] hover:border-[var(--accent)]"
          aria-label="选择 ComfyUI 工作流"
        >
          <span className="truncate">
            {selectedWf ? selectedWf.name : "选择 Comfyui 工作流…"}
          </span>
          <span className="shrink-0 text-[10px] text-[var(--dim)]">▾</span>
        </button>
        <button
          type="button"
          onClick={() => fileInputRef.current?.click()}
          disabled={importing}
          title="导入工作流 JSON"
          className="rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-1 text-[11px] text-[var(--text)] hover:bg-[var(--hover)]"
        >
          导入
        </button>
        <button
          type="button"
          onClick={() => void refetch()}
          disabled={isFetching}
          title="刷新本地工作流与端口"
          className="rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-1 text-[11px] text-[var(--text)] hover:bg-[var(--hover)]"
        >
          ↻
        </button>
        {inComfyFrame ? (
          <>
            <button
              type="button"
              onClick={handleOpenInComfy}
              disabled={!selectedWf}
              title="在 ComfyUI 中打开此工作流（返回画布时将自动同步修改）"
              className="rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-1 text-[11px] text-[var(--text)] hover:bg-[var(--hover)] disabled:opacity-40"
            >
              ⚙
            </button>
            {selectedWf ? (
              <button
                type="button"
                onClick={handleSyncActiveFromComfy}
                disabled={importing}
                title="从 ComfyUI 当前编辑器同步最新修改（保留连线）"
                className="rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-1 text-[11px] text-[var(--text)] hover:bg-[var(--hover)] disabled:opacity-40"
              >
                同步
              </button>
            ) : null}
          </>
        ) : null}
        <input
          ref={fileInputRef}
          type="file"
          accept=".json,application/json"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0];
            if (f) void handleImportFile(f);
            e.target.value = "";
          }}
        />
      </div>

      {/* Searchable workflow picker dropdown */}
      {pickerOpen ? (
        <div className="flex max-h-48 shrink-0 flex-col gap-1 rounded-lg border border-[var(--border)] bg-[var(--surface)] p-1.5 shadow-lg">
          <div className="flex items-center gap-1">
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索本地工作流…"
              autoFocus
              className="min-w-0 flex-1 rounded border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-0.5 text-[11px] text-[var(--text)] outline-none focus:border-[var(--accent)]"
            />
            {inComfyFrame ? (
              <button
                type="button"
                onClick={handlePullActiveFromComfy}
                disabled={importing}
                className="shrink-0 rounded bg-[var(--accent-soft)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--accent)] hover:brightness-110"
                title="读取 ComfyUI 当前标签页正在编辑的工作流"
              >
                当前编辑器
              </button>
            ) : null}
          </div>
          <div className="node-scroll flex-1 overflow-y-auto pr-0.5" style={{ touchAction: "pan-y" }}>
            {filteredWorkflows.length === 0 ? (
              <div className="px-2 py-2 text-center text-[11px] text-[var(--dim)]">
                未找到匹配工作流
              </div>
            ) : (
              filteredWorkflows.map((w) => {
                const kindTag = workflowKindTag(w);
                return (
                  <div
                    key={w.id}
                    className={`flex w-full items-center gap-1 rounded px-1.5 py-1 text-[11px] hover:bg-[var(--hover)] ${
                      w.id === cfg.workflowId ? "bg-[var(--accent-soft)] text-[var(--accent)]" : "text-[var(--text)]"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => selectWorkflow(w)}
                      className="flex min-w-0 flex-1 items-center justify-between gap-1 text-left"
                    >
                      <span className="min-w-0 flex-1 truncate">{w.name}</span>
                      <span className="shrink-0 text-[9px] text-[var(--dim)]">
                        {w.source === "local" ? "本地" : "已导入"}
                        {kindTag ? `·${kindTag}` : ""}
                      </span>
                    </button>
                    {w.source !== "local" ? (
                      <button
                        type="button"
                        onClick={async (e) => {
                          e.stopPropagation();
                          try {
                            const resp = await fetch(`${BASE}/workflows/${encodeURIComponent(w.id)}`, {
                              method: "DELETE",
                            });
                            if (resp.ok) {
                              await queryClient.invalidateQueries({ queryKey: ["yoyo-workflows"] });
                            }
                          } catch {
                            // ignore
                          }
                        }}
                        title="删除此已导入工作流副本"
                        aria-label={`删除已导入工作流 ${w.name}`}
                        className="shrink-0 rounded px-1 text-[10px] text-[var(--dim)] hover:bg-[var(--hover-strong)] hover:text-red-400"
                      >
                        ×
                      </button>
                    ) : null}
                  </div>
                );
              })
            )}
          </div>
        </div>
      ) : null}

      {/* Single scrollable ports area */}
      {selectedWf ? (
        <div
          className="node-scroll flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto pr-1"
          style={{ touchAction: "pan-y" }}
        >
          {selectedWf.warnings && selectedWf.warnings.length > 0 ? (
            <div className="rounded bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-300">
              {selectedWf.warnings[0]}（如运行异常可在 ComfyUI 读取当前编辑器）
            </div>
          ) : null}

          {mediaAndTextPorts.length === 0 && paramPorts.length === 0 ? (
            <div className="text-[11px] text-[var(--dim)]">无须配置参数，可直接运行</div>
          ) : (
            <>
              {paramPorts.length > 0 ? (
                <div className="rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-1">
                  <button
                    type="button"
                    onClick={() => setShowParams((v) => !v)}
                    className="flex w-full items-center justify-between text-[11px] text-[var(--dim)] hover:text-[var(--text)]"
                  >
                    <span className="truncate">
                      {resolutionPreview
                        ? `${resolutionPreview.width}×${resolutionPreview.height}`
                        : "参数设置"}
                      {paramPorts
                        .filter((p) => p.role !== "aspect_ratio" && p.role !== "megapixels")
                        .slice(0, 2)
                        .map((p) => {
                          const pk = portKeyOf(p);
                          const raw = cfg.values?.[pk] ?? cfg.values?.[p.name] ?? p.defaultValue ?? "";
                          const v = p.kind === "number" ? formatNumericValue(raw) : String(raw);
                          return ` · ${p.name}:${v}${p.unit === "sec" ? "s" : ""}`;
                        })
                        .join("")}
                    </span>
                    <span className="shrink-0 pl-1">{showParams ? "▴" : "▾"}</span>
                  </button>
                  {showParams ? (
                    <div className="mt-1 grid grid-cols-2 gap-1">
                      {(() => {
                        const wPort = paramPorts.find((p) => p.role === "width");
                        const hPort = paramPorts.find((p) => p.role === "height");
                        const hasNativeArMp =
                          paramPorts.some((p) => p.role === "aspect_ratio") &&
                          paramPorts.some((p) => p.role === "megapixels");
                        if (!wPort || !hPort || hasNativeArMp) return null;
                        const wKey = portKeyOf(wPort);
                        const hKey = portKeyOf(hPort);
                        const curW = Number(cfg.values?.[wKey] ?? cfg.values?.[wPort.name] ?? wPort.defaultValue ?? 0);
                        const curH = Number(cfg.values?.[hKey] ?? cfg.values?.[hPort.name] ?? hPort.defaultValue ?? 0);
                        return (
                          <WidthHeightPresetBar
                            width={curW}
                            height={curH}
                            compact
                            sourceSize={resolveConnectedMediaSize(inputs, cfg.bindings)}
                            onApply={(nextW, nextH) => {
                              saveRememberedResolutionPrefs({ width: nextW, height: nextH });
                              saveCfg({
                                ...cfg,
                                values: { ...(cfg.values ?? {}), [wKey]: nextW, [hKey]: nextH },
                              });
                            }}
                          />
                        );
                      })()}
                      {paramPorts.map((port) => {
                        const pk = portKeyOf(port);
                        const val = cfg.values?.[pk] ?? cfg.values?.[port.name];
                        if (port.kind === "select") {
                          const opts = (port.options ?? []).map(String);
                          const cur = val !== undefined ? String(val) : formatPortDefault(port);
                          return (
                            <label key={pk} className="col-span-2 flex flex-col gap-0.5 text-[10px] text-[var(--dim)]">
                              <span className="flex items-center justify-between gap-1">
                                <span className="flex min-w-0 items-center gap-1">
                                  {port.nodeId ? (
                                    <span
                                      className="shrink-0 rounded bg-[var(--surface-3)] px-1 text-[9px] tabular-nums text-[var(--dim)]"
                                      title={`ComfyUI 节点 #${port.nodeId}`}
                                    >
                                      #{port.nodeId}
                                    </span>
                                  ) : null}
                                  <span className="truncate">{port.name}</span>
                                </span>
                                {resolutionPreview && port.role === "aspect_ratio" ? (
                                  <span className="tabular-nums text-[var(--text)]">
                                    {resolutionPreview.width}×{resolutionPreview.height}
                                  </span>
                                ) : null}
                              </span>
                              <select
                                value={cur}
                                onChange={(e) => {
                                  if (isResolutionRole(port.role)) {
                                    saveRememberedResolutionPrefs({ [port.role]: e.target.value });
                                  }
                                  const nextValues = { ...(cfg.values ?? {}), [pk]: e.target.value };
                                  saveCfg({ ...cfg, values: nextValues });
                                }}
                                className="w-full rounded border border-[var(--border)] bg-[var(--surface)] px-1 py-0.5 text-[11px] text-[var(--text)]"
                              >
                                {opts.map((opt) => (
                                  <option key={opt} value={opt}>
                                    {opt}
                                  </option>
                                ))}
                              </select>
                            </label>
                          );
                        }
                        return (
                          <label key={pk} className="flex flex-col gap-0.5 text-[10px] text-[var(--dim)]">
                            <span className="flex min-w-0 items-center gap-1">
                              {port.nodeId ? (
                                <span
                                  className="shrink-0 rounded bg-[var(--surface-3)] px-1 text-[9px] tabular-nums text-[var(--dim)]"
                                  title={`ComfyUI 节点 #${port.nodeId}`}
                                >
                                  #{port.nodeId}
                                </span>
                              ) : null}
                              <span className="truncate">{port.name}</span>
                            </span>
                            <input
                              type="number"
                              step={numericInputStep(port)}
                              min={port.min}
                              max={port.max}
                              value={val !== undefined ? String(val) : ""}
                              placeholder={formatPortDefault(port)}
                              onChange={(e) => {
                                if (isResolutionRole(port.role) && e.target.value.trim() !== "") {
                                  const n = Number(e.target.value);
                                  if (Number.isFinite(n)) {
                                    saveRememberedResolutionPrefs({ [port.role]: e.target.value });
                                  }
                                }
                                const nextValues = { ...(cfg.values ?? {}), [pk]: e.target.value };
                                saveCfg({ ...cfg, values: nextValues });
                              }}
                              className="w-full rounded border border-[var(--border)] bg-[var(--surface)] px-1 py-0.5 text-[11px] text-[var(--text)]"
                            />
                          </label>
                        );
                      })}
                    </div>
                  ) : null}
                </div>
              ) : null}

              {mediaAndTextPorts.map((port) => {
                const pk = portKeyOf(port);
                const candidates = inputs.filter((n) => matchesPortKind(n, port.kind));
                const boundId = cfg.bindings?.[pk] ?? cfg.bindings?.[port.name] ?? "";
                const directVal = cfg.values?.[pk] ?? cfg.values?.[port.name];
                const defaultStr = formatPortDefault(port);
                return (
                  <div
                    key={pk}
                    className="flex flex-col gap-0.5 rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-1.5 py-1"
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="flex min-w-0 items-center gap-1">
                        {port.nodeId ? (
                          <span
                            className="shrink-0 rounded bg-[var(--surface-3)] px-1 text-[9px] tabular-nums text-[var(--dim)]"
                            title={`ComfyUI 节点 #${port.nodeId}`}
                          >
                            #{port.nodeId}
                          </span>
                        ) : null}
                        <span className="truncate font-medium text-[var(--text)]">{port.name}</span>
                      </span>
                      <div className="flex shrink-0 items-center gap-1">
                        {port.bypassed && !boundId ? (
                          <span className="rounded bg-[var(--surface-3)] px-1 text-[9px] text-[var(--dim)]">
                            可选
                          </span>
                        ) : null}
                        {!boundId && port.missingFile && !port.bypassed ? (
                          <span className="rounded bg-amber-500/15 px-1 text-[9px] text-amber-300">
                            待连入
                          </span>
                        ) : null}
                        <span className="rounded bg-[var(--surface-3)] px-1 text-[9px] text-[var(--dim)]">
                          {port.kind}
                        </span>
                      </div>
                    </div>
                    {candidates.length > 0 || port.kind !== "text" ? (
                      <select
                        value={boundId}
                        onChange={(e) => {
                          const nextBindings = { ...(cfg.bindings ?? {}) };
                          if (e.target.value) nextBindings[pk] = e.target.value;
                          else delete nextBindings[pk];
                          saveCfg({ ...cfg, bindings: nextBindings });
                        }}
                        className="w-full rounded border border-[var(--border)] bg-[var(--surface)] px-1 py-0.5 text-[11px] text-[var(--text)]"
                      >
                        <option value="">
                          {port.kind === "text"
                            ? defaultStr
                              ? "使用默认 / 下方编辑…"
                              : "直接输入文本…"
                            : port.bypassed
                              ? "未启用（连入后自动激活）"
                              : port.missingFile
                                ? "请从画布连入媒体节点…"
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
                      <input
                        type="text"
                        value={directVal !== undefined ? String(directVal) : ""}
                        onChange={(e) => {
                          const nextValues = { ...(cfg.values ?? {}), [pk]: e.target.value };
                          saveCfg({ ...cfg, values: nextValues });
                        }}
                        placeholder={defaultStr ? defaultStr.slice(0, 60) : "输入文本…"}
                        className="w-full rounded border border-[var(--border)] bg-[var(--surface)] px-1.5 py-0.5 text-[11px] text-[var(--text)]"
                      />
                    ) : null}
                  </div>
                );
              })}
            </>
          )}
        </div>
      ) : (
        <div className="flex flex-1 flex-col justify-center gap-1.5 text-[11px] text-[var(--dim)]">
          <p>直接选择本地工作流、导入 JSON，或把图片/文本/视频/音频连入本节点后运行。</p>
          {inComfyFrame ? (
            <button
              type="button"
              onClick={handlePullActiveFromComfy}
              disabled={importing}
              className="self-start rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-2 py-1 text-[11px] text-[var(--text)] hover:border-[var(--accent)]"
            >
              读取 ComfyUI 当前打开的工作流
            </button>
          ) : null}
        </div>
      )}

      {running ? (
        <div className="shrink-0 space-y-0.5">
          <div className="flex items-center justify-between text-[10px] tabular-nums text-[var(--dim)]">
            <span>
              {progress && progress.max > 0
                ? `${progress.node ? `节点 #${progress.node} · ` : ""}执行中 ${progress.percent}% (${progress.value}/${progress.max})`
                : progress?.node
                  ? `执行节点 #${progress.node}…`
                  : "排队/初始化中…"}
            </span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-3)]">
            <div
              className="h-full bg-[var(--accent)] transition-all duration-300"
              style={{ width: `${progress && progress.max > 0 ? progress.percent : 15}%` }}
            />
          </div>
        </div>
      ) : null}

      {localError ? (
        <div className="shrink-0 rounded bg-red-500/10 px-2 py-1 text-[11px] text-red-400">
          {localError}
        </div>
      ) : null}

      <div className="mt-auto flex shrink-0 items-center gap-1.5 pt-1">
        {running ? (
          <button
            type="button"
            onClick={() => onStopNode(node)}
            className="flex-1 rounded-md bg-red-600 px-2 py-1 text-xs font-medium text-white hover:bg-red-700"
          >
            停止运行
          </button>
        ) : (
          <button
            type="button"
            disabled={!selectedWf}
            onClick={() => {
              if (selectedWf) setUsageMap(recordWorkflowUsage(selectedWf.id));
              setLocalError(null);
              onRunWorkflow(node);
            }}
            className="flex-1 rounded-md bg-[var(--accent)] px-2 py-1 text-xs font-medium text-[var(--accent-ink)] hover:brightness-110 disabled:opacity-40"
          >
            ▶ 运行工作流
          </button>
        )}
      </div>
    </div>
  );
}
