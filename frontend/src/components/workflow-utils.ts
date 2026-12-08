import type { CanvasNode } from "../types";

export type WorkflowPort = {
  key?: string;
  name: string;
  kind: "image" | "video" | "audio" | "text" | "number" | "select" | "media";
  role?: string;
  nodeId: string;
  defaultValue?: unknown;
  optional?: boolean;
  bypassed?: boolean;
  missingFile?: boolean;
  advanced?: boolean;
  unit?: string;
  step?: number;
  min?: number;
  max?: number;
  options?: unknown[];
};

export type WorkflowOutput = {
  name: string;
  nodeId: string;
  classType?: string;
  kind?: string;
  isSaveNode?: boolean;
  defaultEnabled?: boolean;
};

export type WorkflowSummary = {
  id: string;
  name: string;
  source?: string;
  ports: WorkflowPort[];
  outputs: WorkflowOutput[];
  warnings?: string[];
  updatedAt: number;
};

export type WorkflowNodeContent = {
  workflowId?: string;
  bindings?: Record<string, string>;
  values?: Record<string, string | number>;
  enabledOutputs?: string[];
  lastPromptId?: string | null;
};

export function portKeyOf(port: WorkflowPort): string {
  return port.key ?? port.name;
}

export function parseWorkflowContent(raw: string): WorkflowNodeContent {
  try {
    const obj = JSON.parse(raw || "{}");
    return obj && typeof obj === "object" ? (obj as WorkflowNodeContent) : {};
  } catch {
    return {};
  }
}

export function matchesPortKind(node: CanvasNode, kind: WorkflowPort["kind"]): boolean {
  if (kind === "image") return node.type === "image" || node.type === "image-mask" || node.type === "video-relay";
  if (kind === "video") return node.type === "video";
  if (kind === "audio") return node.type === "audio" || node.type === "video";
  if (kind === "media") return node.type === "video" || node.type === "audio" || node.type === "image" || node.type === "video-relay";
  if (kind === "select" || kind === "number") return false;
  return node.type === "text" || node.type === "sticky-note" || node.type === "video-relay";
}

function portAutoPriority(port: WorkflowPort, inp: CanvasNode): number {
  const role = port.role ?? port.kind;
  if (inp.type === "text" || inp.type === "sticky-note") {
    if (role === "system_prompt") return 999; // Never auto-claim system prompt
    if (role === "prompt") return 1;
    if (role === "lyrics") return 2;
    if (role === "negative_prompt") return 3;
    return 10;
  }
  if (inp.type === "video-relay") {
    if (role === "first_frame") return 1;
    if (role === "reference_image") return 2;
    if (port.kind === "image") return 3;
    if (port.kind === "media") return 4;
    if (role === "prompt") return 5;
    if (port.kind === "text") return 6;
    return 20;
  }
  if (inp.type === "image" || inp.type === "image-mask") {
    if (inp.type === "image-mask" && role === "mask") return 1;
    if (role === "first_frame") return 2;
    if (role === "last_frame") return 3;
    if (role === "reference_image") return 4;
    return 10;
  }
  if (inp.type === "video") {
    if (port.kind === "video") return 1;
    if (port.kind === "media") return 2;
    if (port.kind === "audio") return 5;
    return 10;
  }
  if (inp.type === "audio" && port.kind === "audio") return 1;
  return 10;
}

