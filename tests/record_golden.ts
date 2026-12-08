/**
 * Record golden API responses from the reference Bun YoYo Canvas server (port 3799)
 * using an isolated temp YOYO_LOCAL_ROOT.
 * Usage: bun tests/record_golden.ts
 */

import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const REF_CANVAS_DIR = "G:\\AI-Video-Director-Studio-main\\canvas";
const PORT = 3799;
const BASE_URL = `http://127.0.0.1:${PORT}`;
const GOLDEN_DIR = resolve(import.meta.dir, "golden");
const TEMP_ROOT = join(tmpdir(), `yoyo-golden-${Date.now()}`);

mkdirSync(TEMP_ROOT, { recursive: true });
mkdirSync(GOLDEN_DIR, { recursive: true });

// 1x1 red PNG base64
const TINY_PNG_B64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";

const proc = Bun.spawn(["bun", "./local/server.ts"], {
  cwd: REF_CANVAS_DIR,
  env: {
    ...process.env,
    YOYO_LOCAL_ROOT: TEMP_ROOT,
    YOYO_LOCAL_PORT: String(PORT),
    YOYO_LOCAL_HOST: "127.0.0.1",
  },
  stdout: "pipe",
  stderr: "pipe",
});

async function waitHealthy(): Promise<void> {
  for (let i = 0; i < 60; i++) {
    try {
      const r = await fetch(`${BASE_URL}/healthz`);
      if (r.ok) return;
    } catch {
      // wait
    }
    await Bun.sleep(150);
  }
  throw new Error("Reference Bun canvas failed to start on 3799");
}

type GoldenStep = {
  name: string;
  action: string;
  args: Record<string, unknown>;
  status: number;
  response: unknown;
};

async function call(
  name: string,
  action: string,
  args: Record<string, unknown>,
): Promise<{ step: GoldenStep; data: any }> {
  const res = await fetch(`${BASE_URL}/actions`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ action, args }),
  });
  const data = await res.json().catch(() => null);
  return {
    step: { name, action, args, status: res.status, response: data },
    data,
  };
}

try {
  await waitHealthy();
  const steps: GoldenStep[] = [];

  const s1 = await call("listProjects_empty", "listProjects", {});
  steps.push(s1.step);

  const s2 = await call("createProject", "createProject", { name: "Golden项目" });
  steps.push(s2.step);
  const projectId = s2.data.id as string;

  const s3 = await call("listProjects_one", "listProjects", {});
  steps.push(s3.step);

  const s4 = await call("getProject_initial", "getProject", { id: projectId });
  steps.push(s4.step);

  const textNodeId = "node-text-1";
  const imgNodeId = "node-img-1";

  const s5 = await call("addNode_text", "addNode", {
    projectId,
    node: {
      id: textNodeId,
      type: "text",
      title: "分镜提示词",
      x: 100,
      y: 120,
      width: 320,
      height: 220,
      content: "一只在星空下奔跑的橘猫",
      prompt: "一只在星空下奔跑的橘猫",
      status: "idle",
      hidden: false,
      groupId: null,
      color: null,
    },
  });
  steps.push(s5.step);

  const s6 = await call("addNode_image", "addNode", {
    projectId,
    node: {
      id: imgNodeId,
      type: "image",
      title: "角色图",
      x: 420,
      y: 120,
      width: 320,
      height: 220,
      content: "",
      prompt: "赛博朋克少女",
      status: "idle",
      hidden: false,
      groupId: null,
      color: null,
    },
  });
  steps.push(s6.step);

  const s7 = await call("saveGraph_with_edge", "saveGraph", {
    projectId,
    nodes: [
      {
        id: textNodeId,
        type: "text",
        title: "分镜提示词",
        x: 110,
        y: 130,
        width: 320,
        height: 220,
        content: "一只在星空下奔跑的橘猫",
        prompt: "一只在星空下奔跑的橘猫",
        status: "idle",
        hidden: false,
        groupId: null,
        color: null,
      },
      {
        id: imgNodeId,
        type: "image",
        title: "角色图",
        x: 450,
        y: 130,
        width: 320,
        height: 220,
        content: "",
        prompt: "赛博朋克少女",
        status: "idle",
        hidden: false,
        groupId: null,
        color: null,
      },
    ],
    edges: [{ id: "edge-1", fromNodeId: textNodeId, toNodeId: imgNodeId }],
    viewport: { x: 10, y: 20, zoom: 1.2 },
  });
  steps.push(s7.step);

  const s8 = await call("uploadMedia_image", "uploadMedia", {
    projectId,
    kind: "image",
    fileName: "sample.png",
    mimeType: "image/png",
    dataBase64: TINY_PNG_B64,
    x: 780,
    y: 120,
    width: 320,
    height: 320,
  });
  steps.push(s8.step);
  const uploadedNodeId = s8.data.node.id as string;

  const s8b = await call("replaceNodeMedia_image", "replaceNodeMedia", {
    nodeId: uploadedNodeId,
    fileName: "sample-v2.png",
    mimeType: "image/png",
    dataBase64: TINY_PNG_B64,
  });
  steps.push(s8b.step);

  const s9 = await call("addPrompt", "addPrompt", {
    title: "夜景模板",
    content: "霓虹灯光，电影质感",
  });
  steps.push(s9.step);
  const promptId = s9.data.id as string;

  const s10 = await call("listPrompts", "listPrompts", {});
  steps.push(s10.step);

  const s11 = await call("removePrompt", "removePrompt", { id: promptId });
  steps.push(s11.step);

  const s12 = await call("uploadAsset", "uploadAsset", {
    projectId,
    kind: "image",
    fileName: "hero.png",
    mimeType: "image/png",
    dataBase64: TINY_PNG_B64,
  });
  steps.push(s12.step);
  const assetId = s12.data.id as string;

  const s13 = await call("listAssets", "listAssets", { projectId });
  steps.push(s13.step);

  const s14 = await call("renameAsset", "renameAsset", {
    id: assetId,
    projectId,
    title: "主角立绘v2",
  });
  steps.push(s14.step);

  const s15 = await call("insertAssetToCanvas", "insertAssetToCanvas", {
    projectId,
    assetId,
    x: 800,
    y: 200,
  });
  steps.push(s15.step);

  const s16 = await call("removeAsset", "removeAsset", { id: assetId, projectId });
  steps.push(s16.step);

  const s17 = await call("renameProject", "renameProject", {
    id: projectId,
    name: "Golden项目-重命名",
  });
  steps.push(s17.step);

  const s18 = await call("listGenerationRecords", "listGenerationRecords", { projectId });
  steps.push(s18.step);

  const s19 = await call("deleteProject", "deleteProject", { id: projectId });
  steps.push(s19.step);

  writeFileSync(
    join(GOLDEN_DIR, "crud.json"),
    JSON.stringify({ recordedAt: new Date().toISOString(), steps }, null, 2),
    "utf8",
  );
  const failed = steps.filter((s) => s.status !== 200);
  console.log(`Recorded ${steps.length} golden steps (${failed.length} non-200) -> tests/golden/crud.json`);
  if (failed.length) {
    for (const f of failed) console.error(f.name, f.status, f.response);
    process.exitCode = 1;
  }
} finally {
  proc.kill();
  try {
    rmSync(TEMP_ROOT, { recursive: true, force: true });
  } catch {
    // ignore temp cleanup
  }
}
