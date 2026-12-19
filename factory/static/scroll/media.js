/** Client-side ephemeral media compression (<=1280px WebP/JPEG) and short-video keyframe extraction. */

const MAX_DIM = 1280;
const MAX_VIDEO_FRAMES = 4;
const MAX_MEDIA_ITEMS = 6;
const pendingMedia = [];

function fitDimensions(w, h, maxDim = MAX_DIM) {
  const sw = Math.max(1, Number(w || 1));
  const sh = Math.max(1, Number(h || 1));
  const longest = Math.max(sw, sh);
  if (longest <= maxDim) return { width: sw, height: sh };
  const scale = maxDim / longest;
  return { width: Math.max(1, Math.round(sw * scale)), height: Math.max(1, Math.round(sh * scale)) };
}

function encodeCanvas(canvas) {
  const webp = canvas.toDataURL("image/webp", 0.82);
  if (webp.startsWith("data:image/webp;base64,")) return { dataUrl: webp, mime: "image/webp" };
  return { dataUrl: canvas.toDataURL("image/jpeg", 0.84), mime: "image/jpeg" };
}

function downscaleImageFile(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      try {
        const { width, height } = fitDimensions(img.naturalWidth || img.width, img.naturalHeight || img.height);
        const canvas = document.createElement("canvas");
        canvas.width = width;
        canvas.height = height;
        canvas.getContext("2d").drawImage(img, 0, 0, width, height);
        const { dataUrl, mime } = encodeCanvas(canvas);
        resolve({ kind: "image", name: file.name, mime, width, height, data_url: dataUrl });
      } catch (err) {
        reject(err);
      } finally {
        URL.revokeObjectURL(url);
      }
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error(`Could not decode image: ${file.name}`));
    };
    img.src = url;
  });
}

function seekVideo(video, timeSec) {
  return new Promise((resolve, reject) => {
    const onSeeked = () => { cleanup(); resolve(); };
    const onErr = () => { cleanup(); reject(new Error("Video seek failed")); };
    const cleanup = () => {
      video.removeEventListener("seeked", onSeeked);
      video.removeEventListener("error", onErr);
    };
    video.addEventListener("seeked", onSeeked, { once: true });
    video.addEventListener("error", onErr, { once: true });
    video.currentTime = Math.max(0, timeSec);
  });
}

async function extractVideoKeyframes(file) {
  const url = URL.createObjectURL(file);
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.preload = "auto";
  video.src = url;
  try {
    await new Promise((resolve, reject) => {
      video.onloadedmetadata = resolve;
      video.onerror = () => reject(new Error(`Could not decode video: ${file.name}`));
    });
    const dur = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
    const count = dur > 0.5 ? MAX_VIDEO_FRAMES : 1;
    const stamps = count === 1 ? [0] : Array.from({ length: count }, (_, i) => (dur * i) / count);
    const { width, height } = fitDimensions(video.videoWidth || 640, video.videoHeight || 360);
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    const frames = [];
    for (const ts of stamps) {
      await seekVideo(video, ts);
      ctx.drawImage(video, 0, 0, width, height);
      const { dataUrl, mime } = encodeCanvas(canvas);
      frames.push({
        kind: "video_frame", name: file.name, mime, width, height,
        timestamp_s: Number(ts.toFixed(2)), data_url: dataUrl,
      });
    }
    return frames;
  } finally {
    URL.revokeObjectURL(url);
  }
}

function renderMediaBar() {
  let bar = document.getElementById("pending-media");
  const comp = document.querySelector(".composer");
  if (!comp) return;
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "pending-media";
    bar.className = "pending-media hidden";
    comp.prepend(bar);
  }
  bar.innerHTML = "";
  bar.classList.toggle("hidden", pendingMedia.length === 0);
  pendingMedia.forEach((item, idx) => {
    const chip = document.createElement("span");
    chip.className = "media-chip";
    chip.title = "Ephemeral media (sent on active turn only; click to remove)";
    const img = document.createElement("img");
    img.className = "media-thumb";
    img.src = item.data_url;
    img.alt = item.name;
    const lbl = document.createElement("span");
    const ts = item.timestamp_s !== undefined ? ` @${item.timestamp_s}s` : "";
    lbl.textContent = `${item.name}${ts} (${item.width}×${item.height}) ×`;
    chip.append(img, lbl);
    chip.onclick = () => {
      pendingMedia.splice(idx, 1);
      renderMediaBar();
    };
    bar.appendChild(chip);
  });
}

export function peekPendingMediaCount() {
  return pendingMedia.length;
}

export function consumePendingMedia() {
  if (!pendingMedia.length) return [];
  const items = pendingMedia.splice(0, pendingMedia.length);
  renderMediaBar();
  return items;
}

export function restorePendingMedia(items) {
  if (!Array.isArray(items) || !items.length) return;
  pendingMedia.unshift(...items.slice(0, MAX_MEDIA_ITEMS));
  renderMediaBar();
}

export function wireMediaControls() {
  const btn = document.getElementById("attach-media-btn");
  const inp = document.getElementById("local-media-input");
  if (!btn || !inp) return;
  btn.onclick = () => inp.click();
  inp.onchange = async (e) => {
    for (const file of Array.from(e.target.files || [])) {
      if (pendingMedia.length >= MAX_MEDIA_ITEMS) break;
      try {
        if (file.type.startsWith("video/")) {
          const frames = await extractVideoKeyframes(file);
          pendingMedia.push(...frames.slice(0, MAX_MEDIA_ITEMS - pendingMedia.length));
        } else if (file.type.startsWith("image/")) {
          pendingMedia.push(await downscaleImageFile(file));
        }
      } catch (err) {
        alert(err.message || `Could not process media file: ${file.name}`);
      }
    }
    renderMediaBar();
    e.target.value = "";
  };
}
