/**
 * Kural AI — Frontend Controller
 * - Native Web Audio API VAD with 1.5s ambient street-noise floor calibration
 * - Pure-JS 16kHz Mono 16-bit WAV encoder (zero external CDN or codec failures)
 * - Screen Wake Lock API for 30–60 minute real-shop counter testing
 * - Offline retry queue + Two-Way WhatsApp voice correction + Live WebSocket sync
 */

let ws = null;
let activeWaTab = "owner";
let allWaMessages = [];
let soundboxOn = false;
let wakeLock = null;

// Web Audio VAD state
let mediaStream = null;
let audioCtx = null;
let processorNode = null;
let noiseFloor = 0.015;
let isCalibrating = false;
let isCapturingSpeech = false;
let speechBuffers = [];
let speechStartMs = 0;
let lastVoiceMs = 0;
let offlineAudioQueue = [];

// Two-way WhatsApp voice fix state
let waFixActive = false;
let waFixBuffers = [];

// ---- Boot & WebSocket ----
window.addEventListener("DOMContentLoaded", () => {
  connectWebSocket();
  fetchInitialState();

  document.getElementById("wisprInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") submitWisprInput();
  });
  document.getElementById("waReplyInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") sendWaTextCorrection();
  });
});

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/live`);

  ws.onmessage = (event) => {
    const data = JSON.parse(event.data);
    if (data.type === "init") {
      updateProviderBadge(data.provider_status);
      allWaMessages = data.whatsapp_messages || [];
      renderWaMessages();
      updateKpis(data.summary);
      renderLogs(data.session_logs || []);
    } else if (data.type === "voice_update") {
      if (data.new_whatsapp_messages && data.new_whatsapp_messages.length) {
        data.new_whatsapp_messages.forEach((m) => pushUniqueWa(m));
        renderWaMessages();
      }
      if (data.state) {
        updateKpis(data.state.summary);
        renderLogs(data.state.session_logs || []);
      }
    } else if (data.type === "whatsapp_push") {
      if (data.message) {
        pushUniqueWa(data.message);
        activeWaTab = data.message.thread || activeWaTab;
        highlightWaTab();
        renderWaMessages();
      }
      if (data.state) updateKpis(data.state.summary);
    } else if (data.type === "reset") {
      allWaMessages = [];
      renderWaMessages();
      if (data.state) {
        updateKpis(data.state.summary);
        renderLogs([]);
      }
    }
  };

  ws.onclose = () => setTimeout(connectWebSocket, 2500);
}

async function fetchInitialState() {
  try {
    const res = await fetch("/api/state");
    const data = await res.json();
    updateProviderBadge(data.provider_status);
    allWaMessages = data.whatsapp_messages || [];
    renderWaMessages();
    updateKpis(data.summary);
    renderLogs(data.session_logs || []);
  } catch (err) {
    console.warn("Initial state fetch failed:", err);
  }
}

function updateProviderBadge(status) {
  const el = document.getElementById("providerBadge");
  if (!status) return;
  if (status.mode === "live") {
    el.className = "badge live";
    el.textContent = `● Live: Sarvam + ${status.gemini_model}`;
  } else {
    el.className = "badge offline";
    el.textContent = "● Offline Demo Mode (Zero API Keys)";
  }
}

function pushUniqueWa(msg) {
  if (!allWaMessages.some((m) => m.id === msg.id)) {
    allWaMessages.push(msg);
  }
}

// ---- Screen Wake Lock (keeps phone awake during 1-hour shop counter test) ----
async function acquireWakeLock() {
  const badge = document.getElementById("wakeLockStatus");
  if (!("wakeLock" in navigator)) {
    badge.textContent = "Screen Wake: N/A";
    return;
  }
  try {
    wakeLock = await navigator.wakeLock.request("screen");
    badge.textContent = "Screen Wake: ON";
    badge.className = "badge live";
    wakeLock.addEventListener("release", () => {
      badge.textContent = "Screen Wake: Off";
      badge.className = "badge";
    });
  } catch (e) {
    badge.textContent = "Screen Wake: Blocked";
  }
}

function releaseWakeLock() {
  if (wakeLock) {
    wakeLock.release().catch(() => {});
    wakeLock = null;
  }
}

// ---- Soundbox Always-On Adaptive VAD ----
async function toggleSoundboxPower() {
  if (soundboxOn) {
    stopSoundbox();
  } else {
    await startSoundbox();
  }
}

async function startSoundbox() {
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === "suspended") await audioCtx.resume();

    const source = audioCtx.createMediaStreamSource(mediaStream);
    processorNode = audioCtx.createScriptProcessor(4096, 1, 1);

    soundboxOn = true;
    isCalibrating = true;
    const calibSamples = [];
    const calibStart = Date.now();

    setLedState("calibrating", "Calibrating Street & Counter Noise (1.5s)...", "Stay quiet briefly so Kural adapts to fans & traffic.");
    document.getElementById("powerBtn").textContent = "⏹ Power Off Kural Box";
    acquireWakeLock();

    processorNode.onaudioprocess = (e) => {
      if (!soundboxOn) return;
      const input = e.inputBuffer.getChannelData(0);
      const copy = new Float32Array(input.length);
      copy.set(input);

      // Two-way WhatsApp Voice Fix capture takes priority when active
      if (waFixActive) {
        waFixBuffers.push(copy);
        return;
      }

      // Compute RMS volume
      let sum = 0;
      for (let i = 0; i < copy.length; i++) sum += copy[i] * copy[i];
      const rms = Math.sqrt(sum / copy.length);

      // Update live mic meter
      const pct = Math.min(100, Math.round(rms * 650));
      document.getElementById("micMeter").style.width = `${pct}%`;

      // 1.5s ambient noise-floor calibration
      if (isCalibrating) {
        calibSamples.push(rms);
        if (Date.now() - calibStart >= 1500) {
          const avg = calibSamples.reduce((a, b) => a + b, 0) / Math.max(1, calibSamples.length);
          noiseFloor = Math.max(0.012, Math.min(0.08, avg * 2.4 + 0.008));
          isCalibrating = false;
          setLedState("listening", "Listening Hands-Free (Always-On)", `Noise floor locked (${(noiseFloor * 100).toFixed(1)}%). Speak naturally.`);
        }
        return;
      }

      const now = Date.now();
      const threshold = noiseFloor;

      if (rms > threshold) {
        if (!isCapturingSpeech) {
          isCapturingSpeech = true;
          speechBuffers = [];
          speechStartMs = now;
          setLedState("recording", "Capturing Counter Speech...", "Auto-stops after 1.5s pause (max 15s).");
        }
        lastVoiceMs = now;
        speechBuffers.push(copy);
      } else if (isCapturingSpeech) {
        speechBuffers.push(copy);
        const silenceDur = now - lastVoiceMs;
        const totalDur = now - speechStartMs;
        if (silenceDur >= 2000 || totalDur >= 15000) {
          isCapturingSpeech = false;
          const captured = speechBuffers;
          speechBuffers = [];
          setLedState("listening", "Listening Hands-Free (Always-On)", "Processing clip...");
          if (totalDur >= 1100) {
            const wavBlob = encodeWav16k(captured, audioCtx.sampleRate);
            sendAudioClip(wavBlob, "soundbox");
          } else {
            setLedState("listening", "Listening Hands-Free (Always-On)", "Ignored brief horn/noise (<1.1s).");
          }
        }
      }
    };

    source.connect(processorNode);
    processorNode.connect(audioCtx.destination);
  } catch (err) {
    alert("Microphone access denied or unavailable. You can still use Quick Dictate or 1-Click Scenarios.");
    stopSoundbox();
  }
}

function stopSoundbox() {
  soundboxOn = false;
  isCapturingSpeech = false;
  if (processorNode) { processorNode.disconnect(); processorNode = null; }
  if (audioCtx) { audioCtx.close().catch(() => {}); audioCtx = null; }
  if (mediaStream) { mediaStream.getTracks().forEach((t) => t.stop()); mediaStream = null; }
  releaseWakeLock();
  document.getElementById("micMeter").style.width = "0%";
  document.getElementById("powerBtn").textContent = "⚡ Power On Kural Box";
  setLedState("", "Soundbox Standby — Tap to Power On", "Microphone off.");
}

function setLedState(cls, title, sub) {
  const ring = document.getElementById("ledRing");
  ring.className = "led-ring " + cls;
  document.getElementById("boxStatus").textContent = title;
  if (sub !== undefined) document.getElementById("boxSubStatus").textContent = sub;
}

// ---- Pure-JS 16kHz Mono WAV Encoder ----
function encodeWav16k(chunks, inputSampleRate) {
  let totalLen = 0;
  chunks.forEach((c) => (totalLen += c.length));
  const merged = new Float32Array(totalLen);
  let offset = 0;
  chunks.forEach((c) => { merged.set(c, offset); offset += c.length; });

  // Downsample to 16000 Hz
  const targetRate = 16000;
  const ratio = inputSampleRate / targetRate;
  const newLen = Math.round(merged.length / ratio);
  const downsampled = new Float32Array(newLen);
  for (let i = 0; i < newLen; i++) {
    downsampled[i] = merged[Math.min(merged.length - 1, Math.floor(i * ratio))];
  }

  const buffer = new ArrayBuffer(44 + downsampled.length * 2);
  const view = new DataView(buffer);
  const writeStr = (off, s) => { for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i)); };

  writeStr(0, "RIFF");
  view.setUint32(4, 36 + downsampled.length * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, targetRate, true);
  view.setUint32(28, targetRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, downsampled.length * 2, true);

  let idx = 44;
  for (let i = 0; i < downsampled.length; i++) {
    const s = Math.max(-1, Math.min(1, downsampled[i]));
    view.setInt16(idx, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    idx += 2;
  }
  return new Blob([view], { type: "audio/wav" });
}

// ---- Network & Audio Submission (with offline retry queue) ----
async function sendAudioClip(blob, source) {
  const fd = new FormData();
  fd.append("audio", blob, "clip.wav");
  fd.append("lang", document.getElementById("langSelect").value);
  fd.append("wake_word_only", document.getElementById("wakeWordToggle").checked);
  fd.append("quiet_mode", document.getElementById("quietModeToggle").checked);
  fd.append("source", source);
  fd.append("weather", document.getElementById("weatherSelect").value);

  try {
    const res = await fetch("/api/voice-audio", { method: "POST", body: fd });
    const data = await res.json();
    handleVoiceResponse(data);
    flushOfflineQueue();
  } catch (err) {
    offlineAudioQueue.push({ blob, source });
    setLedState("listening", "Network drop — Clip Queued Locally", `${offlineAudioQueue.length} clip(s) will retry automatically.`);
  }
}

async function flushOfflineQueue() {
  while (offlineAudioQueue.length > 0) {
    const item = offlineAudioQueue.shift();
    await sendAudioClip(item.blob, item.source);
  }
}

async function sendTextUtterance(transcript, langOverride = null, source = "wispr_dictate") {
  if (!transcript || !transcript.trim()) return;
  const body = {
    transcript: transcript.trim(),
    lang: langOverride || document.getElementById("langSelect").value,
    wake_word_only: document.getElementById("wakeWordToggle").checked,
    quiet_mode: document.getElementById("quietModeToggle").checked,
    source: source,
    weather: document.getElementById("weatherSelect").value,
    bypass_wake_word: source !== "soundbox",
    tts_enabled: true,
  };
  const res = await fetch("/api/voice-text", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  handleVoiceResponse(data);
}

function handleVoiceResponse(data) {
  if (!data) return;
  if (data.note) {
    document.getElementById("boxSubStatus").textContent = data.note;
  } else if (data.transcript) {
    const intent = data.results && data.results[0] ? data.results[0].intent : "CHATTER";
    document.getElementById("boxSubStatus").textContent = `Heard: "${data.transcript}" → ${intent}`;
  }

  // Play Soundbox spoken confirmation ONLY if non-empty (Silent-by-Default policy)
  if (data.soundbox_audio_b64) {
    playSoundboxAudio(data.soundbox_audio_b64, data.soundbox_text);
  } else if (data.soundbox_text) {
    speakBrowserFallback(data.soundbox_text, data.language || "ta-IN");
  }
}

function playSoundboxAudio(b64, caption) {
  const audio = new Audio(`data:audio/wav;base64,${b64}`);
  if (soundboxOn) setLedState("speaking", `🔊 "${caption}"`, "Soundbox confirmation");
  audio.onended = () => {
    if (soundboxOn) setLedState("listening", "Listening Hands-Free (Always-On)", "Ready for next customer.");
  };
  audio.play().catch(() => speakBrowserFallback(caption, "ta-IN"));
}

function speakBrowserFallback(text, lang) {
  if (!("speechSynthesis" in window) || !text) return;
  const u = new SpeechSynthesisUtterance(text);
  u.lang = lang;
  window.speechSynthesis.speak(u);
}

// ---- UI Triggers ----
function submitWisprInput() {
  const input = document.getElementById("wisprInput");
  const val = input.value.trim();
  if (!val) return;
  input.value = "";
  sendTextUtterance(val, null, "wispr_dictate");
}

function runDemo(text, lang) {
  document.getElementById("langSelect").value = lang;
  sendTextUtterance(text, lang, "wispr_dictate");
}

async function triggerClosingDigest() {
  const lang = document.getElementById("langSelect").value;
  const weather = document.getElementById("weatherSelect").value;
  await fetch(`/api/closing-digest?lang=${encodeURIComponent(lang)}&weather=${encodeURIComponent(weather)}`, { method: "POST" });
}

async function sendPoliteReminder(name) {
  const lang = name === "Anamika" ? "hi-IN" : document.getElementById("langSelect").value;
  const res = await fetch(`/api/send-reminder/${encodeURIComponent(name)}?lang=${encodeURIComponent(lang)}`, { method: "POST" });
  if (!res.ok) {
    const err = await res.json();
    alert(err.detail || "Could not send reminder.");
  }
}

async function triggerGstWhatsApp() {
  const lang = document.getElementById("langSelect").value;
  await fetch(`/api/trigger-gst-whatsapp?lang=${encodeURIComponent(lang)}`, { method: "POST" });
}

// ---- Two-Way WhatsApp Corrections ----
function sendWaTextCorrection() {
  const input = document.getElementById("waReplyInput");
  const val = input.value.trim();
  if (!val) return;
  input.value = "";

  pushUniqueWa({
    id: `owner_txt_${Date.now()}`,
    thread: "owner",
    sender: "Owner (You)",
    time: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    text: val,
    is_user_reply: true,
  });
  activeWaTab = "owner";
  highlightWaTab();
  renderWaMessages();
  sendTextUtterance(val, null, "whatsapp_reply");
}

async function toggleWaVoiceReply() {
  const btn = document.getElementById("waMicBtn");
  if (!soundboxOn) {
    await startSoundbox();
  }
  if (!waFixActive) {
    waFixBuffers = [];
    waFixActive = true;
    btn.classList.add("recording");
    btn.textContent = "⏹ Stop & Send";
  } else {
    waFixActive = false;
    btn.classList.remove("recording");
    btn.textContent = "🎤 Voice Fix";
    if (waFixBuffers.length > 0 && audioCtx) {
      const wavBlob = encodeWav16k(waFixBuffers, audioCtx.sampleRate);
      waFixBuffers = [];
      pushUniqueWa({
        id: `owner_v_${Date.now()}`,
        thread: "owner",
        sender: "Owner Voice Note",
        time: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
        text: "🎤 [Voice Correction Sent to Kural AI]",
        is_user_reply: true,
      });
      activeWaTab = "owner";
      highlightWaTab();
      renderWaMessages();
      sendAudioClip(wavBlob, "whatsapp_reply");
    }
  }
}

// ---- Rendering Helpers ----
function switchWaTab(tab) {
  activeWaTab = tab;
  highlightWaTab();
  renderWaMessages();
}

function highlightWaTab() {
  ["owner", "customer", "auditor"].forEach((t) => {
    document.getElementById(`tab-${t}`).classList.toggle("active", t === activeWaTab);
  });
}

function renderWaMessages() {
  const container = document.getElementById("waMessages");
  const filtered = allWaMessages.filter((m) => m.thread === activeWaTab);
  if (!filtered.length) {
    container.innerHTML = `<div class="wa-empty">No messages in the <strong>${activeWaTab}</strong> thread yet.</div>`;
    return;
  }

  container.innerHTML = filtered
    .map((m) => {
      const audioHtml = m.audio_b64
        ? `<audio class="wa-audio" controls src="data:audio/wav;base64,${m.audio_b64}"></audio>`
        : m.generate_voice_note && m.voice_note_script
        ? `<button style="margin-top:7px; font-size:0.74rem;" onclick="speakBrowserFallback(${JSON.stringify(m.voice_note_script)}, '${m.language || "ta-IN"}')">▶️ Play Voice Note (Offline TTS)</button>`
        : "";

      const attachHtml = m.attachment
        ? `<br><a class="wa-attach" href="${m.attachment.download_url}" download>📎 Download ${m.attachment.filename}</a>`
        : "";

      return `
        <div class="wa-bubble ${m.is_user_reply ? "user-reply" : ""}">
          <div class="wa-sender">${escapeHtml(m.sender || "Kural AI")}</div>
          <div>${escapeHtml(m.text || "")}</div>
          ${audioHtml}
          ${attachHtml}
          <div class="wa-time">${escapeHtml(m.time || "")}</div>
        </div>`;
    })
    .join("");
  container.scrollTop = container.scrollHeight;
}

function updateKpis(summary) {
  if (!summary) return;
  document.getElementById("kpiSales").textContent = `₹${Math.round(summary.total_sales || 0)}`;
  document.getElementById("kpiUdhaar").textContent = `₹${Math.round(summary.new_udhaar || 0)}`;
  document.getElementById("kpiLost").textContent = `${summary.lost_sales_count || 0} (₹${Math.round(summary.lost_sales_value || 0)})`;
  document.getElementById("kpiTrapped").textContent = `₹${Math.round(summary.total_trapped_udhaar || 0)}`;
}

function renderLogs(logs) {
  const box = document.getElementById("counterLog");
  if (!logs || !logs.length) {
    box.innerHTML = `<div style="color:#64748b;">Waiting for counter audio or demo trigger...</div>`;
    return;
  }
  box.innerHTML = logs
    .slice(0, 20)
    .map((l) => {
      let cls = "";
      if (["CHATTER", "PRICE_INQUIRY", "UPI_CONFIRMATION_ECHO", "SUPPLIER_PHONE_CALL"].includes(l.intent)) cls = "silent";
      else if (l.intent === "LOST_SALE" || l.intent === "BRAND_SUBSTITUTION") cls = "lost";
      else if (l.intent === "AMBIGUOUS_CUSTOMER" || l.intent === "HIGH_VALUE_CONFIRM") cls = "guard";
      const timeStr = (l.ts || "").split("T")[1] || "";
      return `
        <div class="log-item ${cls}">
          <div class="log-meta">${timeStr} · <strong>${escapeHtml(l.intent)}</strong> · ${escapeHtml(l.provider || "")}</div>
          <div>"${escapeHtml(l.transcript || "")}" → ${escapeHtml(l.action_taken || "")}</div>
        </div>`;
    })
    .join("");
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&")
    .replace(/</g, "<")
    .replace(/>/g, ">")
    .replace(/"/g, """);
}

function downloadSessionLog() {
  window.location.href = "/api/export-session-log";
}

async function resetDemo() {
  if (!confirm("Reset demo transactions & restore seed customers?")) return;
  await fetch("/api/reset-demo", { method: "POST" });
}