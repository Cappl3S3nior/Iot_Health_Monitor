const API_BASE = "http://localhost:8000";
const WS_URL = "ws://localhost:8000/ws/live";

let dashboardMode = "auto"; // auto | manual
let streamPaused = false;
let ws = null;
let ecgStream = null;

const ECG_WINDOW_SECONDS = 10;
const MAX_VITAL_POINTS = 50;
const MAX_TABLE_ROWS = 20;
const MAX_LOG_ROWS = 30;

const telemetryHistory = [];
const ecgSeries = [];
const alertsState = [];
const logsState = [];

const thresholds = {
  hrLow: 55,
  hrHigh: 120,
  spo2Low: 95,
  tempHigh: 37.8,
  sbpHigh: 140,
  dbpHigh: 90,
};

const el = {
  wsStatus: document.getElementById("wsStatus"),
  modeBtn: document.getElementById("modeBtn"),
  streamBtn: document.getElementById("streamBtn"),

  hrValue: document.getElementById("hrValue"),
  spo2Value: document.getElementById("spo2Value"),
  tempValue: document.getElementById("tempValue"),
  bpValue: document.getElementById("bpValue"),
  ecgValue: document.getElementById("ecgValue"),
  batteryValue: document.getElementById("batteryValue"),

  cardHr: document.getElementById("card-hr"),
  cardSpo2: document.getElementById("card-spo2"),
  cardTemp: document.getElementById("card-temp"),
  cardBp: document.getElementById("card-bp"),
  cardEcg: document.getElementById("card-ecg"),
  cardBattery: document.getElementById("card-battery"),

  alertList: document.getElementById("alertList"),
  logList: document.getElementById("logList"),
  telemetryTableBody: document.getElementById("telemetryTableBody"),

  btnFakeNormal: document.getElementById("btnFakeNormal"),
  btnFakeAbnormal: document.getElementById("btnFakeAbnormal"),
  btnFakeECG: document.getElementById("btnFakeECG"),
  btnClearCharts: document.getElementById("btnClearCharts"),
  btnReloadAlerts: document.getElementById("btnReloadAlerts"),
};

function addLog(message) {
  logsState.unshift({
    ts: new Date().toLocaleTimeString(),
    message,
  });
  if (logsState.length > MAX_LOG_ROWS) logsState.pop();
  renderLogs();
}

function renderLogs() {
  el.logList.innerHTML = "";
  logsState.forEach((item) => {
    const div = document.createElement("div");
    div.className = "log-item";
    div.textContent = `[${item.ts}] ${item.message}`;
    el.logList.appendChild(div);
  });
}

function setWsStatus(connected) {
  el.wsStatus.textContent = connected ? "CONNECTED" : "DISCONNECTED";
  el.wsStatus.className = connected ? "badge badge-green" : "badge badge-red";
}

function setMode(mode) {
  dashboardMode = mode;
  el.modeBtn.textContent = mode.toUpperCase();
  el.modeBtn.className = `mode-btn ${mode}`;
  addLog(`Dashboard mode switched to ${mode.toUpperCase()}`);
}

function toggleMode() {
  setMode(dashboardMode === "auto" ? "manual" : "auto");
}

function toggleStream() {
  streamPaused = !streamPaused;
  if (!streamPaused) windowReview.reload(API_BASE);
  if (!streamPaused) ecgStream = null;
  pulseDisplay.clear(streamPaused ? "Đã tạm dừng" : "Chờ gói HR mới");
  el.streamBtn.textContent = streamPaused ? "RESUME" : "PAUSE";
  el.streamBtn.className = streamPaused ? "stream-btn paused" : "stream-btn";
  addLog(streamPaused ? "Realtime stream paused" : "Realtime stream resumed");
}

function formatNumber(v, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return Number(v).toFixed(digits);
}

function resetCardClasses(card) {
  // card.classList.remove("status-normal", "status-warning", "status-danger");
  card.classList.remove("status-normal", "status-warning", "status-danger", "status-missing");
}

function setCardStatus(card, status) {
  resetCardClasses(card);
  if (status) card.classList.add(status);
}

