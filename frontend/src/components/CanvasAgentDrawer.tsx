import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { IconCheck, IconPlus, IconSearch, IconTrash, IconX } from "../icons";
import { NODE_TYPE_LABEL, type CanvasNode } from "../types";

type AgentThread = {
  id: string;
  project_id: string;
  title: string;
  updated_at: number;
};

type AgentToolChip = {
  id: string;
  name: string;
  status: "running" | "success" | "error";
  args?: Record<string, unknown>;
};

type PendingAsk = {
  ask_id: string;
  node_id: string;
  node_kind: string;
  answering?: boolean;
};

type AgentMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  thinking?: string;
  tool_calls?: AgentToolChip[];
};

type ModelProfile = {
  name?: string;
  provider?: "openai" | "anthropic" | string;
  base_url?: string;
  api_key?: string;
  model?: string;
  max_tokens?: number;
  temperature?: number;
  thinking_enabled?: boolean;
  thinking_budget?: number;
  available_models?: string[];
  selected_models?: string[];
  extra_headers?: Record<string, string>;
};

type AgentConfigResponse = {
  active_profile: string;
  max_tool_rounds?: number;
  system_prompt?: string;
  profiles: Record<string, ModelProfile>;
};

type SkillItem = {
  name: string;
  description?: string;
  body?: string;
  always?: boolean;
};

const TOOL_LABELS: Record<string, string> = {
  canvas_get_state: "读取画布",
  canvas_read_image: "查看图片",
  canvas_list_workflows: "查询工作流",
  canvas_add_node: "新建节点",
  canvas_update_node: "更新节点",
  canvas_connect: "连接节点",
  canvas_run_node: "运行节点",
  canvas_delete_node: "删除节点",
  canvas_disconnect: "断开连线",
  canvas_save_memory: "保存画布记忆",
};

const WIDTH_STORAGE_KEY = "yoyo-lite-canvas-agent-width";

function readStoredWidth(): number {
  try {
    const n = Number(localStorage.getItem(WIDTH_STORAGE_KEY));
    return Number.isFinite(n) && n >= 360 && n <= 680 ? n : 420;
  } catch {
    return 420;
  }
}

function renderInlineMarkdown(text: string): ReactNode[] {
  const parts: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let idx = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) {
      parts.push(text.slice(last, m.index));
    }
    const tok = m[0];
    if (tok.startsWith("**") && tok.endsWith("**")) {
      parts.push(
        <strong key={idx++} className="font-semibold text-[var(--text)]">
          {tok.slice(2, -2)}
        </strong>,
      );
    } else if (tok.startsWith("`") && tok.endsWith("`")) {
      parts.push(
        <code
          key={idx++}
          className="rounded bg-[var(--surface)] px-1 py-0.5 font-mono text-[11px] text-[var(--accent)]"
        >
          {tok.slice(1, -1)}
        </code>,
      );
    }
    last = m.index + tok.length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

