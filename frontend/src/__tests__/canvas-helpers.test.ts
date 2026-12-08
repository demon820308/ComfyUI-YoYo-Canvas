import { describe, expect, test } from "bun:test";
import {
  computeFitViewViewport,
  computePinchViewport,
  computeWheelZoomViewport,
  computeZoomToCenter,
  MAX_ZOOM,
  MIN_ZOOM,
  selectNodesInBox,
} from "../hooks/gesture-math";
import { EXTENSION_ENTRIES, toEdgeInput, toNodeInput } from "../app-helpers";
import {
  buildInputsByNodeId,
  collectNodeReferences,
  computeAnchoredPanelStyle,
  computeCanvasBackgroundStyle,
  computeSelectionBoxRect,
} from "../canvas-derived";
import type { CanvasEdge, CanvasNode } from "../types";
import { pickNextProjectId } from "../hooks/use-project-actions";

describe("gesture-math", () => {
  test("滚轮缩放保持鼠标下世界坐标不动且受上下限钳制", () => {
    const vp = { x: 100, y: 50, zoom: 1 };
    const next = computeWheelZoomViewport(vp, 300, 250, -100);
    expect(next.zoom).toBeCloseTo(1.1, 6);
    const wxBefore = (300 - vp.x) / vp.zoom;
    const wxAfter = (300 - next.x) / next.zoom;
    expect(wxAfter).toBeCloseTo(wxBefore, 6);

    expect(computeWheelZoomViewport({ x: 0, y: 0, zoom: MAX_ZOOM }, 0, 0, -500).zoom).toBe(MAX_ZOOM);
    expect(computeWheelZoomViewport({ x: 0, y: 0, zoom: MIN_ZOOM }, 0, 0, 500).zoom).toBe(MIN_ZOOM);
  });

  test("双指缩放保持起始中心世界坐标，选框命中忽略隐藏节点", () => {
    const vp = computePinchViewport({ x: 0, y: 0, zoom: 1 }, 100, 100, 50, 120, 110, 100);
    expect(vp.zoom).toBe(2);
    expect(vp.x).toBe(-80);
    expect(vp.y).toBe(-90);

    const nodes = [
      { id: "n1", x: 10, y: 10, width: 40, height: 40, hidden: false },
      { id: "n2", x: 20, y: 20, width: 40, height: 40, hidden: true },
      { id: "n3", x: 200, y: 200, width: 40, height: 40, hidden: false },
    ];
    const picked = selectNodesInBox(nodes, 0, 0, 100, 100, ["keep"]);
    expect([...picked]).toEqual(["keep", "n1"]);

    expect(computeFitViewViewport([], 800, 600)).toEqual({ x: 0, y: 0, zoom: 1 });
    const z = computeZoomToCenter({ x: 0, y: 0, zoom: 1 }, 800, 600, 2);
    expect(z).toEqual({ zoom: 2, x: -400, y: -300 });
  });
});

import {
  buildRememberedResolutionValues,
  computeAutoBindings,
  computeWidthHeightForMp,
  computeWorkflowImageSlotBadges,
  detectQuickAspectRatio,
  formatPortDefault,
  matchesPortKind,
  resolveConnectedMediaSize,
  type WorkflowPort,
  type WorkflowSummary,
} from "../components/workflow-utils";
import {
  buildVideoRelayPreviewPrompt,
  extractAudioCues,
  parseVideoRelayLastOffset,
} from "../components/ToolNodeBody";
import {
  collectVideoRelayPromptInput,
  nodePreviewText,
  parseVideoRelayConfig,
} from "../node-utils";