function updateMetricCards(t) {
  el.hrValue.textContent =
    t.heart_rate != null ? Math.round(t.heart_rate) : "--";
  el.spo2Value.textContent = t.spo2 != null ? Math.round(t.spo2) : "--";
  el.tempValue.textContent = formatNumber(t.body_temp, 1);
  el.bpValue.textContent = `${t.systolic_bp ?? "--"} / ${t.diastolic_bp ?? "--"}`;
  el.ecgValue.textContent = formatNumber(t.ecg_value_mv, 3);
  el.batteryValue.textContent = t.battery_level ?? "--";

  // HR
  // if (t.heart_rate > thresholds.hrHigh || t.heart_rate < thresholds.hrLow) {
  if (!(t.heart_rate>0)) {
    // resetCardClasses(el.cardHr);
    setCardStatus(el.cardHr, "status-missing");
  } else if (t.heart_rate > thresholds.hrHigh || t.heart_rate < thresholds.hrLow) {
    setCardStatus(el.cardHr, "status-danger");
  } else {
    setCardStatus(el.cardHr, "status-normal");
  }

  // SpO2
  // if (t.spo2 < thresholds.spo2Low) {
  if (!(t.spo2>0)) {
    // resetCardClasses(el.cardSpo2);
    setCardStatus(el.cardSpo2, "status-missing");
  } else if (t.spo2 < thresholds.spo2Low) {
    setCardStatus(el.cardSpo2, "status-danger");
  } else {
    setCardStatus(el.cardSpo2, "status-normal");
  }

  // Temp
  if (t.body_temp > thresholds.tempHigh) {
    setCardStatus(el.cardTemp, "status-danger");
  } else {
    setCardStatus(el.cardTemp, "status-normal");
  }

  // BP
  if (
    t.systolic_bp > thresholds.sbpHigh ||
    t.diastolic_bp > thresholds.dbpHigh
  ) {
    setCardStatus(el.cardBp, "status-warning");
  } else {
    setCardStatus(el.cardBp, "status-normal");
  }

  setCardStatus(el.cardEcg, "status-normal");
  setCardStatus(el.cardBattery, "status-normal");
}

function buildLocalAlerts(t) {
  const arr = [];

  if (t.heart_rate != null && t.heart_rate > thresholds.hrHigh) {
    arr.push({
      level: "danger",
      title: "High Heart Rate",
      message: `${t.heart_rate} bpm`,
    });
  }

  // if (t.heart_rate != null && t.heart_rate < thresholds.hrLow) {
  if (t.heart_rate > 0 && t.heart_rate < thresholds.hrLow) {
    arr.push({
      level: "warning",
      title: "Low Heart Rate",
      message: `${t.heart_rate} bpm`,
    });
  }

  // if (t.spo2 != null && t.spo2 < thresholds.spo2Low) {
  if (t.spo2 > 0 && t.spo2 < thresholds.spo2Low) {
    arr.push({
      level: "danger",
      title: "Low SpO2",
      message: `${t.spo2}%`,
    });
  }

  if (t.body_temp != null && t.body_temp > thresholds.tempHigh) {
    arr.push({
      level: "danger",
      title: "High Temperature",
      message: `${t.body_temp} °C`,
    });
  }

  if (t.systolic_bp != null && t.systolic_bp > thresholds.sbpHigh) {
    arr.push({
      level: "warning",
      title: "High Systolic BP",
      message: `${t.systolic_bp} mmHg`,
    });
  }

  if (t.diastolic_bp != null && t.diastolic_bp > thresholds.dbpHigh) {
    arr.push({
      level: "warning",
      title: "High Diastolic BP",
      message: `${t.diastolic_bp} mmHg`,
    });
  }

  return arr;
}

function renderAlerts() {
  el.alertList.innerHTML = "";

  if (alertsState.length === 0) {
    const div = document.createElement("div");
    div.className = "log-item";
    div.textContent = "No active alerts";
    el.alertList.appendChild(div);
    return;
  }

  alertsState.forEach((a) => {
    const div = document.createElement("div");
    div.className = `alert-item ${a.level === "danger" ? "" : a.level}`;
    div.innerHTML = `
      <div class="alert-title">${a.title}</div>
      <div>${a.message}</div>
      <div class="alert-time">${a.ts}</div>
    `;
    el.alertList.appendChild(div);
  });
}

function pushAlerts(newAlerts) {
  alertsState.length = 0;
  newAlerts.forEach((a) => {
    alertsState.push({
      ...a,
      ts: new Date().toLocaleTimeString(),
    });
  });
  renderAlerts();
}

function pushTelemetryTable(t) {
  telemetryHistory.unshift(t);
  if (telemetryHistory.length > MAX_TABLE_ROWS) telemetryHistory.pop();
  renderTelemetryTable();
}

