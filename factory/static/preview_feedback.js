/** Element picker and Quick Fix / Brainstorm feedback popover for Live Preview. */

const $ = (id) => document.getElementById(id);

function cssPath(el) {
  if (!el || el.nodeType !== 1) return "body";
  const tag = el.tagName.toLowerCase();
  if (el.id) return `${tag}#${el.id}`;
  const cls = typeof el.className === "string"
    ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).join(".")
    : "";
  return cls ? `${tag}.${cls}` : tag;
}

export function createPreviewFeedback(frame, getContext) {
  const pickBtn = $("pick-btn");
  const pop = $("comment-popover");
  const chip = $("picked-chip");
  const txt = $("comment-text");
  const statusEl = $("pop-status");
  let pickMode = false;
  let pickedInfo = null;
  let hoverBox = null;

  function openPopover(info) {
    pickedInfo = info;
    chip.textContent = info
      ? `${info.selector}${info.text ? ` — "${info.text}"` : ""}`
      : "General Preview Feedback (no specific element selected)";
    statusEl.textContent = "";
    pop.classList.remove("hidden");
    txt.focus();
  }

  function setPickMode(on) {
    pickMode = Boolean(on && !pickBtn.disabled);
    pickBtn.classList.toggle("active", pickMode);
    if (!pickMode && hoverBox) hoverBox.style.display = "none";
  }

  function attachPicker() {
    try {
      const doc = frame.contentDocument;
      if (!doc || !doc.body) return;
      hoverBox = doc.createElement("div");
      hoverBox.style.cssText = "position:fixed;pointer-events:none;border:2px solid #ffd166;background:rgba(255,209,102,0.16);z-index:2147483647;display:none;border-radius:3px;";
      doc.body.appendChild(hoverBox);
      doc.addEventListener("mousemove", (e) => {
        if (!pickMode || !e.target || e.target === hoverBox) return;
        const r = e.target.getBoundingClientRect();
        hoverBox.style.display = "block";
        hoverBox.style.left = `${r.left}px`;
        hoverBox.style.top = `${r.top}px`;
        hoverBox.style.width = `${r.width}px`;
        hoverBox.style.height = `${r.height}px`;
      }, true);
      doc.addEventListener("click", (e) => {
        if (!pickMode) return;
        e.preventDefault();
        e.stopPropagation();
        const t = e.target;
        const snippet = (t.innerText || t.value || t.getAttribute("aria-label") || "").trim().replace(/\s+/g, " ").slice(0, 80);
        setPickMode(false);
        openPopover({
          selector: cssPath(t),
          tag: t.tagName.toLowerCase(),
          text: snippet,
          url: frame.contentWindow.location.pathname,
        });
      }, true);
    } catch { /* ignore cross-origin or detached iframe */ }
  }

  pickBtn.onclick = () => setPickMode(!pickMode);
  $("general-comment-btn").onclick = () => { setPickMode(false); openPopover(null); };
  $("close-pop-btn").onclick = () => pop.classList.add("hidden");

  $("quick-fix-btn").onclick = async () => {
    const note = txt.value.trim();
    if (!note) return alert("Enter a change note first.");
    const { project, info } = getContext();
    const btn = $("quick-fix-btn");
    btn.disabled = true;
    statusEl.textContent = "Queueing change...";
    const entryLabel = (info && (info.rel_entry || info.adapter)) || "preview";
    const targetLine = pickedInfo
      ? `Target Element: ${pickedInfo.selector}${pickedInfo.text ? ` (text: "${pickedInfo.text}")` : ""}\nPreview Target: ${entryLabel}`
      : `Preview Target: ${entryLabel}`;
    const spec = `### 1) Goal\n${note}\n\n### 2) Context from Live Preview\n${targetLine}\n\n### 3) Constraints\nKeep changes surgical and scoped to this tweak.`;
    try {
      const res = await fetch("/api/scroll/stamp", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: note.slice(0, 56), spec, notebook: project,
          is_quick_fix: true, update_spec: false, auto_start: true, as_draft: false,
        }),
      });
      const data = await res.json();
      if (!res.ok || data.error) {
        statusEl.textContent = `Error: ${data.error || res.statusText}`;
      } else {
        const id = data.order_id || (data.order_ids || [])[0] || "Order";
        statusEl.textContent = data.queued
          ? (data.pending_slice ? `Queued ${id} (JIT) → Cauldron Queue ✓` : `Queued ${id} (${project}) → Cauldron Queue ✓`)
          : `Drafted ${id} (${project}) → Cauldron Drafts ✓`;
        setTimeout(() => pop.classList.add("hidden"), 1200);
        txt.value = "";
      }
    } catch (err) {
      statusEl.textContent = `Error: ${err}`;
    } finally {
      btn.disabled = false;
    }
  };

  $("brainstorm-btn").onclick = () => {
    const note = txt.value.trim();
    if (!note) return alert("Enter your idea or question first.");
    const { project, info } = getContext();
    localStorage.setItem("cauldron_preview_handoff", JSON.stringify({
      project,
      entry: (info && (info.rel_entry || info.adapter)) || "preview",
      element: pickedInfo,
      comment: note,
      ts: Date.now(),
    }));
    window.open("/#scroll", "_blank");
    statusEl.textContent = `Opened fresh Scroll chat in ${project} ✓`;
    txt.value = "";
  };

  return { attachPicker, setPickMode };
}