/** Auto-bind newly connected upstream nodes to matching empty ports by semantic role. */
export function computeAutoBindings(
  wf: WorkflowSummary,
  inputs: CanvasNode[],
  currentBindings: Record<string, string>,
): { bindings: Record<string, string>; changed: boolean } {
  const bindings = { ...currentBindings };
  const inputIds = new Set(inputs.map((n) => n.id));
  let changed = false;

  const validPortKeys = new Set<string>();
  for (const p of wf.ports) {
    validPortKeys.add(portKeyOf(p));
    validPortKeys.add(p.name);
  }

  for (const [k, srcId] of Object.entries(bindings)) {
    if (!validPortKeys.has(k) || (srcId && !inputIds.has(srcId))) {
      delete bindings[k];
      changed = true;
    }
  }

  const alreadyBound = new Set(Object.values(bindings));
  for (const inp of inputs) {
    if (inp.type === "video-relay") {
      // A video-relay node provides BOTH a last-frame image and a relay prompt:
      // bind up to 1 image/media port and 1 text port on the same workflow.
      const boundMedia = wf.ports.some(
        (p) => (p.kind === "image" || p.kind === "media") && bindings[portKeyOf(p)] === inp.id,
      );
      const boundText = wf.ports.some(
        (p) => p.kind === "text" && bindings[portKeyOf(p)] === inp.id,
      );
      if (!boundMedia) {
        const imgTarget = wf.ports
          .filter((p) => {
            const pk = portKeyOf(p);
            return !bindings[pk] && !bindings[p.name] && (p.kind === "image" || p.kind === "media");
          })
          .sort((a, b) => portAutoPriority(a, inp) - portAutoPriority(b, inp))[0];
        if (imgTarget) {
          bindings[portKeyOf(imgTarget)] = inp.id;
          changed = true;
        }
      }
      if (!boundText) {
        const txtTarget = wf.ports
          .filter((p) => {
            const pk = portKeyOf(p);
            return (
              !bindings[pk] &&
              !bindings[p.name] &&
              p.kind === "text" &&
              p.role !== "system_prompt"
            );
          })
          .sort((a, b) => portAutoPriority(a, inp) - portAutoPriority(b, inp))[0];
        if (txtTarget) {
          bindings[portKeyOf(txtTarget)] = inp.id;
          changed = true;
        }
      }
      continue;
    }
    if (alreadyBound.has(inp.id)) continue;
    const candidates = wf.ports
      .filter((p) => {
        const pk = portKeyOf(p);
        if (bindings[pk] || bindings[p.name]) return false;
        if (!matchesPortKind(inp, p.kind)) return false;
        if ((inp.type === "text" || inp.type === "sticky-note") && p.role === "system_prompt") {
          return false;
        }
        return true;
      })
      .sort((a, b) => portAutoPriority(a, inp) - portAutoPriority(b, inp));

    const target = candidates[0];
    if (target) {
      bindings[portKeyOf(target)] = inp.id;
      alreadyBound.add(inp.id);
      changed = true;
    }
  }
  return { bindings, changed };
}

export function formatNumericValue(val: unknown): string {
  if (val === undefined || val === null || val === "") return "";
  if (typeof val === "number" && Number.isFinite(val)) {
    const nearest = Math.round(val);
    if (Math.abs(val - nearest) < 1e-6) return String(nearest);
    return String(Number(val.toFixed(4)));
  }
  return String(val);
}

export function formatPortDefault(port: WorkflowPort): string {
  if (port.defaultValue === undefined || port.defaultValue === null) return "";
  if (port.kind === "number") return formatNumericValue(port.defaultValue);
  return String(port.defaultValue);
}

export function numericInputStep(port: WorkflowPort): number | "any" {
  if (typeof port.step === "number" && port.step > 0) return port.step;
  if (
    port.role === "megapixels" ||
    port.role === "denoise" ||
    port.role === "cfg" ||
    port.role === "duration" ||
    port.role === "fps"
  ) {
    return "any";
  }
  return 1;
}

export function workflowKindTag(wf: WorkflowSummary): string {
  const kinds = new Set((wf.outputs ?? []).map((o) => o.kind));
  if (kinds.has("video")) return "视频";
  if (kinds.has("audio")) return "音频";
  if (kinds.has("image")) return "图片";
  return "";
}

export function computeResolutionPreview(
  aspectRatio: string,
  megapixels: number,
  multiple = 32,
): { width: number; height: number } | null {
  const m = /(\d+(?:\.\d+)?)\s*[:/]\s*(\d+(?:\.\d+)?)/.exec(aspectRatio);
  if (!m) return null;
  const rw = Number(m[1]);
  const rh = Number(m[2]);
  if (!(rw > 0) || !(rh > 0) || !(megapixels > 0)) return null;
  const totalPx = megapixels * 1_000_000;
  const ratio = rw / rh;
  const rawW = Math.sqrt(totalPx * ratio);
  const rawH = Math.sqrt(totalPx / ratio);
  const w = Math.max(multiple, Math.round(rawW / multiple) * multiple);
  const h = Math.max(multiple, Math.round(rawH / multiple) * multiple);
  return { width: w, height: h };
}

export const QUICK_ASPECT_RATIOS = ["16:9", "9:16", "1:1", "3:2", "2:3", "4:3", "3:4"] as const;

/** Scale width & height to match a target megapixel budget while preserving aspect ratio (aligned to 32px). */
export function computeWidthHeightForMp(
  width: number,
  height: number,
  megapixels: number,
  multiple = 32,
): { width: number; height: number } | null {
  if (!(width > 0) || !(height > 0) || !(megapixels > 0)) return null;
  return computeResolutionPreview(`${width}:${height}`, megapixels, multiple);
}

