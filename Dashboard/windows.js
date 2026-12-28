// The reviewed trace always comes from the prediction itself. Live packets are independent.
function ecgDisplayRange(values, full, minSpan) {
  const ordered = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!ordered.length) return { min: -minSpan / 2, max: minSpan / 2, clipped: false };
  const end = ordered.length - 1;
  const trim = full ? 0 : Math.floor(end * 0.01);
  // const low = ordered[trim], high = ordered[end - trim];
  // Keep narrow R peaks in view. Limit only extreme isolated excursions in Auto.
  const margin = Math.max(minSpan, ordered[end-trim]-ordered[trim]) * .65;
  const low = Math.max(ordered[0], ordered[trim]-margin);
  const high = Math.min(ordered[end], ordered[end-trim]+margin);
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
  // Keep the device clock for the realtime overlay, identity and manual reviews.
  const startTime = w => w.aligned_start_ms ?? w.start_ms;
  const endTime = w => w.aligned_end_ms ?? w.end_ms;
  const intervals = new Map();
  let detected = [];
  let notes = {};
  let before = null;
  const older = byId("olderWindows");
  const scope = () => examPanel.filter.value;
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
      // ctx.moveTo(x(i), 10);
      ctx.moveTo(x(i), 65);
      ctx.lineTo(x(i), h - 26);
      if (w > 450 || i % 2 === 0) ctx.fillText(i + "s", x(i), h - 9);
    }
    for (let i = 0; i <= 6; i++) {
      // const y = 10 + (h - 36) * i / 6;
      const y = 65 + (h - 91) * i / 6;
      ctx.moveTo(12, y);
      ctx.lineTo(w - 12, y);
    }
    ctx.strokeStyle = "#203148";
    ctx.stroke();
    // if (!samples) return;
    const notch=byId("windowNotch");
    notch.disabled=active?.source!=="live";
    if (!samples) return;
    const display=ecgView(samples,notch.checked && !notch.disabled);
    // const lo = Math.min(...samples), hi = Math.max(...samples);
    const { min: lo, max: hi, clipped } =
      // ecgDisplayRange(samples, byId("predictionScale").value === "full", 1);
      ecgDisplayRange(display, byId("predictionScale").value === "full", 1);
    // const scaleNote = clipped ? "Auto zoom · peaks clipped in view" : "Amplitude in ADC counts";
    const scaleNote = clipped ? "Auto zoom · peaks outside view" : "Amplitude in ADC counts";
    byId("windowId").textContent = active.window_id + "  /  " + active.model + "  /  " + scaleNote;
    ctx.save();
    ctx.beginPath();
    // ctx.rect(12, 10, w - 24, h - 36);
    ctx.rect(12, 65, w - 24, h - 91);
    ctx.clip();
    ctx.strokeStyle = colors[active.label];
    ctx.lineWidth = 1.45;
    ctx.lineJoin = "round";
    ctx.beginPath();
    // samples.forEach((v, i) => {
    display.forEach((v, i) => {
      // const y = 16 + (h - 48) * (hi - v) / (hi - lo || 1);
      // const y = 10 + (h - 36) * (hi - v) / (hi - lo);
      const y = 65 + (h - 91) * (hi - v) / (hi - lo);
      ctx.lineTo(x(i / active.sampling_rate), y);
    });
    ctx.stroke();
    ctx.restore();
    // ecgMarks.band(ctx,12,w-12,5,active.label);
    // ecgMarks.band(ctx,12,w-12,5,active.label,notes.rhythm);
    ecgMarks.band(ctx,12,w-12,5,active.label);
    // ecgMarks.draw(ctx,detected,i=>x(i/250),i=>65+(h-91)*(hi-samples[i])/(hi-lo),
    ecgMarks.draw(ctx,detected,i=>x(i/250),i=>65+(h-91)*(hi-display[i])/(hi-lo),
                  // 65,h-26,examPanel.marks,examPanel.picked);
                  65,h-26,examPanel.marks,examPanel.picked,notes);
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
    // const totals = "Buffer " + aiStatus.buffer_samples + " / " + aiStatus.window_samples +
    const totals = "AI · Đang thu " + aiStatus.buffer_samples + " / " + aiStatus.window_samples +
      (aiStatus.completed==null ? "" : " · Đã đủ mẫu " + aiStatus.completed + " cửa sổ · Bị ngắt " + aiStatus.interrupted) +
      " · ADC0 " + aiStatus.adc_zero + " · ADC4095 " + aiStatus.adc_max +
      " · Leads-off " + aiStatus.leads + " · Gaps " + aiStatus.gaps +
      // " · Rejected " + aiStatus.rejected + " · Queued " + aiStatus.queued +
      " · Rejected " + aiStatus.rejected +
      (aiStatus.clip_rejected ? " (" + aiStatus.clip_rejected + " for clipping)" : "") +
      " · Queued " + aiStatus.queued +
      " · Skipped " + aiStatus.skipped;
    // line.textContent = aiChanges.length ? totals + " · Since last update: " + aiChanges.join(", ") : totals;
    const stream="Realtime · Số mẫu rơi ở hàng đợi từ lúc bật bo "+aiStatus.stream_drop;
    line.textContent=totals+"\n"+stream+(aiChanges.length?"\nCập nhật · "+aiChanges.join(" · "):"");
  }

  function noteAiStatus(deviceCode, status) {
    if (deviceCode !== device) return;
    aiChanges = [];
    if (aiStatus && aiStatus.boot_id === status.boot_id) {
      if(status.completed>aiStatus.completed) aiChanges.push("Đủ "+status.window_samples+" mẫu, sang cửa sổ mới");
      if(status.interrupted>aiStatus.interrupted) aiChanges.push("Ngắt cửa sổ đang thu");
      if(status.queued>aiStatus.queued) aiChanges.push("Đã xếp gửi dự đoán");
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
    // const filtered = [...rows.values()].sort((a, b) => b.end_ms - a.end_ms)
    const filtered = [...rows.values()].sort((a, b) => endTime(b) - endTime(a))
      .filter(w => (!source || source === w.source) && (!label || label === w.label));
    active = filtered.find(w => w.window_id === selected) || filtered[0];
    examPanel.progress([...rows.values()]);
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
      // for (const value of [clock(w.start_ms), w.label, w.source.toUpperCase()]) {
      for (const value of [clock(startTime(w)), w.label, w.source.toUpperCase()]) {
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
      if(w.exam_id || w.review?.label) {
        const note = document.createElement("small");
        note.className = "review-note";
        note.textContent = [w.exam_id ? examPanel.describe(w) : "", w.review?.label ? "Bạn · "+w.review.label : ""].filter(Boolean).join(" · ");
        item.children[1].append(note);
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
        // ? "No live predictions received"
        ? (scope() ? "Chưa có cửa sổ Live trong phiên này" : "No live predictions received")
        : rows.size ? "No matching windows" : "Waiting for a complete window";
      title.style.color = "";
      for (const id of ["windowTime", "windowId", "windowSourceNote"]) byId(id).textContent = "";
      samples = null;
      byId("markCount").textContent = "";
      byId("beatSource").textContent = "";
      ecgMarks.showRhythm("windowRhythm",null);
      examPanel.bind(null);
      draw();
      return;
    }
    const w = active;
    const bytes = Uint8Array.from(atob(w.samples_f32), c => c.charCodeAt(0));
    const view = new DataView(bytes.buffer);
    samples = Array.from({ length: 2500 }, (_, i) => view.getFloat32(i * 4, true));
    detected = ecgMarks.detect(samples);
    notes = ecgMarks.annotate(w,bytes,samples,detected);
    if(notes.record) {
      ecgMarks.showRhythm("windowRhythm",{code:notes.rhythm,reason:notes.record},"MITDB · Nhịp nền gốc");
    } else {
      const result=w.clipping?.adc_max ? {reason:"Có mẫu bị clipping"} : notes.estimate;
      ecgMarks.showRhythm("windowRhythm",result);
    }
    byId("beatSource").textContent=notes.record ? "Nhãn nhịp gốc từ MITDB" :
      // "Nhãn nhịp ước tính từ RR và dạng sóng";
      "Nhãn nhịp ước tính từ RR và dạng sóng · N là dạng nhịp gần mẫu chủ đạo";
    const line = byId("markCount");
    line.dataset.mismatch = String(detected.length !== w.peaks);
    line.textContent = "R trên đồ thị "+detected.length+" · ESP32 "+w.peaks+
      (detected.length !== w.peaks ? " · Lệch số đỉnh, kiểm tra biên cửa sổ và nhiễu" : "")+
      " · Nhãn AI áp dụng cho 10 giây";
    // examPanel.bind(w,detected,draw);
    if(notes.record) line.textContent+=" · MITDB "+notes.record+" · "+notes.labels.size+" nhịp gốc";
    examPanel.bind(w,detected,draw,false,notes);
    title.textContent = w.label;
    title.style.color = colors[w.label];
    // byId("windowTime").textContent = new Date(w.start_ms).toLocaleDateString() + " · " +
      // clock(w.start_ms) + " – " + clock(w.end_ms);
    byId("windowTime").textContent = new Date(startTime(w)).toLocaleDateString("vi-VN")+" · "+
      clock(startTime(w))+" – "+clock(endTime(w))+
      (w.clock_state==="aligned" ? " · Giờ máy đã đối chiếu" : w.source==="live" ? " · Giờ gốc ESP32" : "");
    byId("windowTime").title="ESP32 · "+clock(w.start_ms)+" – "+clock(w.end_ms);
    const replay = w.source === "replay";
    byId("windowSourceNote").textContent = replay
      ? "REPLAY · Reference " + w.reference + " · Python vs C " + (w.verified ? "PASS" : "FAIL")
      // : "LIVE · AD8232 · Filtered ADC counts";
      : "LIVE · AD8232"+(w.clock_state==="unverified" ? " · Thiếu mốc giờ tin cậy, đã lưu ngoài phiên" :
          w.clock_state==="aligned" ? (w.exam_id ? " · Đã lưu vào phiên #"+w.exam_id : " · Ngoài phiên hoặc sát ranh giới phiên") :
          " · Dữ liệu chưa đối chiếu giờ, cần kiểm tra trước khi dùng");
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
    if (w.source==="live") {
      // latestLivePrediction = Math.max(latestLivePrediction, w.end_ms);
      if(refresh) latestLivePrediction = Date.now();
      // else if(Math.abs(Date.now()-w.end_ms)<25000)
        // latestLivePrediction=Math.max(latestLivePrediction,Math.min(Date.now(),w.end_ms));
      else if(Math.abs(Date.now()-endTime(w))<25000)
        latestLivePrediction=Math.max(latestLivePrediction,Math.min(Date.now(),endTime(w)));
      if(refresh) examPanel.noteSaved(w);
      updateLiveStatus();
      intervals.set(w.window_id,w);
      if(intervals.size>120) intervals.delete(intervals.keys().next().value);
    }
    if(scope() && String(w.exam_id)!==scope()) return;
    const existing=rows.get(w.window_id);
    if(existing && (examPanel.editing && existing===active ||
        (existing.review?.revision||0) > (w.review?.revision||0))) return;
    rows.set(w.window_id, w);
    // if (w.source === "live") {
      // latestLivePrediction = Math.max(latestLivePrediction, w.end_ms);
      // updateLiveStatus();
    // }
    // if (rows.size > 60) {
    if (!scope() && rows.size > 60) {
      const oldest = [...rows.values()].filter(r => r.window_id !== selected)
        // .sort((a,b) => a.end_ms - b.end_ms)[0];
        .sort((a,b) => endTime(a) - endTime(b))[0];
      rows.delete(oldest.window_id);
    }
    if (refresh) render();
  }

  // async function reload(base) {
  async function reload(base, more=false) {
    const id = ++request;
    try {
      // const r = await fetch(base + "/predictions/" + encodeURIComponent(device) + "/windows");
      const params = new URLSearchParams();
      if(scope()) params.set("exam_id",scope());
      if(more && before) params.set("before_id",before);
      const r = await fetch(base + "/predictions/" + encodeURIComponent(device) + "/windows?"+params,{cache:"no-store"});
      if (!r.ok) throw Error(r.statusText);
      const history = await r.json();
      // if (id !== request || streamPaused) return;
      if (id !== request) return;
      if(!more && scope() && !examPanel.editing && !selected) {
        for(const [key,w] of rows) if(w.cursor) rows.delete(key);
      }
      before=history.at(-1)?.cursor;
      older.hidden=!(scope() && history.length===60 && before);
      history.forEach(w => ingest(w, false));
      render();
    } catch {
      if (!rows.size) byId("windowLabel").textContent = "Waiting for backend";
      if(scope()) byId("windowCount").textContent="Không tải được lịch sử phiên";
    }
  }
  function latest() { selected = null; render(); }
  function switchExam() {
    byId("examLinkStatus").hidden=true;
    rows.clear();
    byId("windowSource").disabled=Boolean(scope());
    before=null;
    older.hidden=true;
    latest();
    reload(API_BASE);
  }
  examPanel.filter.onchange=()=>{
    byId("windowSource").value=scope()?"live":"";
    byId("windowClass").value="";
    switchExam();
  };
  older.onclick=()=>reload(API_BASE,true);
  function pin() {
    selected=active?.window_id;
    byId("followLatest").textContent="Follow latest";
  }
  byId("followLatest").onclick = latest;
  byId("windowClass").onchange = latest;
  byId("windowSource").onchange = latest;
  byId("windowNotch").onchange = draw;
  byId("predictionScale").onchange = draw;
  setInterval(updateLiveStatus, 1000);
  setInterval(renderAiStatus, 1000);
  new ResizeObserver(draw).observe(canvas);
  render();
  // return { ingest, reload };
  // return { ingest, reload, noteLivePacket };
  // return { ingest, reload, noteLivePacket, noteAiStatus };
  return { ingest, reload, noteLivePacket, noteAiStatus, pin, switchExam,
           refresh:render, liveIntervals:()=>intervals.values() };
})();
