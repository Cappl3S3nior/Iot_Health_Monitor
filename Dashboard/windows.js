// The reviewed trace always comes from the prediction itself. Live packets are independent.
function ecgDisplayRange(values, full, minSpan) {
  const ordered = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!ordered.length) return { min: -minSpan / 2, max: minSpan / 2, clipped: false };
  const end = ordered.length - 1;
  const trim = full ? 0 : Math.floor(end * 0.01);
  const low = ordered[trim], high = ordered[end - trim];
  const center = (low + high) / 2;
  const half = Math.max(minSpan, (high - low) * 1.16) / 2;
  const min = center - half, max = center + half;
  return { min, max, clipped: ordered[0] < min || ordered[end] > max };
}

const windowReview = (() => {
  const byId = (id) => document.getElementById(id);
  const device = new URLSearchParams(location.search).get("device") || "esp32_01";
  const colors = { Normal: "#52dfb4", AFib: "#ff929c", Premature: "#ffc678" };
  const canvas = byId("windowTrace");
  const clock = (ms) => new Date(ms).toLocaleTimeString("en-GB", { hour12: false });
  const rows = new Map();
  let selected = null;
  let active = null;
  let samples = null;
  let request = 0;
  let lastLivePacket = 0;
  let latestLivePrediction = 0;
  let liveStartedAt = 0;
  let aiStatus = null;
  let aiStatusAt = 0;
  let aiChanges = [];
  byId("windowDevice").textContent = device;

  function draw() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
    const ctx = canvas.getContext("2d");
    ctx.scale(ratio, ratio);
    const x = (sec) => 12 + (w - 24) * sec / 10;
    ctx.font = "11px monospace";
    ctx.fillStyle = "#a8b7d0";
    ctx.textAlign = "center";
    ctx.beginPath();
    for (let i = 0; i <= 10; i++) {
      ctx.moveTo(x(i), 10);
      ctx.lineTo(x(i), h - 26);
      if (w > 450 || i % 2 === 0) ctx.fillText(i + "s", x(i), h - 9);
    }
    for (let i = 0; i <= 6; i++) {
      const y = 10 + (h - 36) * i / 6;
      ctx.moveTo(12, y);
      ctx.lineTo(w - 12, y);
    }
    ctx.strokeStyle = "#203148";
    ctx.stroke();
    if (!samples) return;
    // const lo = Math.min(...samples), hi = Math.max(...samples);
    const { min: lo, max: hi, clipped } =
      ecgDisplayRange(samples, byId("predictionScale").value === "full", 1);
    // const scaleNote = clipped ? "Auto zoom · peaks clipped in view" : "Amplitude in ADC counts";
    const scaleNote = clipped ? "Auto zoom · peaks outside view" : "Amplitude in ADC counts";
    byId("windowId").textContent = active.window_id + "  /  " + active.model + "  /  " + scaleNote;
    ctx.save();
    ctx.beginPath();
    ctx.rect(12, 10, w - 24, h - 36);
    ctx.clip();
    ctx.strokeStyle = colors[active.label];
    ctx.lineWidth = 1.45;
    ctx.lineJoin = "round";
    ctx.beginPath();
    samples.forEach((v, i) => {
      // const y = 16 + (h - 48) * (hi - v) / (hi - lo || 1);
      const y = 10 + (h - 36) * (hi - v) / (hi - lo);
      ctx.lineTo(x(i / active.sampling_rate), y);
    });
    ctx.stroke();
    ctx.restore();
  }

  function updateLiveStatus() {
    const status = byId("liveEcgStatus");
    const now = Date.now();
    if (now - lastLivePacket < 5000) {
      const reference = Math.max(liveStartedAt, latestLivePrediction);
      status.textContent = now - latestLivePrediction < 25000
        ? "Receiving AD8232 ECG · Live predictions available"
        : now - reference < 15000
          ? "Receiving AD8232 ECG · Waiting for a complete 10-second window"
          // : "Receiving AD8232 ECG · No recent Live prediction. Check [AI] on Serial.";
          : "Receiving AD8232 ECG · No recent Live prediction";
    } else {
      status.textContent = lastLivePacket ? "AD8232 stream paused or disconnected" : "";
    }
  }

  const aiReasons = {
    gaps: "sampling gaps",
    leads: "leads-off samples",
    adc_zero: "ADC0 samples",
    adc_max: "ADC4095 samples",
    flat: "flat samples",
    invalid: "invalid samples",
    busy: "AI buffer busy",
    stream_drop: "realtime samples dropped",
    rejected: "invalid windows",
    clip_rejected: "rejected for clipping",
    skipped: "predictions not queued",
  };

  function renderAiStatus() {
    const line = byId("liveAiStatus");
    line.hidden = aiStatus === null;
    if (!aiStatus) return;
    if (Date.now() - aiStatusAt > 12000) {
      line.textContent = "AI diagnostics out of date";
      return;
    }
    if (!aiStatus.acquiring || !aiStatus.inference_enabled) {
      line.textContent = aiStatus.acquiring ? "AI inference task unavailable" : "ECG acquisition unavailable";
      return;
    }
    const totals = "Buffer " + aiStatus.buffer_samples + " / " + aiStatus.window_samples +
      " · ADC0 " + aiStatus.adc_zero + " · ADC4095 " + aiStatus.adc_max +
      " · Leads-off " + aiStatus.leads + " · Gaps " + aiStatus.gaps +
      // " · Rejected " + aiStatus.rejected + " · Queued " + aiStatus.queued +
      " · Rejected " + aiStatus.rejected +
      (aiStatus.clip_rejected ? " (" + aiStatus.clip_rejected + " for clipping)" : "") +
      " · Queued " + aiStatus.queued +
      " · Skipped " + aiStatus.skipped;
    line.textContent = aiChanges.length ? totals + " · Since last update: " + aiChanges.join(", ") : totals;
  }

  function noteAiStatus(deviceCode, status) {
    if (deviceCode !== device) return;
    aiChanges = [];
    if (aiStatus && aiStatus.boot_id === status.boot_id) {
      for (const [key, label] of Object.entries(aiReasons)) {
        const added = status[key] - aiStatus[key];
        if (added > 0) aiChanges.push("+" + added + " " + label);
      }
    }
    aiStatus = status;
    aiStatusAt = Date.now();
    renderAiStatus();
  }

  function noteLivePacket(deviceCode) {
    if (deviceCode !== device) return;
    const now = Date.now();
    if (now - lastLivePacket >= 5000) liveStartedAt = now;
    lastLivePacket = now;
    updateLiveStatus();
  }

  function renderClipping(w) {
    const line = byId("windowClipping");
    const clip = w?.clipping;
    line.replaceChildren();
    line.hidden = w?.source !== "live";
    line.toggleAttribute("data-clipped", Boolean(clip?.adc_max));
    if (line.hidden) return;
    if (!clip || !clip.adc_max) {
      line.textContent = clip ? "No ADC clipping detected" : "ADC clipping data unavailable";
      return;
    }
    const badge = document.createElement("strong");
    badge.textContent = "CLIPPED";
    const outside = clip.adc_max - clip.clipped_near_r;
    const ms = 1000 / w.sampling_rate;
    line.append(badge, " · " + clip.adc_max + " / 2,500 samples (" +
      (clip.adc_max / 25).toFixed(2) + "%) · Longest run " + clip.longest_run +
      // " samples (" + clip.longest_run * ms + " ms) · Near " + clip.r_near_clip +
      (clip.longest_run === 1 ? " sample (" : " samples (") +
      clip.longest_run * ms + " ms) · Near " + clip.r_near_clip +
      " / " + w.peaks + " detected R peaks (±" + clip.radius_samples * ms + " ms)");
    if (outside) {
      const review = document.createElement("strong");
      review.textContent = "Review · " + outside + (outside === 1 ? " sample" : " samples") +
        " outside R-peak intervals";
      line.append(document.createElement("br"), review);
    }
  }

  function render() {
    const source = byId("windowSource").value;
    const label = byId("windowClass").value;
    const filtered = [...rows.values()].sort((a, b) => b.end_ms - a.end_ms)
      .filter(w => (!source || source === w.source) && (!label || label === w.label));
    active = filtered.find(w => w.window_id === selected) || filtered[0];
    renderClipping(active);
    const list = byId("windowList");
    const offset = list.scrollTop;
    list.replaceChildren();
    byId("windowCount").textContent = filtered.length + " windows · newest first";
    byId("followLatest").textContent = selected ? "Follow latest" : "Following latest";
    for (const w of filtered) {
      const item = document.createElement("button");
      item.type = "button";
      item.setAttribute("aria-pressed", String(w === active));
      item.style.setProperty("--signal", colors[w.label]);
      for (const value of [clock(w.start_ms), w.label, w.source.toUpperCase()]) {
        const part = document.createElement("span");
        part.textContent = value;
        item.append(part);
      }
      if (w.source === "live" && w.clipping?.adc_max) {
        const flag = document.createElement("strong");
        flag.className = "clip-flag";
        flag.textContent = "CLIPPED";
        item.lastElementChild.append(flag);
      }
      item.onclick = () => { selected = w.window_id; render(); };
      list.append(item);
    }
    list.scrollTop = selected ? offset : 0;
    const title = byId("windowLabel");
    const stats = byId("windowStats");
    stats.replaceChildren();
    if (!active) {
      // title.textContent = rows.size ? "No matching windows" : "Waiting for a complete window";
      title.textContent = source === "live" && !label
        ? "No live predictions received"
        : rows.size ? "No matching windows" : "Waiting for a complete window";
      title.style.color = "";
      for (const id of ["windowTime", "windowId", "windowSourceNote"]) byId(id).textContent = "";
      samples = null;
      draw();
      return;
    }
    const w = active;
    const bytes = Uint8Array.from(atob(w.samples_f32), c => c.charCodeAt(0));
    const view = new DataView(bytes.buffer);
    samples = Array.from({ length: 2500 }, (_, i) => view.getFloat32(i * 4, true));
    title.textContent = w.label;
    title.style.color = colors[w.label];
    byId("windowTime").textContent = new Date(w.start_ms).toLocaleDateString() + " · " +
      clock(w.start_ms) + " – " + clock(w.end_ms);
    const replay = w.source === "replay";
    byId("windowSourceNote").textContent = replay
      ? "REPLAY · Reference " + w.reference + " · Python vs C " + (w.verified ? "PASS" : "FAIL")
      : "LIVE · AD8232 · Filtered ADC counts";
    byId("windowSourceNote").style.color = replay ? (w.verified ? "#ffc678" : "#ff929c") : "#65c8fa";
    // byId("windowId").textContent = w.window_id + "  /  " + w.model + "  /  Auto-scaled trace";
    for (const [k,v] of [["AFib", (w.af * 100).toFixed(2) + "%"],
        ["Ectopic", (w.ect * 100).toFixed(2) + "%"], ["R peaks", w.peaks],
        ["Inference", (w.duration_us / 1000).toFixed(1) + " ms"]]) {
      const field = document.createElement("div");
      field.textContent = k;
      const value = document.createElement("strong");
      value.textContent = v;
      field.append(value);
      stats.append(field);
    }
    draw();
  }

  function ingest(w, refresh = true) {
    if (w.device_code !== device || !Object.hasOwn(colors, w.label) ||
        w.samples_f32?.length !== 13336 || w.sampling_rate !== 250) return;
    rows.set(w.window_id, w);
    if (w.source === "live") {
      latestLivePrediction = Math.max(latestLivePrediction, w.end_ms);
      updateLiveStatus();
    }
    if (rows.size > 60) {
      const oldest = [...rows.values()].filter(r => r.window_id !== selected)
        .sort((a,b) => a.end_ms - b.end_ms)[0];
      rows.delete(oldest.window_id);
    }
    if (refresh) render();
  }

  async function reload(base) {
    const id = ++request;
    try {
      const r = await fetch(base + "/predictions/" + encodeURIComponent(device) + "/windows");
      if (!r.ok) throw Error(r.statusText);
      const history = await r.json();
      if (id !== request || streamPaused) return;
      history.forEach(w => ingest(w, false));
      render();
    } catch {
      if (!rows.size) byId("windowLabel").textContent = "Waiting for backend";
    }
  }
  function latest() { selected = null; render(); }
  byId("followLatest").onclick = latest;
  byId("windowClass").onchange = latest;
  byId("windowSource").onchange = latest;
  byId("predictionScale").onchange = draw;
  setInterval(updateLiveStatus, 1000);
  setInterval(renderAiStatus, 1000);
  new ResizeObserver(draw).observe(canvas);
  render();
  // return { ingest, reload };
  // return { ingest, reload, noteLivePacket };
  return { ingest, reload, noteLivePacket, noteAiStatus };
})();
