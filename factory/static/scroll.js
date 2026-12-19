/** Scroll ES module entrypoint: workspace loading, HUD controls, and preview handoff. */

import { applyBlueprintState, initProjectControls, syncProjectControls } from "./scroll/blueprint.js";
import { loadChat, renderFeed, sendPromptText, wireComposer } from "./scroll/chat.js";
import { refreshProjectTree, syncScrollPreviewLink, wireFileControls } from "./scroll/files.js";
import {
  applyTheme,
  consumePreviewHandoff,
  consumeTroubleshootHandoff,
  syncScrollCapabilities,
  syncScrollModels,
  updateContextBadge,
} from "./scroll/hud.js";
import { wireModifiersAndBudget } from "./scroll/modifiers.js";
import { wireMediaControls } from "./scroll/media.js";
import { wireVoiceControls } from "./scroll/voice.js";
import {
  ensureBucketExpanded,
  renderSidebar,
  wireMoveModal,
  wireNbModal,
  wireSidebarToggles,
} from "./scroll/sidebar.js";
import { wireStampActions } from "./scroll/stamp.js";
import {
  CHATS_BUCKET,
  findChatSummary,
  isProjectBucket,
  newChatId,
  postScroll,
  scrollState,
  updateBudget,
} from "./scroll/state.js";

function updateModeUI() {
  updateContextBadge();
  syncScrollPreviewLink();
  refreshProjectTree();
  syncProjectControls();
}

function resetChat(bucket) {
  scrollState.activeBucket = bucket;
  scrollState.activeChatId = newChatId();
  scrollState.currentMessages = [];
  scrollState.activeChatTitle = "";
  scrollState.draftChat = { bucket, id: scrollState.activeChatId };
  scrollState.lastRetrieval = [];
  ensureBucketExpanded(bucket);
  document.getElementById("stamp-status").textContent = "";
  updateBudget({ instructions: 0, sources: 0, grounding: 0, history: 0, total: 0, limit: scrollState.contextBudget });
  renderSidebar(sidebarCallbacks);
  updateModeUI();
  renderFeed();
}

function selectChat(bucket, chatId) {
  scrollState.activeBucket = bucket;
  scrollState.activeChatId = chatId;
  scrollState.draftChat = null;
  scrollState.activeChatTitle = findChatSummary(bucket, chatId)?.title || "";
  renderSidebar(sidebarCallbacks);
  updateModeUI();
  loadChat(bucket, chatId);
}

const sidebarCallbacks = {
  onSelectChat: selectChat,
  onResetChat: resetChat,
  onRenderFeed: renderFeed,
  onRefresh: loadWorkspace,
};

async function loadWorkspace(reloadChat = false) {
  const res = await fetch("/api/scroll/notebooks");
  if (!res.ok) return;
  scrollState.workspace = await res.json();
  renderSidebar(sidebarCallbacks);
  updateModeUI();
  if (!scrollState.currentMessages.length) renderFeed();
  if (reloadChat) await loadChat(scrollState.activeBucket, scrollState.activeChatId);
}

async function createBucket(kind) {
  const label = kind === "project" ? "project" : "notebook";
  const name = prompt(`New ${label} name:`);
  if (!name || !name.trim()) return;
  const { ok, data: nb } = await postScroll("/api/scroll/notebooks", {
    name: name.trim(),
    instructions: "",
    kind,
  });
  if (ok) {
    scrollState.expandedNb = nb.slug;
    await loadWorkspace(false);
  }
}

function wireHudControls() {
  document.getElementById("toggle-sidebar-btn").onclick = () => document.getElementById("sidebar").classList.toggle("hidden");
  document.getElementById("stats-toggle-btn").onclick = (e) => {
    const open = !document.getElementById("stats-drawer").classList.toggle("hidden");
    e.target.textContent = open ? "Stats ▴" : "Stats ▾";
  };
  document.getElementById("model-select").onchange = async (e) => {
    const val = e.target.value;
    if (!val) return;
    const { ok, data } = await postScroll("/api/models", { scroll: val });
    if (!ok) return alert(data.error || "Failed to update Scroll model");
    if (window.parent !== window) window.parent.postMessage({ type: "models", active_model: val }, "*");
  };
  wireModifiersAndBudget({
    onBudgetChange: (limit) => {
      scrollState.contextBudget = limit;
      updateBudget({ ...scrollState.lastBudget, limit });
    },
  });
  updateBudget(scrollState.lastBudget);
  const initTheme = (() => {
    try {
      const pt = window.parent !== window ? window.parent.document?.documentElement?.dataset?.theme : "";
      if (pt === "light" || pt === "dark") return pt;
      const saved = localStorage.getItem("cauldron_theme");
      if (saved === "light" || saved === "dark") return saved;
    } catch { /* ignore */ }
    return "dark";
  })();
  applyTheme(initTheme);
  window.addEventListener("message", (e) => {
    if (e.data?.type === "theme" && (e.data.theme === "light" || e.data.theme === "dark")) {
      applyTheme(e.data.theme);
      renderSidebar(sidebarCallbacks);
    }
    if (e.data?.type === "models") syncScrollModels();
    if (e.data?.type === "tab" && e.data.tab === "scroll") {
      if (handleAllHandoffs()) return;
      syncProjectControls();
      if (isProjectBucket(scrollState.activeBucket) && !scrollState.draftChat && !document.getElementById("send-btn")?.disabled) {
        loadChat(scrollState.activeBucket, scrollState.activeChatId);
        refreshProjectTree();
      }
    }
  });

  document.getElementById("new-chat-btn").onclick = () => resetChat(CHATS_BUCKET);
  document.getElementById("new-nb-btn").onclick = () => createBucket("notebook");
  document.getElementById("new-proj-btn").onclick = () => createBucket("project");
  wireSidebarToggles();
}

const onHandoffReady = () => { renderSidebar(sidebarCallbacks); updateModeUI(); renderFeed(); };
const handleAllHandoffs = () =>
  consumeTroubleshootHandoff({ onReady: onHandoffReady }) || consumePreviewHandoff({ onReady: onHandoffReady });

wireHudControls();
initProjectControls({ onSendPrompt: sendPromptText });
wireNbModal({ onRefresh: loadWorkspace });
wireMoveModal({
  onMoved: async (dest, chatId) => {
    scrollState.activeBucket = dest;
    scrollState.activeChatId = chatId;
    scrollState.draftChat = null;
    if (dest !== CHATS_BUCKET) ensureBucketExpanded(dest);
    await loadWorkspace(true);
  },
});
wireFileControls();
wireMediaControls();
wireVoiceControls();
wireStampActions({ onAfterPin: syncScrollCapabilities });
wireComposer({
  onAfterSend: (data) => {
    if (data?.blueprint) applyBlueprintState(data.blueprint);
    loadWorkspace(false);
    if (data?.pinned_memory) syncScrollCapabilities();
  },
});

window.addEventListener("focus", handleAllHandoffs);
window.addEventListener("storage", (e) => {
  if ((e.key === "cauldron_preview_handoff" || e.key === "cauldron_troubleshoot_handoff") && e.newValue) handleAllHandoffs();
});

renderFeed();
loadWorkspace(false).then(() => handleAllHandoffs());
syncScrollModels();
syncScrollCapabilities();
setTimeout(() => { syncScrollPreviewLink(); handleAllHandoffs(); }, 400);
