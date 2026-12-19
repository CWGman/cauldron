/** Lightweight Markdown renderer and fenced code-block copy handler for Scroll. */

export function esc(s) {
  return String(s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
}

function renderInlineMd(s) {
  return esc(s)
    .replace(/`([^`]+)`/g, '<code class="md-inline">$1</code>')
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/\*(.+?)\*/g, "<em>$1</em>");
}

function extractCodeBlocks(src) {
  const codeBlocks = [];
  const text = src.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = codeBlocks.length;
    const label = lang ? `<span class="md-lang">${esc(lang)}</span>` : "<span></span>";
    codeBlocks.push(
      `<div class="md-code-wrap"><div class="md-code-head">${label}<button class="md-copy-btn" type="button">Copy</button></div><pre class="md-pre"><code>${esc(code.replace(/\n$/, ""))}</code></pre></div>`,
    );
    return `@@CODEBLOCK_${idx}@@`;
  });
  return { text, codeBlocks };
}

function renderLine(raw, ctx) {
  const line = raw.trim();
  if (!line) { ctx.closeLists(); return; }
  const cbMatch = line.match(/^@@CODEBLOCK_(\d+)@@$/);
  if (cbMatch) { ctx.closeLists(); ctx.out.push(ctx.codeBlocks[Number(cbMatch[1])]); return; }
  if (/^---+$/.test(line)) { ctx.closeLists(); ctx.out.push('<hr class="md-hr" />'); return; }
  const hMatch = line.match(/^(#{1,3})\s+(.+)$/);
  if (hMatch) {
    ctx.closeLists();
    const lvl = Math.min(3, hMatch[1].length) + 1;
    ctx.out.push(`<h${lvl} class="md-h">${renderInlineMd(hMatch[2])}</h${lvl}>`);
    return;
  }
  const ulMatch = line.match(/^[-*]\s+(.+)$/);
  if (ulMatch) {
    ctx.openList("ul");
    ctx.out.push(`<li>${renderInlineMd(ulMatch[1])}</li>`);
    return;
  }
  const olMatch = line.match(/^\d+\.\s+(.+)$/);
  if (olMatch) {
    ctx.openList("ol");
    ctx.out.push(`<li>${renderInlineMd(olMatch[1])}</li>`);
    return;
  }
  ctx.closeLists();
  ctx.out.push(`<p class="md-p">${renderInlineMd(raw)}</p>`);
}

export function renderMarkdownLite(text) {
  const { text: replaced, codeBlocks } = extractCodeBlocks(String(text || "").replace(/\r\n/g, "\n"));
  const ctx = {
    out: [],
    codeBlocks,
    listTag: null,
    closeLists() {
      if (!this.listTag) return;
      this.out.push(`</${this.listTag}>`);
      this.listTag = null;
    },
    openList(tag) {
      if (this.listTag && this.listTag !== tag) this.closeLists();
      if (!this.listTag) {
        this.out.push(`<${tag} class="md-list">`);
        this.listTag = tag;
      }
    },
  };
  for (const raw of replaced.split("\n")) renderLine(raw, ctx);
  ctx.closeLists();
  return `<div class="md-body">${ctx.out.join("")}</div>`;
}

export function wireCodeCopy(feedEl) {
  if (!feedEl) return;
  feedEl.addEventListener("click", async (e) => {
    const btn = e.target.closest(".md-copy-btn");
    if (!btn) return;
    const code = btn.closest(".md-code-wrap")?.querySelector("code")?.textContent || "";
    try {
      await navigator.clipboard.writeText(code);
      btn.textContent = "Copied";
      setTimeout(() => { btn.textContent = "Copy"; }, 1400);
    } catch {
      btn.textContent = "Failed";
    }
  });
}
