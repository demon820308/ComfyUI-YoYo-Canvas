/**
 * ComfyUI-YoYo-Canvas Frontend Extension
 * - Topbar button: "YoYo画布" (toggle full-screen pull-down drawer)
 * - Listens for postMessage from Lite canvas iframe (same-origin + source verified, yoyo-lite:* namespace)
 */

import { app } from "../../scripts/app.js";

const DRAWER_ID = "yoyo-canvas-lite-drawer-root";
const BACKDROP_ID = "yoyo-canvas-lite-drawer-backdrop";
const STYLE_ID = "yoyo-canvas-lite-ext-style";
const BTN_GROUP_ID = "yoyo-canvas-lite-topbar-group";

let drawerOpen = false;
let drawerEl = null;
let backdropEl = null;
let iframeEl = null;
let toggleBtnEl = null;
let animRafId = null;
let currentY = -100;
let velocityY = 0;

function injectStyles() {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement("style");
  style.id = STYLE_ID;
  style.textContent = `
    #${BACKDROP_ID} {
      position: fixed;
      inset: 0;
      z-index: 9998;
      background: rgba(0, 0, 0, 0.55);
      backdrop-filter: blur(2px);
      opacity: 0;
      display: none;
      pointer-events: none;
    }
    #${DRAWER_ID} {
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      bottom: 0;
      z-index: 9999;
      background: #111318;
      box-shadow: 0 24px 80px rgba(0, 0, 0, 0.85), 0 2px 0 rgba(59, 130, 246, 0.45);
      transform: translate3d(0, -100%, 0);
      display: none;
      pointer-events: none;
      will-change: transform;
    }
    #${DRAWER_ID} iframe {
      width: 100%;
      height: 100%;
      border: 0;
      display: block;
    }
    .yoyo-lite-topbar-group {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      margin-right: 8px;
    }
    .yoyo-lite-topbar-btn {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      height: 28px;
      padding: 0 10px;
      border-radius: 6px;
      border: 1px solid rgba(255,255,255,0.16);
      background: rgba(39,39,42,0.85);
      color: #f4f4f5;
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
      white-space: nowrap;
      transition: background 0.15s, border-color 0.15s;
    }
    .yoyo-lite-topbar-btn:hover {
      background: rgba(63,63,70,0.95);
      border-color: rgba(255,255,255,0.28);
    }
    .yoyo-lite-topbar-btn.active {
      background: #2563eb;
      border-color: #3b82f6;
      color: #ffffff;
    }
    .yoyo-lite-floating-fallback {
      position: fixed;
      top: 8px;
      right: 260px;
      z-index: 9600;
    }
  `;
  document.head.appendChild(style);
}

function ensureDrawer() {
  if (drawerEl) return drawerEl;
  injectStyles();

  backdropEl = document.createElement("div");
  backdropEl.id = BACKDROP_ID;
  document.body.appendChild(backdropEl);

  drawerEl = document.createElement("div");
  drawerEl.id = DRAWER_ID;

  iframeEl = document.createElement("iframe");
  iframeEl.title = "YoYo无限画布 Lite";
  iframeEl.src = "/yoyo_canvas_lite/?comfy=1";
  drawerEl.appendChild(iframeEl);
  document.body.appendChild(drawerEl);
  return drawerEl;
}

function animateDrawerTo(targetY) {
  if (animRafId !== null) {
    cancelAnimationFrame(animRafId);
    animRafId = null;
  }
  const stiffness = 280;
  const damping = 30;
  let lastTime = performance.now();

  if (targetY === 0) {
    drawerEl.style.display = "block";
    drawerEl.style.pointerEvents = "auto";
    backdropEl.style.display = "block";
  } else {
    drawerEl.style.pointerEvents = "none";
  }

  const step = (now) => {
    const dt = Math.min(0.032, Math.max(0.001, (now - lastTime) / 1000));
    lastTime = now;

    const displacement = currentY - targetY;
    const springForce = -stiffness * displacement;
    const dampingForce = -damping * velocityY;
    const accel = springForce + dampingForce;

    velocityY += accel * dt;
    currentY += velocityY * dt;

    const renderY = targetY === 0 ? Math.min(0, currentY) : currentY;
    const progress = Math.max(0, Math.min(1, 1 + renderY / 100));

    drawerEl.style.transform = `translate3d(0, ${renderY.toFixed(3)}%, 0)`;
    backdropEl.style.opacity = progress.toFixed(3);

    if (Math.abs(targetY - currentY) < 0.15 && Math.abs(velocityY) < 0.8) {
      currentY = targetY;
      velocityY = 0;
      drawerEl.style.transform = `translate3d(0, ${targetY}%, 0)`;
      backdropEl.style.opacity = targetY === 0 ? "1" : "0";
      if (targetY <= -100) {
        drawerEl.style.display = "none";
        backdropEl.style.display = "none";
      } else if (iframeEl) {
        try {
          iframeEl.focus();
        } catch {
          // ignore
        }
      }
      animRafId = null;
      return;
    }
    animRafId = requestAnimationFrame(step);
  };

  animRafId = requestAnimationFrame(step);
}