/** Detect the closest standard ratio label for a given width & height (within 4% tolerance). */
export function detectQuickAspectRatio(width: number, height: number): string | null {
  if (!(width > 0) || !(height > 0)) return null;
  const target = width / height;
  let best: string | null = null;
  let bestDiff = 0.04;
  for (const r of QUICK_ASPECT_RATIOS) {
    const [rw, rh] = r.split(":").map(Number);
    if (!rw || !rh) continue;
    const diff = Math.abs(target - rw / rh) / (rw / rh);
    if (diff < bestDiff) {
      bestDiff = diff;
      best = r;
    }
  }
  return best;
}

export type SourceMediaSize = {
  width: number;
  height: number;
  rawWidth: number;
  rawHeight: number;
  title: string;
};

/** Extract 32px-aligned dimensions from the first bound (or connected) image/video upstream node. */
export function resolveConnectedMediaSize(
  inputs: CanvasNode[],
  bindings?: Record<string, string>,
  multiple = 32,
): SourceMediaSize | null {
  const boundIds = new Set(Object.values(bindings ?? {}).filter(Boolean));
  const mediaInputs = inputs.filter(
    (n) => (n.type === "image" || n.type === "video") && typeof n.genSize === "string" && n.genSize.includes("x"),
  );
  if (mediaInputs.length === 0) return null;
  const picked = mediaInputs.find((n) => boundIds.has(n.id)) ?? mediaInputs[0];
  if (!picked?.genSize) return null;
  const m = /^(\d+)\s*x\s*(\d+)$/i.exec(picked.genSize.trim());
  if (!m) return null;
  const rawWidth = Number(m[1]);
  const rawHeight = Number(m[2]);
  if (!(rawWidth > 0) || !(rawHeight > 0)) return null;
  return {
    width: Math.max(multiple, Math.round(rawWidth / multiple) * multiple),
    height: Math.max(multiple, Math.round(rawHeight / multiple) * multiple),
    rawWidth,
    rawHeight,
    title: picked.title || "输入媒体",
  };
}

export type WorkflowSlotBadge = {
  label: string;
  title: string;
};

/** Compute dynamic "图片1 / 图片2" badges for image nodes bound to multi-image workflow nodes. */
export function computeWorkflowImageSlotBadges(
  nodes: CanvasNode[],
  inputsByNodeId: Map<string, CanvasNode[]>,
  workflows: WorkflowSummary[],
): Map<string, WorkflowSlotBadge> {
  const wfById = new Map(workflows.map((w) => [w.id, w]));
  const result = new Map<string, WorkflowSlotBadge>();

  for (const wfNode of nodes) {
    if (wfNode.type !== "workflow") continue;
    const cfg = parseWorkflowContent(wfNode.content);
    const connected = inputsByNodeId.get(wfNode.id) ?? [];
    const connectedIds = new Set(connected.map((n) => n.id));
    const wf = cfg.workflowId ? wfById.get(cfg.workflowId) : undefined;

    if (wf) {
      const imgPorts = wf.ports.filter((p) => p.kind === "image" || p.kind === "media");
      if (imgPorts.length < 2) continue;
      imgPorts.forEach((port, idx) => {
        const boundId = cfg.bindings?.[portKeyOf(port)] ?? cfg.bindings?.[port.name];
        if (!boundId || !connectedIds.has(boundId) || result.has(boundId)) return;
        const slot = idx + 1;
        result.set(boundId, {
          label: `图片${slot}`,
          title: `${wf.name} · ${port.name}`,
        });
      });
    } else {
      const imgInputs = connected.filter(
        (n) => n.type === "image" || n.type === "image-mask" || n.type === "video-relay",
      );
      if (imgInputs.length < 2) continue;
      imgInputs.forEach((inp, idx) => {
        if (result.has(inp.id)) return;
        result.set(inp.id, {
          label: `图片${idx + 1}`,
          title: `${wfNode.title} · 图片${idx + 1}`,
        });
      });
    }
  }
  return result;
}

export type WorkflowUsageEntry = { count: number; lastUsed: number };
export type WorkflowUsageMap = Record<string, WorkflowUsageEntry>;
export const WORKFLOW_USAGE_STORAGE_KEY = "yoyo-lite-workflow-usage-v1";

