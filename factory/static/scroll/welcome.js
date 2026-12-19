/** Bucket-specific empty chat welcome card renderer for Scroll. */

import { esc } from "./markdown.js";
import { CHATS_BUCKET, getBucketKind } from "./state.js";

const WELCOME_PROFILES = {
  chat: {
    intro: "Quick standalone Q&A, brainstorming, and ad-hoc synthesis without modifying any workspace.",
    ideas: [
      "Ask a quick technical question or compare architectural tradeoffs",
      "Use /grill to stress-test an idea or /distill to compress notes",
      "Save durable facts to long-term RAG memory with /pin",
    ],
    starters: [
      { label: "✦ Brainstorm an app", prompt: "Brainstorm a focused app idea with core features, UX flow, and simple tech stack: " },
      { label: "📋 Draft a spec", prompt: "Help me draft a crisp implementation spec for: " },
      { label: "🔍 Web research", prompt: "Research the best current options and tradeoffs for: " },
      { label: "🧪 Stress-test an idea", prompt: "/grill " },
    ],
  },
  notebook: {
    intro: "Source-grounded research backed by your uploaded notebook sources, optional Web/RAG, and memory.",
    ideas: [
      "Synthesize or cross-check uploaded source files in this notebook",
      "Enable Web or RAG in the composer for grounded citations",
      "Use /pin to store key findings in long-term RAG memory",
    ],
    starters: [
      { label: "✦ Summarize sources", prompt: "Summarize the key insights across my uploaded notebook sources." },
      { label: "🔍 Cross-check claims", prompt: "Cross-check the main claims in these sources and flag any gaps or contradictions." },
      { label: "📋 Draft a spec", prompt: "Turn these notebook findings into an actionable implementation spec: " },
      { label: "📌 Pin key facts", prompt: "/pin " },
    ],
  },
  project: {
    intro: "Plan features in plain English, inspect repo code, and click ⚡ Build This on any reply to ship.",
    ideas: [
      "Describe what you want to build or fix, then click ⚡ Build This or Save as Draft on the reply",
      "Reference @file or @folder/ to inspect and discuss files on disk",
      "Use Project Settings ⚙ for stack & libraries, or Roadmap ▾ for optional milestones",
    ],
    starters: [
      { label: "✦ Plan a feature", prompt: "Plan the next clean, minimal feature slice for this project: " },
      { label: "📋 Draft a spec", prompt: "Draft a focused build spec with acceptance checks for: " },
      { label: "🔍 Inspect codebase", prompt: "Review the current project structure and suggest the highest-leverage improvement." },
    ],
  },
};

export function buildWelcomeMarkup(bucket) {
  const kind = !bucket || bucket === CHATS_BUCKET ? "chat" : getBucketKind(bucket);
  const profile = WELCOME_PROFILES[kind] || WELCOME_PROFILES.chat;
  const heading = kind === "project"
    ? `New Chat in Project: ${bucket}`
    : (kind === "notebook" ? `New Chat in Notebook: ${bucket}` : "New Chat");
  const ideasHtml = profile.ideas.map((idea) => `<li>${esc(idea)}</li>`).join("");
  const chipsHtml = (profile.starters || [])
    .map((s) => `<button class="starter-chip" type="button" data-starter-prompt="${esc(s.prompt)}">${esc(s.label)}</button>`)
    .join("");
  return (
    `<div class="welcome-wrap">`
    + `<div class="empty-hint welcome-card" data-bucket-kind="${esc(kind)}">`
    + `<h3 class="welcome-title">${esc(heading)}</h3>`
    + `<p class="welcome-intro">${esc(profile.intro)}</p>`
    + `<ul class="welcome-ideas">${ideasHtml}</ul>`
    + `</div>`
    + `<div class="starter-chips" aria-label="Quick start prompts">${chipsHtml}</div>`
    + `</div>`
  );
}