function setDrawerOpen(open) {
  ensureDrawer();
  drawerOpen = Boolean(open);
  if (toggleBtnEl) {
    toggleBtnEl.classList.toggle("active", drawerOpen);
    toggleBtnEl.textContent = drawerOpen ? "收起 YoYo画布" : "YoYo画布";
  }
  animateDrawerTo(drawerOpen ? 0 : -100);
  if (drawerOpen && iframeEl?.contentWindow) {
    try {
      iframeEl.contentWindow.postMessage({ type: "yoyo-lite:drawer-opened" }, window.location.origin);
    } catch {
      // ignore
    }
  }
}

function findAgentEntryButton() {
  const candidates = document.querySelectorAll("button, [role='button']");
  for (const el of candidates) {
    if (el.closest(`#${BTN_GROUP_ID}`) || el.closest(`#${DRAWER_ID}`)) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0 || rect.top > 80) continue;
    const text = (el.textContent || "").replace(/\s+/g, " ").trim();
    const aria = (el.getAttribute("aria-label") || "").trim();
    if (
      text.includes("智能代理") ||
      aria.includes("智能代理") ||
      text === "Agent" ||
      aria === "Agent"
    ) {
      return el;
    }
  }
  return null;
}

function mountTopbarButtons() {
  injectStyles();

  const allGroups = document.querySelectorAll(".yoyo-lite-topbar-group");
  for (let i = 1; i < allGroups.length; i++) {
    allGroups[i].remove();
  }

  let group = document.getElementById(BTN_GROUP_ID);
  if (!group) {
    group = document.createElement("div");
    group.id = BTN_GROUP_ID;
    group.className = "yoyo-lite-topbar-group";

    toggleBtnEl = document.createElement("button");
    toggleBtnEl.type = "button";
    toggleBtnEl.className = "yoyo-lite-topbar-btn";
    toggleBtnEl.textContent = "YoYo画布";
    toggleBtnEl.title = "打开 / 收起 YoYo画布";
    toggleBtnEl.addEventListener("click", () => setDrawerOpen(!drawerOpen));

    group.appendChild(toggleBtnEl);
  }

  const agentBtn = findAgentEntryButton();
  if (agentBtn && agentBtn.parentElement) {
    const targetParent = agentBtn.parentElement;
    if (group.parentElement !== targetParent || group.nextElementSibling !== agentBtn) {
      group.classList.remove("yoyo-lite-floating-fallback");
      targetParent.insertBefore(group, agentBtn);
    }
    return;
  }

  if (group.isConnected) return;

  if (app.menu?.settingsGroup?.element?.before && app.menu.settingsGroup.element.isConnected) {
    app.menu.settingsGroup.element.before(group);
  } else {
    group.classList.add("yoyo-lite-floating-fallback");
    document.body.appendChild(group);
  }
}