export function loadWorkflowUsage(): WorkflowUsageMap {
  try {
    const raw = localStorage.getItem(WORKFLOW_USAGE_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? (parsed as WorkflowUsageMap) : {};
  } catch {
    return {};
  }
}

export function recordWorkflowUsage(workflowId: string): WorkflowUsageMap {
  const next = loadWorkflowUsage();
  const prev = next[workflowId];
  next[workflowId] = {
    count: (prev?.count ?? 0) + 1,
    lastUsed: Date.now(),
  };
  try {
    localStorage.setItem(WORKFLOW_USAGE_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // ignore quota errors
  }
  return next;
}

/** Sort workflows by highest usage count first, then most recently used, preserving server order for unused items. */
export function sortWorkflowsByUsage(
  workflows: WorkflowSummary[],
  usage: WorkflowUsageMap,
): WorkflowSummary[] {
  return workflows
    .map((wf, idx) => ({ wf, idx, u: usage[wf.id] }))
    .sort((a, b) => {
      const ca = a.u?.count ?? 0;
      const cb = b.u?.count ?? 0;
      if (cb !== ca) return cb - ca;
      const ta = a.u?.lastUsed ?? 0;
      const tb = b.u?.lastUsed ?? 0;
      if (tb !== ta) return tb - ta;
      return a.idx - b.idx;
    })
    .map((x) => x.wf);
}

export const RESOLUTION_PREFS_STORAGE_KEY = "yoyo-lite-resolution-prefs-v1";
export type ResolutionRole = "megapixels" | "aspect_ratio" | "width" | "height";
export type ResolutionPrefs = Partial<Record<ResolutionRole, string | number>>;

const RESOLUTION_ROLES = new Set<string>(["megapixels", "aspect_ratio", "width", "height"]);

export function isResolutionRole(role: string | undefined): role is ResolutionRole {
  return Boolean(role && RESOLUTION_ROLES.has(role));
}

export function loadRememberedResolutionPrefs(): ResolutionPrefs {
  try {
    const raw = localStorage.getItem(RESOLUTION_PREFS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return {};
    const out: ResolutionPrefs = {};
    for (const k of RESOLUTION_ROLES) {
      const v = (parsed as Record<string, unknown>)[k];
      if (typeof v === "string" || typeof v === "number") {
        out[k as ResolutionRole] = v;
      }
    }
    return out;
  } catch {
    return {};
  }
}

export function saveRememberedResolutionPrefs(patch: ResolutionPrefs): void {
  const next = { ...loadRememberedResolutionPrefs(), ...patch };
  try {
    localStorage.setItem(RESOLUTION_PREFS_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // ignore quota errors
  }
}

export function buildRememberedResolutionValues(
  ports: WorkflowPort[],
  prefs: ResolutionPrefs = loadRememberedResolutionPrefs(),
): Record<string, string | number> {
  const values: Record<string, string | number> = {};
  for (const port of ports) {
    if (!isResolutionRole(port.role)) continue;
    const saved = prefs[port.role];
    if (saved === undefined || saved === null || String(saved).trim() === "") continue;
    if (port.kind === "select") {
      const opts = (port.options ?? []).map(String);
      if (opts.length > 0 && !opts.includes(String(saved))) continue;
      values[portKeyOf(port)] = String(saved);
    } else if (port.kind === "number") {
      const n = Number(saved);
      if (!Number.isFinite(n)) continue;
      if (typeof port.min === "number" && n < port.min) continue;
      if (typeof port.max === "number" && n > port.max) continue;
      values[portKeyOf(port)] = String(saved);
    }
  }
  return values;
}

export const WORKFLOW_OUTPUTS_STORAGE_KEY = "yoyo-lite-workflow-outputs-v1";

export function loadRememberedOutputs(
  workflowId: string,
  validNodeIds?: Iterable<string>,
): string[] | undefined {
  try {
    const raw = localStorage.getItem(WORKFLOW_OUTPUTS_STORAGE_KEY);
    if (!raw) return undefined;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return undefined;
    const saved = (parsed as Record<string, unknown>)[workflowId];
    if (!Array.isArray(saved)) return undefined;
    const ids = saved.map((x) => String(x));
    if (!validNodeIds) return ids;
    const valid = new Set(validNodeIds);
    if (valid.size === 0) return ids;
    const filtered = ids.filter((id) => valid.has(id));
    // If all previously saved IDs disappeared after editing the workflow, fall back to defaults
    if (ids.length > 0 && filtered.length === 0) return undefined;
    return filtered;
  } catch {
    return undefined;
  }
}

export function saveRememberedOutputs(workflowId: string, enabledOutputs: string[]): void {
  try {
    const raw = localStorage.getItem(WORKFLOW_OUTPUTS_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    const map: Record<string, string[]> = parsed && typeof parsed === "object" ? parsed : {};
    map[workflowId] = [...enabledOutputs];
    localStorage.setItem(WORKFLOW_OUTPUTS_STORAGE_KEY, JSON.stringify(map));
  } catch {
    // ignore quota errors
  }
}