describe("app-helpers", () => {
  test("EXTENSION_ENTRIES 包含 7 类纯本地扩展工具入口", () => {
    expect(EXTENSION_ENTRIES.map((e) => e.type)).toEqual([
      "llm-prompt",
      "video-frames",
      "video-relay",
      "video-compose",
      "audio-extract",
      "image-mask",
      "sticky-note",
    ]);
    expect(EXTENSION_ENTRIES.find((e) => e.type === "llm-prompt")?.label).toBe("AI 提示词");
    expect(EXTENSION_ENTRIES.find((e) => e.type === "image-mask")?.label).toBe("绘制蒙版");
  });

  test("toNodeInput 与 toEdgeInput 仅保留保存契约字段", () => {
    const node = {
      id: "n1",
      projectId: "p1",
      type: "image",
      title: "t",
      x: 10,
      y: 20,
      width: 300,
      height: 200,
      content: "c",
      prompt: "p",
      status: "ready",
      hidden: false,
      groupId: null,
      color: null,
      freeResize: false,
      fontSize: null,
      genRatio: "1:1",
      genDuration: null,
      genMode: null,
      seq: 3,
      mediaUrl: "/blobs/ignored",
    } as unknown as CanvasNode;
    const mapped = toNodeInput(node);
    expect("mediaUrl" in mapped).toBe(false);
    expect("projectId" in mapped).toBe(false);
    expect(mapped.seq).toBe(3);

    const edge = { id: "e1", fromNodeId: "a", toNodeId: "b", projectId: "p1" } as unknown as CanvasEdge;
    expect(toEdgeInput(edge)).toEqual({ id: "e1", fromNodeId: "a", toNodeId: "b" });
  });

  test("collectNodeReferences 展开 group 成员并去重", () => {
    const target = { id: "t", type: "workflow" } as CanvasNode;
    const grp = { id: "g", type: "group" } as CanvasNode;
    const m1 = { id: "m1", type: "image", groupId: "g" } as CanvasNode;
    const m2 = { id: "m2", type: "text", groupId: "g" } as CanvasNode;
    const edges = [
      { id: "e1", fromNodeId: "g", toNodeId: "t" },
      { id: "e2", fromNodeId: "m1", toNodeId: "t" },
    ] as CanvasEdge[];
    const refs = collectNodeReferences(target, [target, grp, m1, m2], edges);
    expect(refs.map((r) => r.node.id)).toEqual(["m1", "m2"]);
    const map = buildInputsByNodeId([target, grp, m1, m2], edges);
    expect(map.get("t")?.map((n) => n.id)).toEqual(["m1", "m2"]);
  });

  test("computeCanvasBackgroundStyle 与 computeSelectionBoxRect", () => {
    expect(computeCanvasBackgroundStyle("blank", { x: 0, y: 0, zoom: 1 })).toEqual({
      backgroundImage: "none",
    });
    expect(
      computeSelectionBoxRect({
        startWorldX: 100,
        startWorldY: 80,
        currentWorldX: 40,
        currentWorldY: 120,
        additive: false,
        initialSelectedNodeIds: [],
      }),
    ).toEqual({ x: 40, y: 80, w: 60, h: 40 });
    const style = computeAnchoredPanelStyle({
      node: { x: 100, y: 50, width: 200, height: 100 } as CanvasNode,
      canvasSize: { width: 1200, height: 800 },
      viewport: { x: 0, y: 0, zoom: 1 },
      kbInset: 0,
      maxWidth: 620,
      maxHeightCap: "560px, 72vh",
      narrowMaxHeight: "min(62dvh, 560px)",
    });
    expect(style?.top).toBe(160);
  });

  test("pickNextProjectId 删除后选中下一个项目或回退到相邻/空", () => {
    const list = [{ id: "p1" }, { id: "p2" }, { id: "p3" }];
    expect(pickNextProjectId(list, "p1")).toBe("p2");
    expect(pickNextProjectId(list, "p2")).toBe("p3");
    expect(pickNextProjectId(list, "p3")).toBe("p2");
    expect(pickNextProjectId([{ id: "p1" }], "p1")).toBeNull();
    expect(pickNextProjectId(list, "missing")).toBe("p1");
  });

  test("video-relay 同时匹配并自动绑定到工作流的首帧图与提示词端口", () => {
    const relayNode = { id: "relay-1", type: "video-relay" } as CanvasNode;
    expect(matchesPortKind(relayNode, "image")).toBe(true);
    expect(matchesPortKind(relayNode, "text")).toBe(true);
    const wf = {
      id: "wf-i2v",
      name: "I2V",
      source: "saved",
      ports: [
        { key: "first", nodeId: "1", name: "首帧", kind: "image", role: "first_frame" },
        { key: "prompt", nodeId: "2", name: "提示词", kind: "text", role: "prompt" },
      ],
      outputs: [],
      updatedAt: 0,
    } as unknown as WorkflowSummary;
    const res = computeAutoBindings(wf, [relayNode], {});
    expect(res.changed).toBe(true);
    expect(res.bindings).toEqual({ first: "relay-1", prompt: "relay-1" });

    const cues = extractAudioCues("少年在街头奔跑，低沉沙哑男声，雨夜环境音");
    expect(cues).toBe("低沉沙哑男声；雨夜环境音");
    const preview = buildVideoRelayPreviewPrompt("继续向前走", "少年在街头奔跑，低沉沙哑男声");
    expect(preview).toContain("低沉沙哑男声");
    expect(preview).not.toContain("街头奔跑");

    const enSrc =
      "overall_soundscape: Cold mountain air moves steadily through the plum branches.\nnon_diegetic_music: A sparse guzheng pattern plays gently.";
    const enCues = extractAudioCues(enSrc);
    expect(enCues).not.toContain("overall_soundscape:");
    expect(enCues).not.toContain("non_diegetic_music:");
    expect(enCues).toContain("A sparse guzheng pattern plays gently.");
    const enPreview = buildVideoRelayPreviewPrompt("", enSrc);
    expect(enPreview.startsWith("Continue seamlessly")).toBe(true);
  });

  test("切换工作流清理失效端口键并重绑上游文本，且禁止文本错绑 number 端口", () => {
    const txtNode = { id: "txt-1", type: "text" } as CanvasNode;
    expect(matchesPortKind(txtNode, "text")).toBe(true);
    expect(matchesPortKind(txtNode, "number")).toBe(false);
    expect(matchesPortKind(txtNode, "select")).toBe(false);

    const wfNew = {
      id: "wf-new",
      name: "NewWF",
      source: "local",
      ports: [
        { key: "6.prompt", nodeId: "6", name: "正向提示词", kind: "text", role: "prompt" },
        { key: "40.value", nodeId: "40", name: "时长（秒）", kind: "number", role: "duration", defaultValue: 5.9999999999999964 },
      ],
      outputs: [{ nodeId: "15", name: "输出视频", kind: "video" }],
      updatedAt: 0,
    } as unknown as WorkflowSummary;

    // Stale key "94.value" from previous workflow must be pruned so txt-1 binds to "6.prompt"
    const res = computeAutoBindings(wfNew, [txtNode], { "94.value": "txt-1" });
    expect(res.changed).toBe(true);
    expect(res.bindings).toEqual({ "6.prompt": "txt-1" });

    // Float drift formatting
    expect(formatPortDefault(wfNew.ports[1] as WorkflowPort)).toBe("6");
    expect(
      formatPortDefault({
        key: "d",
        nodeId: "1",
        name: "重绘",
        kind: "number",
        defaultValue: 0.30000000000000004,
      }),
    ).toBe("0.3");

    // Universal width/height MP & aspect ratio helper
    expect(detectQuickAspectRatio(1536, 864)).toBe("16:9");
    expect(computeWidthHeightForMp(1536, 864, 2)).toEqual({ width: 1888, height: 1056 });

    // Follow connected input image size (32px aligned, preferring bound node)
    const imgA = { id: "img-a", type: "image", title: "图A", genSize: "1000x1500" } as CanvasNode;
    const imgB = { id: "img-b", type: "image", title: "图B", genSize: "1920x1080" } as CanvasNode;
    expect(resolveConnectedMediaSize([imgA, imgB], { "1.image": "img-b" })).toEqual({
      width: 1920,
      height: 1088,
      rawWidth: 1920,
      rawHeight: 1080,
      title: "图B",
    });

    // Multi-image workflow assigns 图片1 / 图片2 badges following port order
    const multiWfNode = {
      id: "wf-1",
      type: "workflow",
      title: "多图编辑",
      content: JSON.stringify({
        workflowId: "wf-multi",
        bindings: { "1.image": "img-b", "2.image": "img-a" },
      }),
    } as CanvasNode;
    const multiWf = {
      id: "wf-multi",
      name: "多图编辑",
      source: "local",
      ports: [
        { key: "1.image", nodeId: "1", name: "参考图 1", kind: "image", role: "reference_image" },
        { key: "2.image", nodeId: "2", name: "参考图 2", kind: "image", role: "reference_image" },
      ],
      outputs: [],
      updatedAt: 0,
    } as unknown as WorkflowSummary;
    const badges = computeWorkflowImageSlotBadges(
      [imgA, imgB, multiWfNode],
      new Map([["wf-1", [imgA, imgB]]]),
      [multiWf],
    );
    expect(badges.get("img-b")?.label).toBe("图片1");
    expect(badges.get("img-a")?.label).toBe("图片2");

    // video-relay offset parsing, wrapPrompt, upstream text combining & preview text
    expect(parseVideoRelayLastOffset('{"lastOffsetSec":0.25}')).toBe(0.25);
    expect(parseVideoRelayLastOffset('{"lastOffsetSec":-2}')).toBe(0.05);
    expect(parseVideoRelayLastOffset("legacy prompt")).toBe(0.05);
    expect(parseVideoRelayConfig('{"lastOffsetSec":0.25,"wrapPrompt":true}')).toEqual({
      lastOffsetSec: 0.25,
      wrapPrompt: true,
      h3Format: false,
      noDialogue: false,
      legacyPrompt: "",
    });
    expect(
      buildVideoRelayPreviewPrompt("Women raise weapons", "Soft female voice, steady rain", false, true),
    ).toContain("no dialogue, no speech, characters remain silent.");
    expect(
      buildVideoRelayPreviewPrompt(
        "integrated_multimodal_description: [Shot 1] Rain.\n\noverall_soundscape: Steady rain.\n\nnon_diegetic_music: None.",
        "",
        false,
        true,
      ),
    ).toContain("overall_soundscape: Steady rain. No dialogue, no spoken voice, characters remain silent.");
    expect(
      collectVideoRelayPromptInput(
        { type: "video-relay", content: '{"lastOffsetSec":0.05}', prompt: "镜头推近" } as CanvasNode,
        [{ type: "text", content: "人物抬头微笑", prompt: "" } as CanvasNode],
      ),
    ).toBe("镜头推近\n人物抬头微笑");
    expect(buildVideoRelayPreviewPrompt("镜头推近", "", false)).toBe("镜头推近");
    expect(buildVideoRelayPreviewPrompt("镜头推近", "", true)).toContain("紧接参考图");
    expect(
      nodePreviewText({
        type: "video-relay",
        content: '{"lastOffsetSec":0.25}',
        prompt: "镜头缓缓推进",
      } as CanvasNode),
    ).toBe("镜头缓缓推进");
    expect(
      nodePreviewText({
        type: "video-relay",
        content: '{"lastOffsetSec":0.25}',
        prompt: "",
      } as CanvasNode),
    ).toBe("");

    // Remembered resolution prefs apply to matching workflow ports & respect options/bounds
    const resValues = buildRememberedResolutionValues(
      [
        { key: "30.mp", nodeId: "30", name: "分辨率 (MP)", kind: "number", role: "megapixels", min: 0.1, max: 4 },
        { key: "30.ar", nodeId: "30", name: "宽高比", kind: "select", role: "aspect_ratio", options: ["16:9", "9:16"] },
        { key: "31.w", nodeId: "31", name: "宽度", kind: "number", role: "width", min: 256, max: 2048 },
        { key: "32.steps", nodeId: "32", name: "步数", kind: "number", role: "steps" },
      ],
      { megapixels: "0.44", aspect_ratio: "9:16", width: 4096 },
    );
    expect(resValues).toEqual({ "30.mp": "0.44", "30.ar": "9:16" });
  });
});
