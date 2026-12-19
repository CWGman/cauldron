/** Composer local file attachment queue and chip bar for Scroll. */

const pendingAttachments = [];

export function renderAttachmentsBar() {
  let bar = document.getElementById("pending-attachments");
  const comp = document.querySelector(".composer");
  if (!comp) return;
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "pending-attachments";
    bar.className = "pending-attachments";
    comp.prepend(bar);
  }
  bar.innerHTML = "";
  pendingAttachments.forEach((att, idx) => {
    const chip = document.createElement("span");
    chip.className = "att-chip";
    chip.textContent = `${att.label} ×`;
    chip.title = "Click to remove attachment";
    chip.onclick = () => {
      pendingAttachments.splice(idx, 1);
      renderAttachmentsBar();
    };
    bar.appendChild(chip);
  });
}

export function queueAttachment(label, content) {
  const clipped = content.length > 8000 ? `${content.slice(0, 8000)}\n... [clipped to 8k chars]` : content;
  pendingAttachments.push({ label, content: clipped });
  renderAttachmentsBar();
}

export function consumePendingAttachments() {
  if (!pendingAttachments.length) return "";
  const block = pendingAttachments
    .map((a) => `\n\n--- Attached: ${a.label} ---\n${a.content}`)
    .join("");
  pendingAttachments.length = 0;
  renderAttachmentsBar();
  return block;
}

export function insertMentionInComposer(relPath) {
  const inp = document.getElementById("prompt-input");
  if (!inp) return;
  const val = inp.value;
  const hasPos = typeof inp.selectionStart === "number" && typeof inp.selectionEnd === "number";
  const start = hasPos ? inp.selectionStart : val.length;
  const end = hasPos ? inp.selectionEnd : val.length;
  const lead = start > 0 && !/\s$/.test(val.slice(0, start)) ? " " : "";
  const insert = `${lead}@${relPath} `;
  inp.value = val.slice(0, start) + insert + val.slice(end);
  const caret = start + insert.length;
  inp.focus();
  inp.setSelectionRange(caret, caret);
  inp.dispatchEvent(new Event("input", { bubbles: true }));
}

export function wireLocalAttachments() {
  const btn = document.getElementById("attach-file-btn");
  const inp = document.getElementById("local-file-input");
  if (!btn || !inp) return;
  btn.onclick = () => inp.click();
  inp.onchange = async (e) => {
    for (const file of Array.from(e.target.files || [])) {
      queueAttachment(file.name, await file.text());
    }
    e.target.value = "";
  };
}