function renderTelemetryTable() {
  el.telemetryTableBody.innerHTML = "";
  telemetryHistory.forEach((t) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${t.timestamp || "-"}</td>
      <td>${t.heart_rate ?? "-"}</td>
      <td>${t.spo2 ?? "-"}</td>
      <td>${t.body_temp ?? "-"}</td>
      <td>${t.systolic_bp ?? "-"}/${t.diastolic_bp ?? "-"}</td>
      <td>${formatNumber(t.ecg_value_mv, 3)}</td>
      <td>${t.signal_quality ?? "-"}</td>
      <td>${t.battery_level ?? "-"}</td>
    `;
    el.telemetryTableBody.appendChild(tr);
  });
}

// function handleTelemetry(data) {
  // if (streamPaused) return;
function handleTelemetry(data) {
  if (streamPaused || !pulseDisplay.receive(data)) return;
  if(data.ai_status) windowReview.noteAiStatus(examPanel.device,data.ai_status);

  const row = {
    timestamp: data.timestamp || new Date().toLocaleTimeString(),
    heart_rate: data.heart_rate,
    spo2: data.spo2,
    body_temp: data.body_temp,
    systolic_bp: data.systolic_bp,
    diastolic_bp: data.diastolic_bp,
    ecg_value_mv: data.ecg_value_mv,
    signal_quality: data.signal_quality,
    battery_level: data.battery_level,
  };

  updateMetricCards(row);
  pushTelemetryTable(row);
  appendVitalsPoint(row);

  const localAlerts = buildLocalAlerts(row);
  pushAlerts(localAlerts);

  addLog(
    `Telemetry received: HR=${row.heart_rate}, SpO2=${row.spo2}, Temp=${row.body_temp}`,
  );
}

function resetRealtime() {
  ecgSeries.length = 0;
  ecgStream = null;
  document.getElementById("realtimeInfo").textContent = "Đang chờ ECG · R ước tính và RR (ms)";
  ecgMarks.showRhythm("streamRhythm",null);
  if(ecgChart) {
    ecgChart.data.datasets[0].data=[];
    applyRealtimeScale();
    ecgChart.update("none");
  }
}

function handleECG(deviceCode, data) {
  if (deviceCode !== examPanel.device) return;
  // if (!ecgChart) return;
  if (streamPaused) return;
  const { samples_mv: samples, sampling_rate: sampleRate, ecg_mv_estimated: estimated } = data;
  if (!Array.isArray(samples) || samples.length === 0) return;
  if (!Number.isInteger(sampleRate) || sampleRate <= 0) return;
  // windowReview.noteLivePacket(deviceCode);
  if (!data.simulated) windowReview.noteLivePacket(deviceCode);
  if (!ecgChart) return;

  // if (ecgStream?.deviceCode !== deviceCode || ecgStream?.sampleRate !== sampleRate ||
      // ecgStream?.estimated !== estimated) {
  // if(data.received_ms && Date.now()-data.received_ms > 1500) return;
  // const end = Date.parse(data.timestamp);
  // const span = samples.length*1000/sampleRate;
  // const simulated = Boolean(data.simulated);
  // const sameStream = ecgStream?.deviceCode===deviceCode && ecgStream.sampleRate===sampleRate &&
    // ecgStream.estimated===estimated && ecgStream.simulated===simulated;
  // // if (sameStream && Number.isFinite(end) && end<=ecgStream.end) return;
  // if (sameStream && Number.isFinite(end) && end<=ecgStream.end &&
      // (end===ecgStream.end || performance.now()-ecgStream.arrived<1500)) return;
  // // Packet timestamps are publish times. Reset on discontinuities instead of drawing a false RR.
  // if (!sameStream || !Number.isFinite(end) || Math.abs(end-ecgStream.end-span)>Math.max(90,span*.6)) {
    // ecgSeries.length = 0;
    // // ecgStream = { deviceCode, sampleRate, estimated };
    // ecgStream = { deviceCode, sampleRate, estimated, simulated };
  // }
//
  // for (const sample of samples) ecgSeries.push(sample);
  // const windowSamples = ECG_WINDOW_SECONDS * sampleRate;
  // if (ecgSeries.length > windowSamples) ecgSeries.splice(0, ecgSeries.length - windowSamples);
//
  // ecgStream.arrived = performance.now();
  // ecgStream.end = end;
  // ecgStream.peaks = ecgMarks.detect(ecgSeries,sampleRate);
  // const p=ecgStream.peaks;
  // const recent=p.length>=2 ? " · RR gần nhất "+((p.at(-1)-p.at(-2))*4)+" ms" : "";
  // document.getElementById("realtimeInfo").textContent =
    // (simulated ? "Mô phỏng · " : "") + (sampleRate===250 ?
      // "R ước tính "+p.length+recent+" · RR (ms)"+(simulated?"":" · Vùng AI theo thời gian gói, xấp xỉ") :
      // "Cần tín hiệu 250 Hz để đánh dấu R");
  // // ecgChart.data.datasets[0].data = ecgSeries.map((y, i) => ({ x: i / sampleRate, y }));
  // renderRealtime();
// }
//
// function renderRealtime() {
  // if(!ecgChart || !ecgStream) return;
  // const {sampleRate,estimated}=ecgStream;
  // ecgStream.display=ecgView(ecgSeries,document.getElementById("streamNotch").checked,sampleRate);
  // ecgChart.data.datasets[0].data = ecgStream.display.map((y,i)=>({x:i/sampleRate,y}));
  // ecgChart.options.scales.y.title.text = estimated ? "Amplitude (mV, estimated)" : "Amplitude (mV)";
  // applyRealtimeScale();
  // ecgChart.update("none");
//
  // // addLog(`ECG packet received (${samples.length} samples)`);
// }
  // if (data.received_ms && Date.now()-data.received_ms>1500) return;
  const indexed=Number.isInteger(data.first_sample) && Number.isInteger(data.boot_id);
  if(!indexed && data.received_ms && Date.now()-data.received_ms>1500) return;
  const now=performance.now(), end=Date.parse(data.timestamp);
  if(!Number.isFinite(end)) return;
  const simulated=Boolean(data.simulated);
  const span=samples.length*1000/sampleRate;
  const same=ecgStream && ecgStream.deviceCode===deviceCode &&
    // ecgStream.sampleRate===sampleRate && ecgStream.estimated===estimated && ecgStream.simulated===simulated;
    ecgStream.sampleRate===sampleRate && ecgStream.estimated===estimated && ecgStream.simulated===simulated &&
    ecgStream.indexed===indexed && (!indexed || ecgStream.boot===data.boot_id);
  if(!same) {
    ecgSeries.length=0;
    ecgMarks.showRhythm("streamRhythm",null);
    // ecgStream={deviceCode,sampleRate,estimated,simulated,queue:[],runs:[],display:[],
    ecgStream={deviceCode,sampleRate,estimated,simulated,indexed,boot:data.boot_id,queue:[],runs:[],display:[],
      latest:null,end:null,arrived:now,frame:0,analysis:0,shift:0,credit:0};
  }
  const stream=ecgStream;
  // if(!simulated) examPanel.checkClock(end,data.received_ms??Date.now());
  if(!simulated) examPanel.checkClock(end,data.received_ms??Date.now(),data.exam_offset_ms);
  const delta=end-stream.latest;
  // if(stream.latest!==null && delta<=0 && (delta===0 || now-stream.arrived<1500)) return;
  if(!indexed && stream.latest!==null && delta<=0 && (delta===0 || now-stream.arrived<1500)) return;
  // Publish times can drift when the ESP32 flushes queued samples. Preserve
  // visible history and mark uncertain intervals instead of joining two beats.
  const limit=sampleRate*ECG_WINDOW_SECONDS;
  // if(stream.latest!==null && (delta<0 || delta-span>Math.max(90,span*.6))) {
  // if(stream.latest!==null && (stream.interrupted || delta<0 || delta-span>Math.max(90,span*.6))) {
  if(indexed) {
    // The acquisition counter wraps at 2^32. Network delay and NTP changes
    // do not imply missing samples. Only a positive index gap creates a break.
    const missing=stream.nextIndex==null ? 0 : (data.first_sample-stream.nextIndex)>>>0;
    // if(missing>=0x80000000) return; // duplicate or old packet
    if(missing>=0x80000000) {
      // A delayed packet can repair its own empty slots while they remain
      // visible or queued. Never overwrite any already received measurement.
      const back=(stream.nextIndex-data.first_sample)>>>0;
      if(back<samples.length || back>ecgSeries.length+stream.queue.length+samples.length) return;
      const offset=ecgSeries.length+stream.queue.length-back;
      let redraw=false;
      samples.forEach((sample,i)=>{
        const slot=offset+i;
        if(slot<0) return;
        if(slot<ecgSeries.length) {
          if(ecgSeries[slot]===null) {
            ecgSeries[slot]=sample;
            redraw=true;
          }
        } else if(stream.queue[slot-ecgSeries.length]===null) {
          stream.queue[slot-ecgSeries.length]=sample;
        }
      });
      if(redraw) renderRealtime(true);
      return;
    }
    if(missing) stream.queue.push(...Array(Math.min(limit,missing)).fill(null));
    stream.nextIndex=(data.first_sample+samples.length)>>>0;
    stream.interrupted=false;
  } else if(stream.latest!==null && (stream.interrupted || delta<0 || delta-span>Math.max(90,span*.6))) {
    stream.interrupted=false;
    const gap=delta<0 ? 1 : Math.round((delta-span)*sampleRate/1000);
    stream.queue.push(...Array(Math.min(limit,Math.max(1,gap))).fill(null));
  }
  stream.latest=end;
  stream.arrived=now;
  stream.queue.push(...samples);
  // A suspended tab must not play back a long backlog when it becomes visible.
  if(stream.queue.length>limit) stream.queue.splice(0,stream.queue.length-limit);
  if(!stream.frame) {
    // stream.tick=now+(simulated?0:220);
    stream.tick=now+(simulated?0:320);
    stream.frame=requestAnimationFrame(t=>playECG(stream,t));
  }
}

// Consume real samples at their nominal cadence. No interpolated samples or
// synthetic flat lines. Catch up gradually after clustered WebSocket deliveries.
function playECG(s,t) {
  s.frame=0;
  if(s!==ecgStream || streamPaused) return;
  const rate=s.sampleRate;
  // if(t-s.tick>=36) {
  if(t-s.tick>=30) {
    const buffered=s.queue.length/rate;
    const speed=buffered>.65 ? 1.20 : buffered<.16 ? .94 : 1;
    s.credit+=Math.min(100,t-s.tick)*speed*rate/1000;
    s.tick=t;
    let count=Math.floor(s.credit);
    s.credit-=count;
    if(buffered>1.3) count=Math.max(count,s.queue.length-Math.round(.4*rate));
    if(s.simulated) count=s.queue.length;
    const block=s.queue.splice(0,count);
    ecgSeries.push(...block);
    const drop=Math.max(0,ecgSeries.length-rate*ECG_WINDOW_SECONDS);
    if(drop) ecgSeries.splice(0,drop);
    s.end=s.latest-s.queue.length*1000/rate;
    s.shift+=drop;
    renderRealtime(t-s.analysis>=160 || block.includes(null) || !s.queue.length);
  }
  if(s.queue.length) s.frame=requestAnimationFrame(next=>playECG(s,next));
}

function prepareTrace(s,analyze) {
  const notch=document.getElementById("streamNotch").checked;
  const hasGap=ecgSeries.includes(null);
  const runs=[];
  s.display=hasGap ? Array(ecgSeries.length).fill(null) : ecgView(ecgSeries,notch,s.sampleRate);
  let recent="";
  for(let start=0;start<ecgSeries.length;) {
    if(ecgSeries[start]===null) {start++;continue;}
    let stop=ecgSeries.indexOf(null,start);
    if(stop<0) stop=ecgSeries.length;
    const raw=hasGap?ecgSeries.slice(start,stop):ecgSeries;
    if(hasGap) ecgView(raw,notch,s.sampleRate).forEach((v,i)=>s.display[start+i]=v);
    if(analyze) {
      const p=ecgMarks.detect(raw,s.sampleRate);
      // const labels=ecgMarks.suggest(raw,p);
      // // Use the same device timestamps as the AI band. Never apply one
      // // window's label to the entire rolling trace or a simulated signal.
      // const segmentStart=s.end-(ecgSeries.length-start)*1000/s.sampleRate;
      // const segmentEnd=segmentStart+raw.length*1000/s.sampleRate;
      // const afib=s.simulated ? [] : Array.from(windowReview.liveIntervals()).filter(w=>
        // w.label==="AFib" && w.start_ms<segmentEnd && w.end_ms>segmentStart);
      // const labels=ecgMarks.suggest(raw,p,index=>{
        // const time=segmentStart+index*1000/s.sampleRate;
        // return afib.some(w=>w.start_ms<=time && time<w.end_ms) ? "AFib" : null;
      // });
      const labels=ecgMarks.suggest(raw,p);
      runs.push({start,peaks:p,labels});
      recent=p.length>=2 ? " · RR gần nhất "+((p.at(-1)-p.at(-2))*4)+" ms" : "";
    }
    start=stop+1;
  }
  if(!analyze) return;
  s.runs=runs;
  s.shift=0;
  s.analysis=performance.now();
  s.peaks=runs.flatMap(r=>r.peaks.map(i=>r.start+i));
  const holes=hasGap ? ecgSeries.filter(v=>v===null).length : 0;
  const rhythm=s.sampleRate!==250 ? {reason:"Cần tín hiệu 250 Hz"} :
    hasGap ? {reason:"Có khoảng trống trong 10 giây"} :
    ecgMarks.estimateRhythm(ecgSeries,s.peaks);
  ecgMarks.showRhythm("streamRhythm",rhythm,
    (s.simulated?"Mô phỏng · ":"")+"Ước tính ECG/RR · 10 s gần nhất");
  document.getElementById("realtimeInfo").textContent=
    (s.simulated?"Mô phỏng · ":"")+(s.sampleRate===250 ?
      "R ước tính "+s.peaks.length+recent+" · RR (ms)"+(s.simulated?"":" · Vùng AI xấp xỉ") :
      "Cần tín hiệu 250 Hz để đánh dấu R")+
    // (hasGap?" · Khoảng trống do gián đoạn thời gian":"");
    // (s.indexed ? " · "+(ecgSeries.length-ecgSeries.filter(v=>v===null).length)+" mẫu hiển thị" :
    (s.indexed ? " · "+(ecgSeries.length-holes)+" mẫu hiển thị" :
      " · Gói chưa có số thứ tự")+
    // (hasGap ? (s.indexed?" · Thiếu "+ecgSeries.filter(v=>v===null).length+" vị trí mẫu":
    (hasGap ? (s.indexed?" · Thiếu "+holes+" vị trí mẫu":
      " · Gián đoạn thời gian, chưa xác định mất mẫu") : "");
}

function renderRealtime(analyze=true) {
  if(!ecgChart || !ecgStream) return;
  const {sampleRate,estimated}=ecgStream;
  prepareTrace(ecgStream,analyze);
  ecgChart.data.datasets[0].data=ecgStream.display.map((y,i)=>({x:i/sampleRate,y}));
  if(analyze) {
    ecgChart.options.scales.y.title.text = estimated ? "Amplitude (mV, estimated)" : "Amplitude (mV)";
    applyRealtimeScale();
  }
  ecgChart.update("none");
}

function applyRealtimeScale() {
  const full = document.getElementById("realtimeScale").value === "full";
  // const { min, max, clipped } = ecgDisplayRange(ecgSeries, full, 0.02);
  const { min, max, clipped } = ecgDisplayRange(ecgStream?.display || ecgSeries, full, 0.02);
  ecgChart.options.scales.y.min = min;
  ecgChart.options.scales.y.max = max;
  document.getElementById("realtimeScaleNote").textContent =
    // clipped ? "Peaks clipped in view" : "";
    ecgSeries.length === 0 ? "Waiting for a live ECG packet" :
      clipped ? "Peaks clipped in view" : "";
}

function connectWebSocket() {
  ws = new WebSocket(WS_URL);

  ws.onopen = () => {
    windowReview.reload(API_BASE);
    setWsStatus(true);
    addLog("WebSocket connected");
  };

  ws.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data);
      // if (msg.type === "prediction" && !streamPaused) windowReview.ingest(msg.data);
      if(msg.device_code && msg.device_code!==examPanel.device) return;
      if (msg.type === "prediction" && !streamPaused) {
        windowReview.ingest(msg.data);
        // if(msg.data.source==="live" && ecgChart) ecgChart.draw();
        // if(msg.data.source==="live" && ecgChart && ecgStream?.display?.length)
          // renderRealtime(true);
        if(msg.data.source==="live" && ecgChart && ecgStream?.display?.length)
          ecgChart.draw();
      }

      if (msg.type === "telemetry") {
        // if (!streamPaused && msg.data?.ai_status) {
          // windowReview.noteAiStatus(msg.device_code, msg.data.ai_status);
        // }
        handleTelemetry(msg.data);
      } else if (msg.type === "ecg") {
        handleECG(msg.device_code, msg.data);
      } else if (msg.type === "alert") {
        addLog("Alert event received from backend");
      }
    } catch (err) {
      console.error(err);
      addLog("WS message parse error");
    }
  };

  ws.onclose = () => {
    // ecgStream = null;
    if(ecgStream) ecgStream.interrupted=true;
    pulseDisplay.clear("Mất kết nối");
    setWsStatus(false);
    addLog("WebSocket disconnected. Reconnecting in 2s...");
    setTimeout(connectWebSocket, 2000);
  };

  ws.onerror = () => {
    addLog("WebSocket error");
  };
}

// =========================
// Chart: ECG
// =========================
const ecgCtx = document.getElementById("ecgChart").getContext("2d");
// const ecgChart = new Chart(ecgCtx, {
const ecgChart = typeof Chart === "undefined" ? null : new Chart(ecgCtx, {
  plugins: [ecgMarks.realtime],
  type: "line",
  data: {
    datasets: [
      {
        label: "ECG (mV)",
        data: [],
        borderColor: "#22c55e",
        backgroundColor: "rgba(34,197,94,0.15)",
        borderWidth: 1.5,
        pointRadius: 0,
        tension: 0,
      },
    ],
  },
  options: {
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    interaction: { mode: "nearest", axis: "x", intersect: false },
    parsing: false,
    normalized: true,
    spanGaps: false,
    layout: { padding: {top: 63} },
    scales: {
      x: {
        ticks: { color: "#94a3b8", callback: (value) => value + " s" },
        grid: { color: "#1f2937" },
        type: "linear",
        min: 0,
        max: ECG_WINDOW_SECONDS,
        title: { display: true, text: "Time (s)", color: "#94a3b8" },
      },
      y: {
        // ticks: { color: "#94a3b8", callback: (value) => value + " mV" },
        ticks: { color: "#94a3b8", callback: (value) => +Number(value).toFixed(3) + " mV" },
        grid: { color: ({ tick }) => tick?.value === 0 ? "#64748b" : "#1f2937" },
        // suggestedMin: -2,
        // suggestedMax: 2,
        min: -0.01,
        max: 0.01,
        title: { display: true, text: "Amplitude (mV)", color: "#94a3b8" },
      },
    },
    plugins: {
      legend: {
        display:false,
        labels: { color: "#e5e7eb" },
      },
      tooltip: {
        callbacks: {
          title: ([point]) => point ? formatNumber(point.parsed.x, 3) + " s" : "",
          label: ({ parsed }) => formatNumber(parsed.y, 3) + " mV",
        },
      },
    },
  },
});

// =========================
// Chart: Vitals
// =========================
const vitalsCtx = document.getElementById("vitalsChart").getContext("2d");
// const vitalsChart = new Chart(vitalsCtx, {
const vitalsChart = typeof Chart === "undefined" ? null : new Chart(vitalsCtx, {
  type: "line",
  data: {
    labels: [],
    datasets: [
      {
        label: "Heart Rate",
        data: [],
        borderColor: "#ef4444",
        borderWidth: 2,
        pointRadius: 2,
        tension: 0.3,
      },
      {
        label: "SpO2",
        data: [],
        borderColor: "#3b82f6",
        borderWidth: 2,
        pointRadius: 2,
        tension: 0.3,
      },
      {
        label: "Temperature",
        data: [],
        borderColor: "#f59e0b",
        borderWidth: 2,
        pointRadius: 2,
        tension: 0.3,
      },
    ],
  },
  options: {
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    scales: {
      x: {
        ticks: { color: "#94a3b8" },
        grid: { color: "#1f2937" },
      },
      y: {
        ticks: { color: "#94a3b8" },
        grid: { color: "#1f2937" },
      },
    },
    plugins: {
      legend: {
        labels: { color: "#e5e7eb" },
      },
    },
  },
});

function appendVitalsPoint(t) {
  if (!vitalsChart) return;
  const label = t.timestamp
    ? new Date(t.timestamp).toLocaleTimeString([], { hour12: false })
    : new Date().toLocaleTimeString();

  vitalsChart.data.labels.push(label);
  // vitalsChart.data.datasets[0].data.push(t.heart_rate ?? null);
  vitalsChart.data.datasets[0].data.push(t.heart_rate>0 ? t.heart_rate : null);
  vitalsChart.data.datasets[1].data.push(t.spo2 ?? null);
  vitalsChart.data.datasets[2].data.push(t.body_temp ?? null);

  if (vitalsChart.data.labels.length > MAX_VITAL_POINTS) {
    vitalsChart.data.labels.shift();
    vitalsChart.data.datasets.forEach((ds) => ds.data.shift());
  }

  vitalsChart.update("none");
}

function clearCharts() {
  if (!ecgChart || !vitalsChart) return;
  ecgSeries.length = 0;
  ecgStream = null;
  ecgChart.data.datasets[0].data = [];
  document.getElementById("realtimeInfo").textContent="Đang chờ ECG";
  ecgMarks.showRhythm("streamRhythm",null);
  applyRealtimeScale();
  ecgChart.update();

  vitalsChart.data.labels = [];
  vitalsChart.data.datasets.forEach((ds) => (ds.data = []));
  vitalsChart.update();

  telemetryHistory.length = 0;
  renderTelemetryTable();

  alertsState.length = 0;
  renderAlerts();

  addLog("Charts and local states cleared");
}

// =========================
// Manual mode APIs
// =========================
async function postJSON(path, body) {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });

  if (!res.ok) {
    const txt = await res.text();
    throw new Error(txt || `HTTP ${res.status}`);
  }

  return res.json();
}

function buildFakeNormalTelemetry() {
  return {
    device_code: "esp32_01",
    heart_rate: 78,
    spo2: 98,
    systolic_bp: 118,
    diastolic_bp: 76,
    body_temp: 36.8,
    ecg_value: 0,
    signal_quality: 0.95,
    battery_level: 87,
  };
}

function buildFakeAbnormalTelemetry() {
  return {
    device_code: "esp32_01",
    heart_rate: 142,
    spo2: 88,
    systolic_bp: 155,
    diastolic_bp: 98,
    body_temp: 38.9,
    ecg_value: 202,
    signal_quality: 0.6,
    battery_level: 42,
  };
}

function buildFakeECG() {
  const samples = [];
  for (let i = 0; i < 120; i++) {
    const v = Math.round(200 * Math.sin(i * 0.25) + 80 * Math.sin(i * 0.05));
    samples.push(v);
  }
  return {
    device_code: "esp32_01",
    sampling_rate: 250,
    samples,
  };
}

async function sendFakeNormal() {
  if (dashboardMode !== "manual") {
    alert("Switch to MANUAL mode first.");
    return;
  }
  try {
    await postJSON("/control/test/telemetry", buildFakeNormalTelemetry());
    addLog("Fake normal telemetry sent");
  } catch (err) {
    console.error(err);
    alert("Failed to send fake normal telemetry");
  }
}

async function sendFakeAbnormal() {
  if (dashboardMode !== "manual") {
    alert("Switch to MANUAL mode first.");
    return;
  }
  try {
    await postJSON("/control/test/telemetry", buildFakeAbnormalTelemetry());
    addLog("Fake abnormal telemetry sent");
  } catch (err) {
    console.error(err);
    alert("Failed to send fake abnormal telemetry");
  }
}

async function sendFakeECG() {
  if (dashboardMode !== "manual") {
    alert("Switch to MANUAL mode first.");
    return;
  }
  try {
    await postJSON("/control/test/ecg", buildFakeECG());
    addLog("Fake ECG packet sent");
  } catch (err) {
    console.error(err);
    alert("Failed to send fake ECG");
  }
}

async function loadAlerts() {
  // Nếu backend mày chưa có API alerts list thì tạm bỏ qua phần này
  // hoặc sau này tao chỉnh lại theo route thật của mày
  addLog("Reload alerts requested");
}

// bind events
el.modeBtn.addEventListener("click", toggleMode);
el.streamBtn.addEventListener("click", toggleStream);
el.btnFakeNormal.addEventListener("click", sendFakeNormal);
el.btnFakeAbnormal.addEventListener("click", sendFakeAbnormal);
el.btnFakeECG.addEventListener("click", sendFakeECG);
el.btnClearCharts.addEventListener("click", clearCharts);
el.btnReloadAlerts.addEventListener("click", loadAlerts);
// document.getElementById("streamNotch").onchange=renderRealtime;
document.getElementById("streamNotch").onchange=()=>renderRealtime(true);
document.getElementById("realtimeScale").onchange = () => {
  if (!ecgChart) return;
  applyRealtimeScale();
  ecgChart.update("none");
};

// init
renderAlerts();
renderLogs();
setMode("auto");
setWsStatus(false);
// windowReview.reload(API_BASE);
// connectWebSocket();
examPanel.init().then(()=>{
  if(examPanel.filter.value) windowReview.switchExam();
  else windowReview.reload(API_BASE);
});
connectWebSocket();
