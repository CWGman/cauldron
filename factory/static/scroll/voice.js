/** Capability-gated STT and TTS voice controls for Scroll (hidden when unconfigured). */

import { postScroll } from "./state.js";

const voiceCaps = { stt: false, tts: false };
let activeRecorder = null;
let activeAudio = null;

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const res = String(reader.result || "");
      const idx = res.indexOf(",");
      resolve(idx >= 0 ? res.slice(idx + 1) : res);
    };
    reader.onerror = () => reject(new Error("Could not read recorded audio"));
    reader.readAsDataURL(blob);
  });
}

export function applyVoiceCapabilities(caps = {}) {
  voiceCaps.stt = Boolean(caps?.stt);
  voiceCaps.tts = Boolean(caps?.tts);
  const sttBtn = document.getElementById("voice-stt-btn");
  if (sttBtn) sttBtn.classList.toggle("hidden", !voiceCaps.stt);
  document.querySelectorAll(".tts-play-btn").forEach((btn) => {
    btn.classList.toggle("hidden", !voiceCaps.tts);
  });
}

async function transcribeRecording(chunks, mime, btn) {
  btn.textContent = "…";
  btn.disabled = true;
  try {
    const blob = new Blob(chunks, { type: mime || "audio/webm" });
    const audioB64 = await blobToBase64(blob);
    const { ok, data } = await postScroll("/api/scroll/voice/stt", { audio_b64: audioB64, mime: blob.type || "audio/webm" });
    if (!ok) return alert(data.error || "STT transcription failed.");
    const text = String(data.text || "").trim();
    const inp = document.getElementById("prompt-input");
    if (text && inp) {
      inp.value = inp.value.trim() ? `${inp.value.trim()} ${text}` : text;
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      inp.focus();
    }
  } catch (err) {
    alert(err.message || "STT transcription failed.");
  } finally {
    btn.disabled = false;
    btn.textContent = "🎙";
    btn.classList.remove("recording");
  }
}

export function wireVoiceControls() {
  const btn = document.getElementById("voice-stt-btn");
  if (!btn) return;
  btn.onclick = async () => {
    if (!voiceCaps.stt) return;
    if (activeRecorder && activeRecorder.state === "recording") {
      activeRecorder.stop();
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      return alert("Microphone recording is not supported in this browser.");
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const chunks = [];
      const rec = new MediaRecorder(stream);
      activeRecorder = rec;
      rec.ondataavailable = (ev) => { if (ev.data?.size) chunks.push(ev.data); };
      rec.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        activeRecorder = null;
        transcribeRecording(chunks, rec.mimeType, btn);
      };
      btn.classList.add("recording");
      btn.textContent = "⏹";
      rec.start();
    } catch (err) {
      alert(err.message || "Microphone access denied.");
    }
  };
}

export function makeTtsButton(content) {
  const btn = document.createElement("button");
  btn.className = `link-btn tts-play-btn${voiceCaps.tts ? "" : " hidden"}`;
  btn.type = "button";
  btn.title = "Speak reply (TTS)";
  btn.textContent = "🔊 Listen";
  btn.onclick = async () => {
    if (!voiceCaps.tts) return;
    if (activeAudio) {
      activeAudio.pause();
      activeAudio = null;
    }
    btn.disabled = true;
    btn.textContent = "🔊 …";
    try {
      const { ok, data } = await postScroll("/api/scroll/voice/tts", { text: String(content || "").slice(0, 4000) });
      if (!ok || !data.audio_b64) return alert(data.error || "TTS playback failed.");
      const mime = data.mime || "audio/mpeg";
      const audio = new Audio(`data:${mime};base64,${data.audio_b64}`);
      activeAudio = audio;
      audio.onended = () => { if (activeAudio === audio) activeAudio = null; };
      await audio.play();
    } catch (err) {
      alert(err.message || "TTS playback failed.");
    } finally {
      btn.disabled = false;
      btn.textContent = "🔊 Listen";
    }
  };
  return btn;
}