function MarkdownText({ text }: { text: string }) {
  const blocks = useMemo(() => {
    const out: { kind: "code" | "text"; lang?: string; content: string }[] = [];
    const fenceRe = /```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g;
    let last = 0;
    let m: RegExpExecArray | null;
    while ((m = fenceRe.exec(text)) !== null) {
      if (m.index > last) out.push({ kind: "text", content: text.slice(last, m.index) });
      out.push({ kind: "code", lang: m[1] || "", content: m[2].replace(/\n$/, "") });
      last = m.index + m[0].length;
    }
    if (last < text.length) out.push({ kind: "text", content: text.slice(last) });
    return out;
  }, [text]);

  return (
    <div className="space-y-1.5 break-words">
      {blocks.map((blk, bi) => {
        if (blk.kind === "code") {
          return (
            <pre
              key={bi}
              className="overflow-x-auto rounded-lg border border-[var(--border)] bg-[var(--surface)] p-2 font-mono text-[11px] leading-4 text-[var(--text)]"
            >
              <code>{blk.content}</code>
            </pre>
          );
        }
        const lines = blk.content.split("\n");
        return (
          <div key={bi} className="space-y-1">
            {lines.map((line, li) => {
              const trimmed = line.trim();
              if (!trimmed) return <div key={li} className="h-1" />;
              if (trimmed.startsWith("### ")) {
                return (
                  <p key={li} className="font-semibold text-[var(--text)]">
                    {renderInlineMarkdown(trimmed.slice(4))}
                  </p>
                );
              }
              if (trimmed.startsWith("## ") || trimmed.startsWith("# ")) {
                const body = trimmed.replace(/^#{1,3}\s+/, "");
                return (
                  <p key={li} className="text-[13px] font-semibold text-[var(--text)]">
                    {renderInlineMarkdown(body)}
                  </p>
                );
              }
              if (/^[-*]\s+/.test(trimmed)) {
                return (
                  <div key={li} className="flex gap-1.5 pl-1">
                    <span className="text-[var(--dim)]">•</span>
                    <span className="flex-1">{renderInlineMarkdown(trimmed.replace(/^[-*]\s+/, ""))}</span>
                  </div>
                );
              }
              return <p key={li}>{renderInlineMarkdown(line)}</p>;
            })}
          </div>
        );
      })}
    </div>
  );
}

const IconSettingsGear = ({ size = 14 }: { size?: number }) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
  >
    <circle cx="12" cy="12" r="3" />
    <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l-.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
  </svg>
);

export function CanvasAgentDrawer({
  open,
  onClose,
  projectId,
  nodes,
  selectedNodeIds,
  onRefreshCanvas,
  showToast,
}: {
  open: boolean;
  onClose: () => void;
  projectId: string | null;
  nodes: CanvasNode[];
  selectedNodeIds: string[];
  onRefreshCanvas: () => void;
  showToast?: (msg: string) => void;
}) {
  const queryClient = useQueryClient();
  const [drawerWidth, setDrawerWidth] = useState<number>(() => readStoredWidth());
  const [threadId, setThreadId] = useState<string | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [settingsTab, setSettingsTab] = useState<"models" | "skills" | "memories">("models");
  const [messages, setMessages] = useState<AgentMessage[]>([]);
  const [input, setInput] = useState("");
  const [selectedProfileId, setSelectedProfileId] = useState("");
  const [skillNames, setSkillNames] = useState<string[]>([]);
  const [attachedIds, setAttachedIds] = useState<string[]>([]);
  const [uploadedFiles, setUploadedFiles] = useState<{ id: string; name: string; data?: string; url?: string }[]>([]);
  const [uploadedTexts, setUploadedTexts] = useState<{ id: string; name: string; content: string }[]>([]);
  const [plusMenuOpen, setPlusMenuOpen] = useState(false);
  const [promptPickerOpen, setPromptPickerOpen] = useState(false);
  const [assetPickerOpen, setAssetPickerOpen] = useState(false);
  const [mentionOpen, setMentionOpen] = useState(false);
  const [mentionFilter, setMentionFilter] = useState("");
  const [skillMenuOpen, setSkillMenuOpen] = useState(false);
  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  const [expandedTools, setExpandedTools] = useState<Set<string>>(new Set());
  const [pendingAsk, setPendingAsk] = useState<PendingAsk | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [streaming, setStreaming] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [draftConfig, setDraftConfig] = useState<AgentConfigResponse | null>(null);
  const [editingPid, setEditingPid] = useState<string>("");
  const [fetchedModels, setFetchedModels] = useState<string[]>([]);
  const [cfgBusy, setCfgBusy] = useState(false);
  const [cfgNotice, setCfgNotice] = useState<string | null>(null);
  const [githubUrl, setGithubUrl] = useState("");
  const [localSkillPath, setLocalSkillPath] = useState("");
  const [newSkillName, setNewSkillName] = useState("");
  const [newSkillDesc, setNewSkillDesc] = useState("");
  const [newSkillBody, setNewSkillBody] = useState("");
  const [newSkillAlways, setNewSkillAlways] = useState(false);
  const [newMemKey, setNewMemKey] = useState("");
  const [newMemVal, setNewMemVal] = useState("");

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLDivElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const docInputRef = useRef<HTMLInputElement | null>(null);
  const wfInputRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const skipFetchThreadRef = useRef<string | null>(null);
  const lastAutoFetchKeyRef = useRef<string>("");

  const { data: agentCfg, isError: cfgError } = useQuery({
    queryKey: ["local-agent-config"],
    queryFn: async () => {
      const r = await fetch("/local_agent/config");
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return (await r.json()) as AgentConfigResponse;
    },
    enabled: open,
    staleTime: 30_000,
    retry: false,
  });

  const { data: skills = [], refetch: refetchSkills } = useQuery({
    queryKey: ["local-agent-skills"],
    queryFn: async () => {
      const r = await fetch("/agent/skills?scope=canvas");
      if (!r.ok) return [] as SkillItem[];
      const d = (await r.json()) as { skills?: SkillItem[] };
      return Array.isArray(d.skills) ? d.skills : [];
    },
    enabled: open,
    staleTime: 30_000,
    retry: false,
  });

  const { data: runModeData, refetch: refetchRunMode } = useQuery({
    queryKey: ["canvas-agent-run-mode"],
    queryFn: async () => {
      const r = await fetch("/local_agent/canvas_agent/run-mode");
      if (!r.ok) return { mode: "ask" };
      return (await r.json()) as { mode: "ask" | "auto" };
    },
    enabled: open,
    staleTime: 30_000,
    retry: false,
  });

  const { data: canvasMemories = {}, refetch: refetchMemories } = useQuery({
    queryKey: ["canvas-agent-memories"],
    queryFn: async () => {
      const r = await fetch("/local_agent/canvas_agent/memories");
      if (!r.ok) return {} as Record<string, string>;
      const d = (await r.json()) as { memories?: Record<string, string> };
      return d.memories ?? {};
    },
    enabled: open && showSettings && settingsTab === "memories",
    staleTime: 10_000,
    retry: false,
  });

  const { data: threads = [], refetch: refetchThreads } = useQuery({
    queryKey: ["canvas-agent-threads", projectId],
    queryFn: async () => {
      const q = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
      const r = await fetch(`/local_agent/canvas_agent/threads${q}`);
      if (!r.ok) return [] as AgentThread[];
      const d = (await r.json()) as { threads?: AgentThread[] };
      return Array.isArray(d.threads) ? d.threads : [];
    },
    enabled: open,
    staleTime: 5_000,
    retry: false,
  });

  const { data: promptsList = [] } = useQuery({
    queryKey: ["yoyo-prompts"],
    queryFn: async () => {
      const res = await api.listPrompts({});
      return res.prompts ?? [];
    },
    enabled: open && promptPickerOpen,
    staleTime: 10_000,
  });

  const { data: assetsList = [] } = useQuery({
    queryKey: ["yoyo-assets", projectId],
    queryFn: async () => {
      if (!projectId) return [];
      const res = await api.listAssets({ projectId });
      return (res.assets ?? []).filter((a) => a.kind === "image" || a.kind === "video");
    },
    enabled: open && assetPickerOpen && Boolean(projectId),
    staleTime: 10_000,
  });

  useEffect(() => {
    if (showSettings && agentCfg && agentCfg.profiles) {
      const cloned = JSON.parse(JSON.stringify(agentCfg)) as AgentConfigResponse;
      setDraftConfig(cloned);
      const keys = Object.keys(cloned.profiles || {});
      setEditingPid(cloned.active_profile && cloned.profiles[cloned.active_profile] ? cloned.active_profile : keys[0] ?? "");
      setCfgNotice(null);
    }
  }, [showSettings, agentCfg]);

  useEffect(() => {
    if (!open || !threadId) return;
    if (skipFetchThreadRef.current === threadId) {
      skipFetchThreadRef.current = null;
      return;
    }
    let alive = true;
    (async () => {
      try {
        const r = await fetch(`/local_agent/canvas_agent/threads/${encodeURIComponent(threadId)}/messages`);
        if (!r.ok) return;
        const d = (await r.json()) as { messages?: AgentMessage[] };
        if (alive && Array.isArray(d.messages)) {
          setMessages(d.messages);
        }
      } catch {
        // ignore
      }
    })();
    return () => {
      alive = false;
    };
  }, [open, threadId]);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages, streaming, pendingAsk]);

  useEffect(() => {
    if (!mentionOpen && !skillMenuOpen && !modelMenuOpen && !plusMenuOpen && !promptPickerOpen && !assetPickerOpen) return;
    const closeAllPopups = () => {
      setMentionOpen(false);
      setSkillMenuOpen(false);
      setModelMenuOpen(false);
      setPlusMenuOpen(false);
      setPromptPickerOpen(false);
      setAssetPickerOpen(false);
    };
    const onPointerDown = (ev: PointerEvent) => {
      if (composerRef.current && !composerRef.current.contains(ev.target as Node)) {
        closeAllPopups();
      }
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") closeAllPopups();
    };
    document.addEventListener("pointerdown", onPointerDown, true);
    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true);
      document.removeEventListener("keydown", onKeyDown, true);
    };
  }, [mentionOpen, skillMenuOpen, modelMenuOpen, plusMenuOpen, promptPickerOpen, assetPickerOpen]);

  const startResizeDrag = (e: React.PointerEvent) => {
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const startW = drawerWidth;
    const onMove = (ev: PointerEvent) => {
      const next = Math.min(680, Math.max(360, startW + (startX - ev.clientX)));
      setDrawerWidth(next);
    };
    const onUp = (ev: PointerEvent) => {
      const finalW = Math.min(680, Math.max(360, startW + (startX - ev.clientX)));
      try {
        localStorage.setItem(WIDTH_STORAGE_KEY, String(finalW));
      } catch {
        // ignore
      }
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  const handleNewThread = () => {
    abortRef.current?.abort();
    setStreaming(false);
    setPendingAsk(null);
    setThreadId(null);
    setMessages([]);
    setErrorMsg(null);
    setShowHistory(false);
  };

  const handleDeleteThread = async (tid: string) => {
    try {
      await fetch(`/local_agent/canvas_agent/threads/${encodeURIComponent(tid)}`, { method: "DELETE" });
      if (threadId === tid) handleNewThread();
      await refetchThreads();
    } catch {
      // ignore
    }
  };

  const toggleRunMode = async () => {
    const next = runModeData?.mode === "auto" ? "ask" : "auto";
    await fetch("/local_agent/canvas_agent/run-mode", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: next }),
    });
    await refetchRunMode();
  };

  const answerPendingAsk = async (approved: boolean) => {
    if (!pendingAsk || pendingAsk.answering) return;
    const askId = pendingAsk.ask_id;
    setPendingAsk({ ...pendingAsk, answering: true });
    try {
      await fetch(`/local_agent/canvas_agent/asks/${encodeURIComponent(askId)}/answer`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ approved }),
      });
    } finally {
      setPendingAsk(null);
    }
  };

  const landMessageAsTextNode = async (text: string) => {
    if (!projectId || !text.trim()) return;
    try {
      const maxX = nodes.length ? Math.max(...nodes.map((n) => n.x + n.width)) + 60 : 120;
      const avgY = nodes.length ? nodes.reduce((s, n) => s + n.y, 0) / nodes.length : 120;
      await api.addNode({
        projectId,
        node: {
          id: crypto.randomUUID(),
          type: "text",
          x: maxX,
          y: avgY,
          width: 300,
          height: 220,
          title: "Agent 生成提示词",
          prompt: text.trim(),
          content: text.trim(),
          status: "idle",
          hidden: false,
          groupId: null,
          color: null,
          freeResize: false,
          fontSize: null,
          genRatio: null,
          genDuration: null,
          genMode: null,
        },
      });
      onRefreshCanvas();
      showToast?.("已落地为画布文本卡片");
    } catch (err) {
      showToast?.(err instanceof Error ? err.message : "创建文本卡片失败");
    }
  };

  const sendMessageText = async (overrideText?: string) => {
    const text = (overrideText ?? input).trim();
    if (!text || streaming) return;
    if (!overrideText) setInput("");
    setMentionOpen(false);
    setSkillMenuOpen(false);
    setModelMenuOpen(false);
    setErrorMsg(null);
    setStreaming(true);

    const refsToSend = [...attachedIds];
    const filesToSend = [...uploadedFiles];
    const textsToSend = [...uploadedTexts];
    setAttachedIds([]);
    setUploadedFiles([]);
    setUploadedTexts([]);

    const userMsg: AgentMessage = { id: `u-${Date.now()}`, role: "user", text };
    const asstId = `a-${Date.now()}`;
    const asstMsg: AgentMessage = { id: asstId, role: "assistant", text: "", thinking: "", tool_calls: [] };
    setMessages((prev) => [...prev, userMsg, asstMsg]);

    const ctrl = new AbortController();
    abortRef.current = ctrl;

    try {
      const resp = await fetch("/local_agent/canvas_agent/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: ctrl.signal,
        body: JSON.stringify({
          thread_id: threadId,
          text,
          project_id: projectId ?? "",
          selected_node_ids: selectedNodeIds,
          attached_node_ids: refsToSend,
          uploaded_images: filesToSend.map((f) => ({ name: f.name, ...(f.data ? { data: f.data } : {}), ...(f.url ? { url: f.url } : {}) })),
          uploaded_texts: textsToSend.map((t) => ({ name: t.name, content: t.content })),
          profile_id: selectedProfileId || agentCfg?.active_profile || "",
          skill_names: skillNames,
        }),
      });
      if (!resp.ok || !resp.body) {
        const errText = resp.status === 404
          ? "未检测到 ComfyUI-LocalAgent 画布 Agent 接口，请重启 ComfyUI"
          : `请求失败（HTTP ${resp.status}）`;
        throw new Error(errText);
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split("\n");
        buf = lines.pop() ?? "";
        for (const line of lines) {
          if (!line.startsWith("data: ")) continue;
          const raw = line.slice(6).trim();
          if (!raw) continue;
          let ev: Record<string, unknown>;
          try {
            ev = JSON.parse(raw) as Record<string, unknown>;
          } catch {
            continue;
          }
          if (ev.type === "thread" && typeof ev.thread_id === "string") {
            skipFetchThreadRef.current = ev.thread_id;
            setThreadId(ev.thread_id);
          } else if (ev.type === "delta" && typeof ev.delta === "string") {
            const delta = ev.delta;
            setMessages((prev) =>
              prev.map((m) => (m.id === asstId ? { ...m, text: m.text + delta } : m)),
            );
          } else if (ev.type === "thinking" && typeof ev.delta === "string") {
            const delta = ev.delta;
            setMessages((prev) =>
              prev.map((m) => (m.id === asstId ? { ...m, thinking: (m.thinking ?? "") + delta } : m)),
            );
          } else if (ev.type === "tool_start" && typeof ev.id === "string" && typeof ev.name === "string") {
            const chip: AgentToolChip = {
              id: ev.id,
              name: ev.name,
              status: "running",
              args: (ev.args as Record<string, unknown>) ?? undefined,
            };
            setMessages((prev) =>
              prev.map((m) =>
                m.id === asstId ? { ...m, tool_calls: [...(m.tool_calls ?? []), chip] } : m,
              ),
            );
          } else if (ev.type === "tool_done" && typeof ev.id === "string") {
            const st = ev.status === "error" ? "error" : "success";
            setMessages((prev) =>
              prev.map((m) =>
                m.id === asstId
                  ? {
                      ...m,
                      tool_calls: (m.tool_calls ?? []).map((t) =>
                        t.id === ev.id ? { ...t, status: st } : t,
                      ),
                    }
                  : m,
              ),
            );
            if (ev.mutated) {
              onRefreshCanvas();
            }
          } else if (ev.type === "ask" && typeof ev.ask_id === "string") {
            setPendingAsk({
              ask_id: ev.ask_id,
              node_id: String(ev.node_id ?? ""),
              node_kind: String(ev.node_kind ?? "workflow"),
            });
          } else if (ev.type === "error" && typeof ev.error === "string") {
            setErrorMsg(ev.error);
          }
        }
      }
      await queryClient.invalidateQueries({ queryKey: ["canvas-agent-threads", projectId] });
      await refetchThreads();
    } catch (err) {
      if ((err as Error)?.name !== "AbortError") {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setStreaming(false);
      setPendingAsk(null);
      abortRef.current = null;
    }
  };

  const handlePickLocalFiles = async (files: FileList | File[]) => {
    for (const file of Array.from(files)) {
      if (!file.type.startsWith("image/")) continue;
      const b64 = await new Promise<string>((resolve) => {
        const reader = new FileReader();
        reader.onload = () => {
          const res = typeof reader.result === "string" ? reader.result : "";
          resolve(res.includes(",") ? res.split(",")[1] ?? "" : res);
        };
        reader.readAsDataURL(file);
      });
      if (!b64) continue;
      setUploadedFiles((prev) => [...prev.slice(-3), { id: `${Date.now()}-${Math.random()}`, name: file.name || "图片", data: b64 }]);
    }
  };

  const handlePickDocFiles = async (files: FileList | File[], isWorkflow = false) => {
    for (const file of Array.from(files)) {
      const content = await file.text();
      if (!content.trim()) continue;
      setUploadedTexts((prev) => [
        ...prev.slice(-5),
        { id: `${Date.now()}-${Math.random()}`, name: file.name || "文档", content },
      ]);
      if (isWorkflow && !input.trim()) {
        setInput(`请分析工作流「${file.name}」的节点结构、输入输出端口及使用方法。`);
      }
    }
  };

  const autoFetchEditingProfile = editingPid
    ? draftConfig?.profiles?.[editingPid]
    : Object.values(draftConfig?.profiles ?? {})[0];

  useEffect(() => {
    if (!open || !showSettings || !editingPid || !autoFetchEditingProfile) return;
    const baseUrl = (autoFetchEditingProfile.base_url ?? "").trim();
    const apiKey = (autoFetchEditingProfile.api_key ?? "").trim();
    if (!baseUrl || !apiKey) return;
    const fetchKey = `${editingPid}|${autoFetchEditingProfile.provider}|${baseUrl}|${apiKey}`;
    if (lastAutoFetchKeyRef.current === fetchKey) return;

    const timer = window.setTimeout(async () => {
      lastAutoFetchKeyRef.current = fetchKey;
      try {
        const r = await fetch("/local_agent/models", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ profile: autoFetchEditingProfile, profile_id: editingPid }),
        });
        const d = (await r.json()) as { ok?: boolean; models?: string[] };
        if (d.ok && Array.isArray(d.models) && d.models.length > 0) {
          setFetchedModels(d.models);
          setDraftConfig((prev) => {
            if (!prev || !prev.profiles[editingPid]) return prev;
            const cur = prev.profiles[editingPid];
            return {
              ...prev,
              profiles: {
                ...prev.profiles,
                [editingPid]: {
                  ...cur,
                  available_models: d.models,
                  model: cur.model || d.models![0],
                },
              },
            };
          });
        }
      } catch {
        // ignore silent auto-fetch failure
      }
    }, 600);
    return () => window.clearTimeout(timer);
  }, [
    open,
    showSettings,
    editingPid,
    autoFetchEditingProfile?.provider,
    autoFetchEditingProfile?.base_url,
    autoFetchEditingProfile?.api_key,
  ]);

  if (!open) return null;

  const profilesMap = agentCfg?.profiles ?? {};
  const profileEntries = Object.entries(profilesMap);
  const activeProfileKey = selectedProfileId || agentCfg?.active_profile || profileEntries[0]?.[0] || "";
  const [activePid, activeModelOverride] = activeProfileKey.split("::");
  const activeProfileObj = profilesMap[activePid];
  const activeModelLabel = activeModelOverride || activeProfileObj?.model || activeProfileObj?.name || "选择模型";

  const draftProfilesMap = draftConfig?.profiles ?? {};
  const draftProfileEntries = Object.entries(draftProfilesMap);
  const editingProfile = editingPid ? draftProfilesMap[editingPid] : draftProfileEntries[0]?.[1];

  const filteredMentionNodes = nodes.filter((n) => {
    const q = mentionFilter.trim().toLowerCase();
    if (!q) return true;
    return n.title.toLowerCase().includes(q) || `#${n.seq ?? ""}`.includes(q) || n.type.toLowerCase().includes(q);
  });

  const updateEditingProfile = (patch: Partial<ModelProfile>) => {
    if (!draftConfig || !editingPid || !editingProfile) return;
    setDraftConfig({
      ...draftConfig,
      profiles: {
        ...draftConfig.profiles,
        [editingPid]: { ...editingProfile, ...patch },
      },
    });
  };

  return (
    <aside
      data-canvas-no-zoom
      onPointerDown={(e) => e.stopPropagation()}
      style={{ width: `${drawerWidth}px` }}
      className="fixed top-14 right-3 bottom-3 z-[55] flex max-w-[calc(100vw-24px)] flex-col overflow-hidden rounded-2xl border border-[var(--border)] bg-[var(--surface)] text-xs text-[var(--text)] shadow-2xl"
      aria-label="画布 Agent 面板"
    >
      {/* Left resize handle */}
      <div
        onPointerDown={startResizeDrag}
        className="absolute inset-y-0 left-0 z-10 w-1.5 cursor-col-resize hover:bg-[var(--accent)]/40"
        title="拖拽调整宽度"
      />

      {/* Header */}
      <div className="flex items-center justify-between gap-2 border-b border-[var(--border)] px-3 py-2.5">
        <div className="flex min-w-0 items-center gap-2">
          <span className="text-[13px] font-semibold">YoYo Agent · 画布</span>
          {selectedNodeIds.length > 0 ? (
            <span className="rounded bg-[var(--surface-3)] px-1.5 py-0.5 text-[10px] text-[var(--dim)]">
              已选 {selectedNodeIds.length}
            </span>
          ) : null}
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => {
              setShowSettings(false);
              setShowHistory((v) => !v);
            }}
            className={`rounded-md px-2 py-1 text-[11px] ${
              showHistory
                ? "bg-[var(--accent)] text-[var(--accent-ink)]"
                : "text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
            }`}
          >
            历史
          </button>
          <button
            type="button"
            onClick={handleNewThread}
            title="新建对话"
            className="flex h-7 w-7 items-center justify-center rounded-md text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
          >
            <IconPlus size={14} />
          </button>
          <button
            type="button"
            onClick={() => {
              setShowHistory(false);
              setShowSettings((v) => !v);
            }}
            title="模型配置 / 技能 / 画布记忆"
            className={`flex h-7 w-7 items-center justify-center rounded-md ${
              showSettings
                ? "bg-[var(--accent)] text-[var(--accent-ink)]"
                : "text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
            }`}
          >
            <IconSettingsGear size={14} />
          </button>
          <button
            type="button"
            onClick={onClose}
            title="关闭"
            className="flex h-7 w-7 items-center justify-center rounded-md text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
          >
            <IconX size={14} />
          </button>
        </div>
      </div>

      {/* Settings View (Models / Skills / Canvas Memories) */}
      {showSettings ? (
        <div className="flex flex-1 flex-col overflow-hidden bg-[var(--surface-2)]">
          <div className="flex gap-1 border-b border-[var(--border)] px-3 py-2">
            {(
              [
                ["models", "模型配置"],
                ["skills", "技能包 (Skills)"],
                ["memories", "画布记忆"],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                onClick={() => setSettingsTab(k)}
                className={`rounded-md px-2.5 py-1 text-[11px] font-medium ${
                  settingsTab === k
                    ? "bg-[var(--accent)] text-[var(--accent-ink)]"
                    : "text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="flex-1 space-y-3 overflow-y-auto p-3 text-[11px]">
            {settingsTab === "models" ? (
              !draftConfig || !editingProfile ? (
                <p className="py-4 text-center text-[var(--dim)]">
                  {cfgError ? "无法连接到 LocalAgent 后端，请确认 ComfyUI 已重启。" : "正在加载模型配置…"}
                </p>
              ) : (
                <>
                  <div className="flex items-center gap-1.5">
                    <select
                      value={editingPid}
                      onChange={(e) => {
                        setEditingPid(e.target.value);
                        setFetchedModels(draftConfig.profiles[e.target.value]?.available_models ?? []);
                      }}
                      className="min-w-0 flex-1 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[11px] text-[var(--text)]"
                    >
                      {draftProfileEntries.map(([id, p]) => (
                        <option key={id} value={id}>
                          {p.name || p.model || id} [{p.provider || "openai"}]
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      onClick={() => {
                        const nid = `profile-${Date.now().toString(36)}`;
                        const np: ModelProfile = {
                          name: "自定义模型",
                          provider: "openai",
                          base_url: "https://api.openai.com/v1",
                          api_key: "",
                          model: "gpt-4o",
                          max_tokens: 16384,
                          temperature: 0.3,
                          thinking_enabled: false,
                          thinking_budget: 4096,
                        };
                        setDraftConfig({
                          ...draftConfig,
                          profiles: { ...draftConfig.profiles, [nid]: np },
                        });
                        setEditingPid(nid);
                        setFetchedModels([]);
                      }}
                      className="rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 hover:bg-[var(--hover)]"
                    >
                      新增
                    </button>
                    {draftProfileEntries.length > 1 ? (
                      <button
                        type="button"
                        onClick={() => {
                          const nextProfiles = { ...draftConfig.profiles };
                          delete nextProfiles[editingPid];
                          const firstKey = Object.keys(nextProfiles)[0] ?? "";
                          setDraftConfig({
                            ...draftConfig,
                            active_profile:
                              draftConfig.active_profile === editingPid ? firstKey : draftConfig.active_profile,
                            profiles: nextProfiles,
                          });
                          setEditingPid(firstKey);
                        }}
                        className="rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-red-400 hover:bg-[var(--hover)]"
                      >
                        删除
                      </button>
                    ) : null}
                  </div>

                  <label className="block space-y-1">
                    <span className="text-[var(--dim)]">配置名称</span>
                    <input
                      value={editingProfile.name ?? ""}
                      onChange={(e) => updateEditingProfile({ name: e.target.value })}
                      className="w-full rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[var(--text)]"
                    />
                  </label>

                  <label className="block space-y-1">
                    <span className="text-[var(--dim)]">接口协议 (Provider)</span>
                    <select
                      value={editingProfile.provider || "openai"}
                      onChange={(e) =>
                        updateEditingProfile({
                          provider: e.target.value === "anthropic" ? "anthropic" : "openai",
                        })
                      }
                      className="w-full rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[var(--text)]"
                    >
                      <option value="openai">OpenAI 兼容 API</option>
                      <option value="anthropic">Anthropic 原生 API</option>
                    </select>
                  </label>

                  <label className="block space-y-1">
                    <span className="text-[var(--dim)]">Base URL</span>
                    <input
                      value={editingProfile.base_url ?? ""}
                      onChange={(e) => updateEditingProfile({ base_url: e.target.value })}
                      className="w-full rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[var(--text)]"
                    />
                  </label>

                  <label className="block space-y-1">
                    <span className="text-[var(--dim)]">API Key（与 ComfyUI YoYo Agent 共用）</span>
                    <input
                      type="password"
                      value={editingProfile.api_key ?? ""}
                      onChange={(e) => updateEditingProfile({ api_key: e.target.value })}
                      placeholder="填写新 Key 或保留掩码不变"
                      className="w-full rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[var(--text)]"
                    />
                  </label>

                  <div className="space-y-1">
                    <div className="flex items-center justify-between">
                      <span className="text-[var(--dim)]">模型名称 (Model)</span>
                      <button
                        type="button"
                        disabled={cfgBusy}
                        onClick={async () => {
                          setCfgBusy(true);
                          setCfgNotice(null);
                          try {
                            const r = await fetch("/local_agent/models", {
                              method: "POST",
                              headers: { "Content-Type": "application/json" },
                              body: JSON.stringify({ profile: editingProfile, profile_id: editingPid }),
                            });
                            const d = (await r.json()) as { ok?: boolean; models?: string[]; error?: string };
                            if (d.ok && Array.isArray(d.models)) {
                              setFetchedModels(d.models);
                              updateEditingProfile({ available_models: d.models });
                              setCfgNotice(`已拉取 ${d.models.length} 个模型`);
                            } else {
                              setCfgNotice(d.error || "拉取失败");
                            }
                          } finally {
                            setCfgBusy(false);
                          }
                        }}
                        className="text-[var(--accent)] hover:underline"
                      >
                        拉取模型
                      </button>
                    </div>
                    <input
                      value={editingProfile.model ?? ""}
                      onChange={(e) => updateEditingProfile({ model: e.target.value })}
                      className="w-full rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[var(--text)]"
                    />
                    {(fetchedModels.length > 0 ? fetchedModels : editingProfile.available_models ?? []).length > 0 ? (
                      <div className="space-y-1">
                        <div className="flex items-center justify-between text-[10px] text-[var(--dim)]">
                          <span>勾选常用模型（可多选，用于快捷切换）</span>
                          <span>
                            已选 {(editingProfile.selected_models ?? (editingProfile.model ? [editingProfile.model] : [])).length} 个
                          </span>
                        </div>
                        <div className="max-h-36 space-y-0.5 overflow-y-auto rounded-md border border-[var(--border)] bg-[var(--surface)] p-1">
                          {(fetchedModels.length > 0 ? fetchedModels : editingProfile.available_models ?? []).map((m) => {
                            const curSelected =
                              editingProfile.selected_models ?? (editingProfile.model ? [editingProfile.model] : []);
                            const checked = curSelected.includes(m);
                            return (
                              <label
                                key={m}
                                className="flex cursor-pointer items-center gap-1.5 rounded px-1.5 py-0.5 text-[11px] hover:bg-[var(--hover)]"
                              >
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={() => {
                                    const next = checked
                                      ? curSelected.filter((x) => x !== m)
                                      : [...curSelected, m];
                                    const nextModel =
                                      !checked && !editingProfile.model
                                        ? m
                                        : checked && editingProfile.model === m
                                          ? next[0] ?? ""
                                          : editingProfile.model;
                                    updateEditingProfile({ selected_models: next, model: nextModel });
                                  }}
                                />
                                <span className="min-w-0 flex-1 truncate">{m}</span>
                                {editingProfile.model === m ? (
                                  <span className="shrink-0 text-[10px] text-[var(--accent)]">默认</span>
                                ) : null}
                              </label>
                            );
                          })}
                        </div>
                      </div>
                    ) : null}
                  </div>

                  <div className="grid grid-cols-2 gap-2">
                    <label className="block space-y-1">
                      <span className="text-[var(--dim)]">Max Tokens</span>
                      <input
                        type="number"
                        value={editingProfile.max_tokens ?? 16384}
                        onChange={(e) => updateEditingProfile({ max_tokens: Number(e.target.value) || 16384 })}
                        className="w-full rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[var(--text)]"
                      />
                    </label>
                    <label className="block space-y-1">
                      <span className="text-[var(--dim)]">Temperature</span>
                      <input
                        type="number"
                        step="0.1"
                        value={editingProfile.temperature ?? 0.3}
                        onChange={(e) => {
                          const n = Number(e.target.value);
                          if (Number.isFinite(n)) updateEditingProfile({ temperature: n });
                        }}
                        className="w-full rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[var(--text)]"
                      />
                    </label>
                  </div>

                  <div className="flex items-center justify-between gap-2">
                    <label className="flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={Boolean(editingProfile.thinking_enabled)}
                        onChange={(e) => updateEditingProfile({ thinking_enabled: e.target.checked })}
                      />
                      <span>开启思考模式</span>
                    </label>
                    {editingProfile.thinking_enabled ? (
                      <input
                        type="number"
                        min={1024}
                        step={512}
                        value={editingProfile.thinking_budget ?? 4096}
                        onChange={(e) => updateEditingProfile({ thinking_budget: Number(e.target.value) || 4096 })}
                        className="w-24 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-0.5 text-[var(--text)]"
                        aria-label="思考预算"
                      />
                    ) : null}
                  </div>

                  {cfgNotice ? <p className="text-[var(--accent)]">{cfgNotice}</p> : null}

                  <div className="flex gap-2 pt-1">
                    <button
                      type="button"
                      disabled={cfgBusy}
                      onClick={async () => {
                        setCfgBusy(true);
                        setCfgNotice(null);
                        try {
                          const r = await fetch("/local_agent/test", {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({ profile: editingProfile, profile_id: editingPid }),
                          });
                          const d = (await r.json()) as { ok?: boolean; error?: string; latency_ms?: number };
                          setCfgNotice(d.ok ? `连接成功（${d.latency_ms ?? 0}ms）` : `失败：${d.error || "未知错误"}`);
                        } finally {
                          setCfgBusy(false);
                        }
                      }}
                      className="flex-1 rounded-md border border-[var(--border)] bg-[var(--surface)] py-1.5 hover:bg-[var(--hover)]"
                    >
                      测试连接
                    </button>
                    <button
                      type="button"
                      disabled={cfgBusy}
                      onClick={async () => {
                        setCfgBusy(true);
                        setCfgNotice(null);
                        try {
                          const payload = { ...draftConfig, active_profile: editingPid };
                          const r = await fetch("/local_agent/config", {
                            method: "PUT",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify(payload),
                          });
                          if (!r.ok) {
                            const d = (await r.json()) as { error?: string };
                            throw new Error(d.error || `HTTP ${r.status}`);
                          }
                          setSelectedProfileId(editingPid);
                          await queryClient.invalidateQueries({ queryKey: ["local-agent-config"] });
                          setCfgNotice("已保存并启用");
                        } catch (err) {
                          setCfgNotice(err instanceof Error ? err.message : "保存失败");
                        } finally {
                          setCfgBusy(false);
                        }
                      }}
                      className="flex-1 rounded-md bg-[var(--accent)] py-1.5 font-medium text-[var(--accent-ink)] hover:brightness-110"
                    >
                      保存并启用
                    </button>
                  </div>
                </>
              )
            ) : null}

            {settingsTab === "skills" ? (
              <>
                <p className="text-[var(--dim)]">与 ComfyUI YoYo Agent 共用同一套技能包（Skills）。</p>
                <div className="flex gap-1.5">
                  <input
                    value={githubUrl}
                    onChange={(e) => setGithubUrl(e.target.value)}
                    placeholder="粘贴 GitHub 仓库或 SKILL.md 链接导入…"
                    className="min-w-0 flex-1 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[var(--text)]"
                  />
                  <button
                    type="button"
                    disabled={cfgBusy || !githubUrl.trim()}
                    onClick={async () => {
                      setCfgBusy(true);
                      setCfgNotice(null);
                      try {
                        const r = await fetch("/local_agent/skills/import_github", {
                          method: "POST",
                          headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({ url: githubUrl.trim(), always: false }),
                        });
                        const d = (await r.json()) as { ok?: boolean; count?: number; error?: string };
                        if (!d.ok) throw new Error(d.error || "导入失败");
                        setGithubUrl("");
                        await refetchSkills();
                        setCfgNotice(`成功导入 ${d.count ?? 1} 个 Skill`);
                      } catch (err) {
                        setCfgNotice(err instanceof Error ? err.message : "导入失败");
                      } finally {
                        setCfgBusy(false);
                      }
                    }}
                    className="shrink-0 rounded-md bg-[var(--accent)] px-2.5 py-1 font-medium text-[var(--accent-ink)] disabled:opacity-40"
                  >
                    导入
                  </button>
                </div>

                <div className="flex gap-1.5">
                  <input
                    value={localSkillPath}
                    onChange={(e) => setLocalSkillPath(e.target.value)}
                    placeholder="粘贴本地目录或 SKILL.md 路径导入…"
                    className="min-w-0 flex-1 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[var(--text)]"
                  />
                  <button
                    type="button"
                    disabled={cfgBusy || !localSkillPath.trim()}
                    onClick={async () => {
                      setCfgBusy(true);
                      setCfgNotice(null);
                      try {
                        const r = await fetch("/local_agent/skills/import_local", {
                          method: "POST",
                          headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({ path: localSkillPath.trim(), always: false }),
                        });
                        const d = (await r.json()) as { ok?: boolean; count?: number; error?: string };
                        if (!d.ok) throw new Error(d.error || "导入失败");
                        setLocalSkillPath("");
                        await refetchSkills();
                        setCfgNotice(`成功导入 ${d.count ?? 1} 个 Skill`);
                      } catch (err) {
                        setCfgNotice(err instanceof Error ? err.message : "导入失败");
                      } finally {
                        setCfgBusy(false);
                      }
                    }}
                    className="shrink-0 rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-2.5 py-1 font-medium text-[var(--text)] hover:bg-[var(--hover)] disabled:opacity-40"
                  >
                    本地导入
                  </button>
                </div>

                <div className="space-y-1.5 rounded-lg border border-[var(--border)] bg-[var(--surface)] p-2">
                  <p className="font-medium text-[var(--text)]">新建技能</p>
                  <input
                    value={newSkillName}
                    onChange={(e) => setNewSkillName(e.target.value)}
                    placeholder="技能名称（英文短标识，如 storyboard）"
                    className="w-full rounded border border-[var(--border)] bg-[var(--surface-2)] px-2 py-1"
                  />
                  <input
                    value={newSkillDesc}
                    onChange={(e) => setNewSkillDesc(e.target.value)}
                    placeholder="一句话描述"
                    className="w-full rounded border border-[var(--border)] bg-[var(--surface-2)] px-2 py-1"
                  />
                  <label className="flex items-center gap-1.5 text-[var(--dim)]">
                    <input
                      type="checkbox"
                      checked={newSkillAlways}
                      onChange={(e) => setNewSkillAlways(e.target.checked)}
                    />
                    <span>始终自动注入（无需 / 召唤）</span>
                  </label>
                  <textarea
                    rows={3}
                    value={newSkillBody}
                    onChange={(e) => setNewSkillBody(e.target.value)}
                    placeholder="技能指令正文…"
                    className="w-full resize-y rounded border border-[var(--border)] bg-[var(--surface-2)] px-2 py-1"
                  />
                  <button
                    type="button"
                    disabled={!newSkillName.trim() || !newSkillBody.trim()}
                    onClick={async () => {
                      await fetch("/agent/skills", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                          name: newSkillName.trim(),
                          description: newSkillDesc.trim(),
                          body: newSkillBody.trim(),
                          always: newSkillAlways,
                        }),
                      });
                      setNewSkillName("");
                      setNewSkillDesc("");
                      setNewSkillBody("");
                      setNewSkillAlways(false);
                      await refetchSkills();
                    }}
                    className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-2)] py-1 hover:bg-[var(--hover)] disabled:opacity-40"
                  >
                    添加技能
                  </button>
                </div>

                {cfgNotice ? <p className="text-[var(--accent)]">{cfgNotice}</p> : null}

                <div className="space-y-1">
                  {skills.map((s) => (
                    <div
                      key={s.name}
                      className="flex items-center justify-between gap-2 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1.5"
                    >
                      <div className="min-w-0">
                        <p className="truncate font-medium">
                          /{s.name}
                          {s.always ? <span className="ml-1 text-[10px] text-[var(--accent)]">[常驻]</span> : null}
                        </p>
                        {s.description ? <p className="truncate text-[10px] text-[var(--dim)]">{s.description}</p> : null}
                      </div>
                      <button
                        type="button"
                        onClick={async () => {
                          await fetch(`/agent/skills/${encodeURIComponent(s.name)}`, { method: "DELETE" });
                          await refetchSkills();
                        }}
                        className="shrink-0 rounded p-1 text-[var(--dim)] hover:text-red-400"
                        title="删除技能"
                      >
                        <IconTrash size={12} />
                      </button>
                    </div>
                  ))}
                </div>
              </>
            ) : null}

            {settingsTab === "memories" ? (
              <>
                <p className="text-[var(--dim)]">仅属于「画布 Agent」的独立记忆（与 ComfyUI 记忆完全隔离）。</p>
                <div className="flex gap-1.5">
                  <input
                    value={newMemKey}
                    onChange={(e) => setNewMemKey(e.target.value)}
                    placeholder="记忆键（如：画风）"
                    className="w-24 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1"
                  />
                  <input
                    value={newMemVal}
                    onChange={(e) => setNewMemVal(e.target.value)}
                    placeholder="内容（如：胶片写实 85mm）"
                    className="min-w-0 flex-1 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1"
                  />
                  <button
                    type="button"
                    disabled={!newMemKey.trim() || !newMemVal.trim()}
                    onClick={async () => {
                      await fetch("/local_agent/canvas_agent/memories", {
                        method: "PUT",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ key: newMemKey.trim(), value: newMemVal.trim() }),
                      });
                      setNewMemKey("");
                      setNewMemVal("");
                      await refetchMemories();
                    }}
                    className="shrink-0 rounded-md bg-[var(--accent)] px-2.5 py-1 font-medium text-[var(--accent-ink)] disabled:opacity-40"
                  >
                    保存
                  </button>
                </div>
                <div className="space-y-1">
                  {Object.entries(canvasMemories).length === 0 ? (
                    <p className="py-3 text-center text-[var(--dim)]">暂无画布记忆</p>
                  ) : (
                    Object.entries(canvasMemories).map(([k, v]) => (
                      <div
                        key={k}
                        className="flex items-start justify-between gap-2 rounded-md border border-[var(--border)] bg-[var(--surface)] px-2 py-1.5"
                      >
                        <div className="min-w-0">
                          <span className="font-medium">{k}：</span>
                          <span className="text-[var(--dim)]">{v}</span>
                        </div>
                        <button
                          type="button"
                          onClick={async () => {
                            await fetch(`/local_agent/canvas_agent/memories/${encodeURIComponent(k)}`, {
                              method: "DELETE",
                            });
                            await refetchMemories();
                          }}
                          className="shrink-0 rounded p-0.5 text-[var(--dim)] hover:text-red-400"
                        >
                          <IconTrash size={12} />
                        </button>
                      </div>
                    ))
                  )}
                </div>
              </>
            ) : null}
          </div>
        </div>
      ) : (
        <>
          {/* History drawer */}
          {showHistory ? (
            <div className="max-h-48 overflow-y-auto border-b border-[var(--border)] bg-[var(--surface-2)] p-2">
              {threads.length === 0 ? (
                <p className="py-2 text-center text-[11px] text-[var(--dim)]">暂无历史会话</p>
              ) : (
                <div className="space-y-1">
                  {threads.map((th) => (
                    <div
                      key={th.id}
                      className={`flex items-center gap-1 rounded-md px-2 py-1.5 ${
                        th.id === threadId ? "bg-[var(--accent-soft)] text-[var(--accent)]" : "hover:bg-[var(--hover)]"
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => {
                          setThreadId(th.id);
                          setShowHistory(false);
                        }}
                        className="min-w-0 flex-1 truncate text-left text-[11px]"
                      >
                        {th.title || "未命名对话"}
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleDeleteThread(th.id)}
                        title="删除对话"
                        className="rounded p-0.5 text-[var(--dim)] hover:text-red-400"
                      >
                        <IconTrash size={12} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ) : null}

          {/* Messages */}
          <div ref={scrollRef} className="flex-1 space-y-3 overflow-y-auto p-3">
            {cfgError ? (
              <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-[11px] leading-5 text-amber-200">
                未检测到 ComfyUI-LocalAgent 后端，请重启 ComfyUI 后刷新。
              </div>
            ) : messages.length === 0 ? (
              <div className="space-y-1.5 rounded-xl border border-[var(--border)] bg-[var(--surface-2)] p-3 text-[11px] leading-5 text-[var(--dim)]">
                <p className="font-medium text-[var(--text)]">YoYo Agent · 画布创作助手</p>
                <p>独立会话与画布记忆，复用本地模型配置与 Skills。可查看画布节点与图片、反推/扩写提示词、新建并连接节点，以及辅助运行工作流。</p>
                <p>支持左下角 + 添加图片/脚本/资产，@ 引用画布节点，/ 调用技能。</p>
              </div>
            ) : (
              messages.map((m) => (
                <div key={m.id} className={`flex flex-col gap-1 ${m.role === "user" ? "items-end" : "items-start"}`}>
                  <div
                    className={`max-w-[94%] rounded-xl px-3 py-2 text-xs leading-5 ${
                      m.role === "user"
                        ? "bg-[var(--accent)] text-[var(--accent-ink)] whitespace-pre-wrap break-words"
                        : "border border-[var(--border)] bg-[var(--surface-2)] text-[var(--text)]"
                    }`}
                  >
                    {m.thinking ? (
                      <details
                        open={streaming && !m.text}
                        className="mb-1.5 rounded bg-[var(--surface)] px-2 py-1 text-[11px] text-[var(--dim)]"
                      >
                        <summary className="cursor-pointer select-none">
                          {streaming && !m.text ? "思考中…" : "思考过程"}
                        </summary>
                        <p className="mt-1 whitespace-pre-wrap">{m.thinking}</p>
                      </details>
                    ) : null}
                    {m.tool_calls && m.tool_calls.length > 0 ? (
                      <div className="mb-1.5 space-y-1">
                        <div className="flex flex-wrap gap-1">
                          {m.tool_calls.map((tc) => {
                            const expanded = expandedTools.has(tc.id);
                            return (
                              <button
                                key={tc.id}
                                type="button"
                                onClick={() =>
                                  setExpandedTools((prev) => {
                                    const next = new Set(prev);
                                    if (next.has(tc.id)) next.delete(tc.id);
                                    else next.add(tc.id);
                                    return next;
                                  })
                                }
                                className={`rounded px-1.5 py-0.5 text-[10px] ${
                                  tc.status === "error"
                                    ? "bg-red-500/15 text-red-300"
                                    : tc.status === "running"
                                      ? "bg-amber-500/15 text-amber-300"
                                      : "bg-emerald-500/15 text-emerald-300"
                                }`}
                                title={tc.args ? "点击查看参数" : undefined}
                              >
                                {TOOL_LABELS[tc.name] || tc.name}
                                {tc.status === "running" ? "…" : tc.status === "error" ? " 失败" : " 完成"}
                                {expanded ? " ▲" : tc.args ? " ▼" : ""}
                              </button>
                            );
                          })}
                        </div>
                        {m.tool_calls
                          .filter((tc) => expandedTools.has(tc.id) && tc.args)
                          .map((tc) => (
                            <pre
                              key={`${tc.id}-args`}
                              className="overflow-x-auto rounded bg-[var(--surface)] p-1.5 font-mono text-[10px] text-[var(--dim)]"
                            >
                              {JSON.stringify(tc.args, null, 2)}
                            </pre>
                          ))}
                      </div>
                    ) : null}
                    {m.role === "assistant" ? (
                      m.text ? (
                        <MarkdownText text={m.text} />
                      ) : streaming ? (
                        <span className="text-[var(--dim)]">生成中…</span>
                      ) : null
                    ) : (
                      m.text
                    )}
                  </div>
                  {m.role === "assistant" && m.text && !streaming ? (
                    <div className="flex items-center gap-2 px-1 text-[10px] text-[var(--dim)]">
                      <button
                        type="button"
                        onClick={async () => {
                          await navigator.clipboard.writeText(m.text);
                          setCopiedId(m.id);
                          setTimeout(() => setCopiedId((cur) => (cur === m.id ? null : cur)), 1500);
                        }}
                        className="flex items-center gap-1 hover:text-[var(--text)]"
                      >
                        {copiedId === m.id ? <IconCheck size={10} /> : null}
                        {copiedId === m.id ? "已复制" : "复制"}
                      </button>
                      <button
                        type="button"
                        onClick={() => void landMessageAsTextNode(m.text)}
                        className="hover:text-[var(--accent)]"
                      >
                        落地为文本卡片
                      </button>
                    </div>
                  ) : null}
                </div>
              ))
            )}

            {pendingAsk ? (
              <div className="space-y-2 rounded-xl border border-[var(--accent)]/50 bg-[var(--accent-soft)] p-3 text-[11px]">
                <p className="font-medium text-[var(--text)]">
                  确认运行节点 {pendingAsk.node_id}（{pendingAsk.node_kind}）？
                </p>
                <div className="flex gap-2">
                  <button
                    type="button"
                    disabled={pendingAsk.answering}
                    onClick={() => void answerPendingAsk(true)}
                    className="flex-1 rounded-md bg-[var(--accent)] py-1 font-medium text-[var(--accent-ink)]"
                  >
                    允许运行
                  </button>
                  <button
                    type="button"
                    disabled={pendingAsk.answering}
                    onClick={() => void answerPendingAsk(false)}
                    className="flex-1 rounded-md border border-[var(--border)] bg-[var(--surface)] py-1 text-[var(--text)]"
                  >
                    取消
                  </button>
                </div>
              </div>
            ) : null}

            {errorMsg ? (
              <div className="rounded-lg bg-red-500/10 px-2.5 py-1.5 text-[11px] text-red-300">
                {errorMsg}
              </div>
            ) : null}
          </div>

          {/* Composer — matches ComfyUI YoYo Agent toolbar layout */}
          <div ref={composerRef} className="relative space-y-1.5 border-t border-[var(--border)] bg-[var(--surface-2)] p-2.5">
            {mentionOpen ? (
              <div className="absolute right-2.5 bottom-full left-2.5 mb-1.5 flex max-h-52 flex-col rounded-xl border border-[var(--border)] bg-[var(--surface)] p-2 shadow-xl">
                <div className="mb-1.5 flex items-center gap-1 rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-2 py-1">
                  <IconSearch size={12} className="text-[var(--dim)]" />
                  <input
                    value={mentionFilter}
                    onChange={(e) => setMentionFilter(e.target.value)}
                    placeholder="搜索画布节点…"
                    autoFocus
                    className="min-w-0 flex-1 bg-transparent text-[11px] text-[var(--text)] outline-none"
                  />
                  <button type="button" onClick={() => setMentionOpen(false)} className="text-[var(--dim)]">
                    <IconX size={12} />
                  </button>
                </div>
                <div className="flex-1 space-y-0.5 overflow-y-auto">
                  {filteredMentionNodes.map((n) => {
                    const checked = attachedIds.includes(n.id);
                    return (
                      <button
                        key={n.id}
                        type="button"
                        onClick={() => {
                          if (!checked) {
                            setAttachedIds((prev) => [...prev, n.id]);
                            setInput((prev) => `${prev}${prev && !prev.endsWith(" ") ? " " : ""}@#${n.seq ?? n.id.slice(0, 4)}(${n.title}) `);
                          }
                          setMentionOpen(false);
                          setMentionFilter("");
                        }}
                        className={`flex w-full items-center justify-between gap-2 rounded px-2 py-1 text-left text-[11px] hover:bg-[var(--hover)] ${
                          checked ? "text-[var(--accent)]" : "text-[var(--text)]"
                        }`}
                      >
                        <span className="truncate">
                          {n.seq != null ? `#${String(n.seq).padStart(2, "0")} ` : ""}
                          {n.title}
                        </span>
                        <span className="shrink-0 text-[10px] text-[var(--dim)]">
                          {NODE_TYPE_LABEL[n.type] ?? n.type}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : null}

            {skillMenuOpen ? (
              <div className="absolute right-2.5 bottom-full left-2.5 mb-1.5 flex max-h-48 flex-col rounded-xl border border-[var(--border)] bg-[var(--surface)] p-2 shadow-xl">
                <div className="mb-1 flex items-center justify-between px-1 text-[11px] text-[var(--dim)]">
                  <span>选择技能包 (Skills)</span>
                  <button type="button" onClick={() => setSkillMenuOpen(false)}>
                    <IconX size={12} />
                  </button>
                </div>
                <div className="flex-1 space-y-0.5 overflow-y-auto">
                  {skills.length === 0 ? (
                    <p className="py-2 text-center text-[11px] text-[var(--dim)]">暂无技能包，请在右上角设置中导入</p>
                  ) : (
                    skills.map((s) => {
                      const active = skillNames.includes(s.name);
                      return (
                        <button
                          key={s.name}
                          type="button"
                          onClick={() => {
                            setSkillNames((prev) =>
                              prev.includes(s.name) ? prev.filter((x) => x !== s.name) : [...prev, s.name],
                            );
                            setSkillMenuOpen(false);
                          }}
                          className="flex w-full items-center justify-between gap-2 rounded px-2 py-1 text-left text-[11px] hover:bg-[var(--hover)]"
                        >
                          <div className="min-w-0">
                            <p className="truncate font-medium">/{s.name}</p>
                            {s.description ? <p className="truncate text-[10px] text-[var(--dim)]">{s.description}</p> : null}
                          </div>
                          {active ? <IconCheck size={12} className="shrink-0 text-[var(--accent)]" /> : null}
                        </button>
                      );
                    })
                  )}
                </div>
              </div>
            ) : null}

            {modelMenuOpen ? (
              <div className="absolute right-2.5 bottom-full mb-1.5 w-64 rounded-xl border border-[var(--border)] bg-[var(--surface)] p-1.5 shadow-xl">
                <div className="max-h-56 space-y-0.5 overflow-y-auto">
                  {profileEntries.flatMap(([id, p]) => {
                    const models =
                      Array.isArray(p.selected_models) && p.selected_models.length > 0
                        ? p.selected_models
                        : [p.model || ""];
                    return models.map((m) => {
                      const ref = models.length === 1 && !p.selected_models?.length ? id : m ? `${id}::${m}` : id;
                      const isCur =
                        activeProfileKey === ref ||
                        (!activeProfileKey.includes("::") && activePid === id && m === (p.model || ""));
                      return (
                        <button
                          key={`${id}::${m}`}
                          type="button"
                          onClick={() => {
                            setSelectedProfileId(ref);
                            setModelMenuOpen(false);
                          }}
                          className={`flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-[11px] hover:bg-[var(--hover)] ${
                            isCur ? "bg-[var(--accent-soft)] text-[var(--accent)]" : "text-[var(--text)]"
                          }`}
                        >
                          <div className="min-w-0">
                            <p className="truncate font-medium">{p.name || id}</p>
                            <p className="truncate text-[10px] text-[var(--dim)]">
                              {m || "未设置模型"} · {p.provider || "openai"}
                            </p>
                          </div>
                          {isCur ? <IconCheck size={12} className="shrink-0" /> : null}
                        </button>
                      );
                    });
                  })}
                </div>
                <div className="mt-1 border-t border-[var(--border)] pt-1">
                  <button
                    type="button"
                    onClick={() => {
                      setModelMenuOpen(false);
                      setSettingsTab("models");
                      setShowSettings(true);
                    }}
                    className="w-full rounded-lg px-2 py-1.5 text-left text-[11px] text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                  >
                    管理 / 添加模型配置…
                  </button>
                </div>
              </div>
            ) : null}

            {(attachedIds.length > 0 || skillNames.length > 0 || uploadedFiles.length > 0 || uploadedTexts.length > 0) ? (
              <div className="flex flex-wrap gap-1">
                {uploadedFiles.map((f) => (
                  <span
                    key={f.id}
                    className="inline-flex items-center gap-1 rounded-md bg-[var(--accent-soft)] px-1.5 py-0.5 text-[10px] text-[var(--accent)]"
                  >
                    <span className="max-w-[110px] truncate">{f.name}</span>
                    <button
                      type="button"
                      onClick={() => setUploadedFiles((prev) => prev.filter((x) => x.id !== f.id))}
                      className="hover:opacity-70"
                    >
                      <IconX size={10} />
                    </button>
                  </span>
                ))}
                {uploadedTexts.map((t) => (
                  <span
                    key={t.id}
                    className="inline-flex items-center gap-1 rounded-md bg-[var(--surface-3)] px-1.5 py-0.5 text-[10px] text-[var(--text)]"
                  >
                    <span className="max-w-[120px] truncate">{t.name}</span>
                    <button
                      type="button"
                      onClick={() => setUploadedTexts((prev) => prev.filter((x) => x.id !== t.id))}
                      className="hover:opacity-70"
                    >
                      <IconX size={10} />
                    </button>
                  </span>
                ))}
                {attachedIds.map((id) => {
                  const n = nodes.find((x) => x.id === id);
                  return (
                    <span
                      key={id}
                      className="inline-flex items-center gap-1 rounded-md bg-[var(--accent-soft)] px-1.5 py-0.5 text-[10px] text-[var(--accent)]"
                    >
                      <span>{n ? `${n.seq != null ? `#${n.seq} ` : ""}${n.title}` : id}</span>
                      <button
                        type="button"
                        onClick={() => setAttachedIds((prev) => prev.filter((x) => x !== id))}
                        className="hover:opacity-70"
                      >
                        <IconX size={10} />
                      </button>
                    </span>
                  );
                })}
                {skillNames.map((sn) => (
                  <span
                    key={sn}
                    className="inline-flex items-center gap-1 rounded-md bg-[var(--surface-3)] px-1.5 py-0.5 text-[10px] text-[var(--text)]"
                  >
                    <span>/{sn}</span>
                    <button
                      type="button"
                      onClick={() => setSkillNames((prev) => prev.filter((x) => x !== sn))}
                      className="hover:opacity-70"
                    >
                      <IconX size={10} />
                    </button>
                  </span>
                ))}
              </div>
            ) : null}

            <textarea
              value={input}
              onChange={(e) => {
                const v = e.target.value;
                setInput(v);
                if (v.endsWith("@")) {
                  setSkillMenuOpen(false);
                  setModelMenuOpen(false);
                  setMentionOpen(true);
                } else if (v.endsWith("/")) {
                  setMentionOpen(false);
                  setModelMenuOpen(false);
                  setSkillMenuOpen(true);
                } else {
                  if (mentionOpen && !v.includes("@")) setMentionOpen(false);
                  if (skillMenuOpen && !v.includes("/")) setSkillMenuOpen(false);
                }
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void sendMessageText();
                }
              }}
              onPaste={(e) => {
                const files = e.clipboardData?.files;
                if (files && files.length > 0) {
                  void handlePickLocalFiles(files);
                }
              }}
              placeholder="输入需求，@ 引用节点，/ 调用技能（Enter 发送）…"
              rows={2}
              className="min-h-[46px] max-h-28 w-full resize-none rounded-lg border border-[var(--border)] bg-[var(--surface)] px-2.5 py-1.5 text-xs leading-5 text-[var(--text)] outline-none focus:border-[var(--accent)]"
            />

            {plusMenuOpen ? (
              <div className="absolute bottom-full left-2.5 mb-1.5 w-60 rounded-xl border border-[var(--border)] bg-[var(--surface)] p-1.5 shadow-xl">
                {[
                  {
                    label: "上传本地图片",
                    onClick: () => {
                      setPlusMenuOpen(false);
                      fileInputRef.current?.click();
                    },
                  },
                  {
                    label: "上传文档 / 脚本 (.txt/.md/.json)",
                    onClick: () => {
                      setPlusMenuOpen(false);
                      docInputRef.current?.click();
                    },
                  },
                  {
                    label: `加入当前画布选中节点${selectedNodeIds.length > 0 ? ` (${selectedNodeIds.length})` : ""}`,
                    disabled: selectedNodeIds.length === 0,
                    onClick: () => {
                      setAttachedIds((prev) => [...new Set([...prev, ...selectedNodeIds])]);
                      setPlusMenuOpen(false);
                    },
                  },
                  {
                    label: "从「提示词库」插入",
                    onClick: () => {
                      setPlusMenuOpen(false);
                      setPromptPickerOpen(true);
                    },
                  },
                  {
                    label: "从「项目资产库」选图",
                    disabled: !projectId,
                    onClick: () => {
                      setPlusMenuOpen(false);
                      setAssetPickerOpen(true);
                    },
                  },
                  {
                    label: "分析本地工作流 (.json)",
                    onClick: () => {
                      setPlusMenuOpen(false);
                      wfInputRef.current?.click();
                    },
                  },
                ].map((item) => (
                  <button
                    key={item.label}
                    type="button"
                    disabled={item.disabled}
                    onClick={item.onClick}
                    className="w-full rounded-lg px-2.5 py-1.5 text-left text-[11px] text-[var(--text)] hover:bg-[var(--hover)] disabled:opacity-40"
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            ) : null}

            {promptPickerOpen ? (
              <div className="absolute right-2.5 bottom-full left-2.5 mb-1.5 flex max-h-52 flex-col rounded-xl border border-[var(--border)] bg-[var(--surface)] p-2 shadow-xl">
                <div className="mb-1 flex items-center justify-between px-1 text-[11px] text-[var(--dim)]">
                  <span>从提示词库插入</span>
                  <button type="button" onClick={() => setPromptPickerOpen(false)}>
                    <IconX size={12} />
                  </button>
                </div>
                <div className="flex-1 space-y-0.5 overflow-y-auto">
                  {promptsList.length === 0 ? (
                    <p className="py-2 text-center text-[11px] text-[var(--dim)]">提示词库为空</p>
                  ) : (
                    promptsList.map((pr) => (
                      <button
                        key={pr.id}
                        type="button"
                        onClick={() => {
                          setInput((prev) => `${prev}${prev ? "\n" : ""}${pr.content}`);
                          setPromptPickerOpen(false);
                        }}
                        className="w-full rounded px-2 py-1 text-left hover:bg-[var(--hover)]"
                      >
                        <p className="truncate text-[11px] font-medium text-[var(--text)]">{pr.title}</p>
                        <p className="truncate text-[10px] text-[var(--dim)]">{pr.content}</p>
                      </button>
                    ))
                  )}
                </div>
              </div>
            ) : null}

            {assetPickerOpen ? (
              <div className="absolute right-2.5 bottom-full left-2.5 mb-1.5 flex max-h-56 flex-col rounded-xl border border-[var(--border)] bg-[var(--surface)] p-2 shadow-xl">
                <div className="mb-1 flex items-center justify-between px-1 text-[11px] text-[var(--dim)]">
                  <span>从项目资产库选图</span>
                  <button type="button" onClick={() => setAssetPickerOpen(false)}>
                    <IconX size={12} />
                  </button>
                </div>
                <div className="flex-1 space-y-1 overflow-y-auto">
                  {assetsList.length === 0 ? (
                    <p className="py-2 text-center text-[11px] text-[var(--dim)]">当前项目暂无图片/视频资产</p>
                  ) : (
                    assetsList.map((a) => {
                      const imgUrl = a.kind === "video" ? a.posterUrl : (a.mediaUrl || a.posterUrl);
                      if (!imgUrl) return null;
                      return (
                        <button
                          key={a.id}
                          type="button"
                          onClick={() => {
                            setUploadedFiles((prev) => [
                              ...prev.slice(-3),
                              { id: a.id, name: a.title || "资产图", url: imgUrl },
                            ]);
                            setAssetPickerOpen(false);
                          }}
                          className="flex w-full items-center gap-2 rounded px-2 py-1 text-left hover:bg-[var(--hover)]"
                        >
                          <img src={imgUrl} alt="" className="h-8 w-8 shrink-0 rounded object-cover" />
                          <span className="min-w-0 flex-1 truncate text-[11px] text-[var(--text)]">{a.title}</span>
                        </button>
                      );
                    })
                  )}
                </div>
              </div>
            ) : null}

            <input
              ref={fileInputRef}
              type="file"
              accept="image/*"
              multiple
              className="hidden"
              onChange={(e) => {
                if (e.target.files?.length) void handlePickLocalFiles(e.target.files);
                e.target.value = "";
              }}
            />
            <input
              ref={docInputRef}
              type="file"
              accept=".txt,.md,.json,.csv,.yaml,.yml"
              multiple
              className="hidden"
              onChange={(e) => {
                if (e.target.files?.length) void handlePickDocFiles(e.target.files, false);
                e.target.value = "";
              }}
            />
            <input
              ref={wfInputRef}
              type="file"
              accept=".json,application/json"
              className="hidden"
              onChange={(e) => {
                if (e.target.files?.length) void handlePickDocFiles(e.target.files, true);
                e.target.value = "";
              }}
            />

            <div className="flex items-center justify-between gap-1.5">
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => {
                    setMentionOpen(false);
                    setSkillMenuOpen(false);
                    setModelMenuOpen(false);
                    setPromptPickerOpen(false);
                    setAssetPickerOpen(false);
                    setPlusMenuOpen((v) => !v);
                  }}
                  title="添加附件、脚本、提示词库或资产"
                  className="flex h-6 w-6 items-center justify-center rounded-md text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                >
                  <IconPlus size={14} />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setSkillMenuOpen(false);
                    setModelMenuOpen(false);
                    setMentionOpen((v) => !v);
                  }}
                  title="引用画布节点（图片直接看图）"
                  className="rounded-md px-2 py-1 text-[12px] font-medium text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                >
                  @
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setMentionOpen(false);
                    setModelMenuOpen(false);
                    setSkillMenuOpen((v) => !v);
                  }}
                  title="选择技能包 (Skills)"
                  className="rounded-md px-2 py-1 text-[12px] font-medium text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                >
                  /
                </button>
              </div>
              <div className="flex min-w-0 items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => {
                    setMentionOpen(false);
                    setSkillMenuOpen(false);
                    setModelMenuOpen((v) => !v);
                  }}
                  className="max-w-[140px] truncate rounded-md px-1.5 py-1 text-[11px] text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                  title="切换当前模型"
                >
                  {activeModelLabel} ▾
                </button>
                <span className="h-3.5 w-px bg-[var(--border)]" />
                <button
                  type="button"
                  onClick={() => void toggleRunMode()}
                  title="切换运行模式：询问=运行工作流前确认；自动=直接运行"
                  className="shrink-0 rounded-md px-1.5 py-1 text-[11px] text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                >
                  {runModeData?.mode === "auto" ? "自动 ▾" : "询问 ▾"}
                </button>
                {streaming ? (
                  <button
                    type="button"
                    onClick={() => abortRef.current?.abort()}
                    className="h-7 shrink-0 rounded-lg bg-red-600 px-3 text-xs font-medium text-white hover:bg-red-700"
                  >
                    停止
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={!input.trim()}
                    onClick={() => void sendMessageText()}
                    className="h-7 shrink-0 rounded-lg bg-[var(--accent)] px-3 text-xs font-medium text-[var(--accent-ink)] hover:brightness-110 disabled:opacity-40"
                  >
                    发送
                  </button>
                )}
              </div>
            </div>
          </div>
        </>
      )}
    </aside>
  );
}