window.addEventListener("message", async (event) => {
  if (event.origin !== window.location.origin) return;
  if (iframeEl?.contentWindow && event.source !== iframeEl.contentWindow) return;
  const data = event.data;
  if (!data || typeof data !== "object") return;
  if (data.type === "yoyo-lite:close") {
    setDrawerOpen(false);
    return;
  }
  if (data.type === "yoyo-lite:request-active-workflow") {
    try {
      if (typeof app.graphToPrompt !== "function") {
        iframeEl?.contentWindow?.postMessage(
          { type: "yoyo-lite:active-workflow", error: "当前 ComfyUI 前端不支持 graphToPrompt" },
          window.location.origin
        );
        return;
      }
      const { workflow, output } = await app.graphToPrompt();
      const rawName = (app.extensionManager?.workflow?.activeWorkflow?.filename || "").replace(/\.json$/i, "");
      iframeEl?.contentWindow?.postMessage(
        {
          type: "yoyo-lite:active-workflow",
          name: rawName || "当前编辑器工作流",
          ui: workflow,
          api: output,
        },
        window.location.origin
      );
    } catch (err) {
      iframeEl?.contentWindow?.postMessage(
        { type: "yoyo-lite:active-workflow", error: err?.message || String(err) },
        window.location.origin
      );
    }
    return;
  }
  if (data.type === "yoyo-lite:open-workflow" && typeof data.workflowId === "string") {
    try {
      const wfId = data.workflowId;
      const wfMgr = app.extensionManager?.workflow;
      let matched = null;
      if (wfId.startsWith("local:") && wfMgr && Array.isArray(wfMgr.workflows)) {
        const rel = wfId.slice("local:".length).replace(/\\/g, "/").replace(/^\/+/, "");
        const relNoExt = rel.replace(/\.json$/i, "");
        matched =
          wfMgr.workflows.find((w) => {
            const wp = String(w?.path || "").replace(/\\/g, "/");
            const ff = String(w?.fullFilename || "").replace(/\\/g, "/");
            const fn = String(w?.filename || "");
            return wp === `workflows/${rel}` || wp.endsWith(`/${rel}`) || ff === rel || fn === relNoExt || fn === rel;
          }) || null;
      }

      // Note: app.extensionManager.workflow is useWorkflowStore() (NOT useWorkflowService()).
      // Calling wfMgr.openWorkflow() only switches the tab pill without loading graph nodes!
      // We must load the workflow data and pass `matched` to app.loadGraphData(..., matched).
      if (matched && typeof app.loadGraphData === "function") {
        if (!matched.isLoaded && typeof matched.load === "function") {
          await matched.load();
        }
        matched.changeTracker?.prepareForSave?.();
        let graphData = matched.activeState || matched.initialState || null;
        if (!graphData && typeof matched.content === "string" && matched.content.trim()) {
          try {
            graphData = JSON.parse(matched.content);
          } catch {
            graphData = null;
          }
        }
        if (!graphData) {
          const resp = await fetch(`/yoyo_canvas_lite/workflows/${encodeURIComponent(wfId)}`);
          if (resp.ok) {
            const wf = await resp.json();
            graphData = wf?.ui || null;
          }
        }
        if (graphData) {
          await app.loadGraphData(graphData, true, true, matched);
          setDrawerOpen(false);
          return;
        }
      }

      const resp = await fetch(`/yoyo_canvas_lite/workflows/${encodeURIComponent(wfId)}`);
      if (!resp.ok) {
        alert("无法加载工作流");
        return;
      }
      const wf = await resp.json();
      if (wf?.ui && typeof app.loadGraphData === "function") {
        const base = (String(wf.name || "workflow").split("/").pop() || "workflow").replace(/\.json$/i, "");
        await app.loadGraphData(wf.ui, true, true, matched || base);
        setDrawerOpen(false);
      }
    } catch (err) {
      alert(`加载工作流失败：${err?.message || String(err)}`);
    }
  }
});

app.registerExtension({
  name: "ComfyUI.YoYoCanvasLite",
  commands: [
    {
      id: "YoYoCanvasLite.ToggleDrawer",
      label: "打开/收起 YoYo画布",
      function: () => setDrawerOpen(!drawerOpen),
    },
  ],
  setup() {
    if (window.__yoyoCanvasLiteSetupDone) return;
    window.__yoyoCanvasLiteSetupDone = true;
    mountTopbarButtons();
    setTimeout(() => ensureDrawer(), 300);
    let pendingRaf = null;
    const observer = new MutationObserver(() => {
      if (pendingRaf !== null) return;
      pendingRaf = requestAnimationFrame(() => {
        pendingRaf = null;
        mountTopbarButtons();
      });
    });
    observer.observe(document.body, { childList: true, subtree: true });
  },
});
