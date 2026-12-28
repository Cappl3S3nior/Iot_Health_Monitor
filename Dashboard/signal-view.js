// Display-only notch. Never feed these samples into R detection, persistence or the model.
function ecgView(samples, enabled, rate=250) {
  if (!enabled || rate!==250 || samples.length<40) return samples;
  const n=samples.length, pad=Math.min(100,n-1);
  const y=new Float64Array(n+pad*2);
  y.set(samples,pad);
  for(let i=1;i<=pad;i++) {
    y[pad-i]=samples[i];
    y[pad+n-1+i]=samples[n-1-i];
  }
  const omega=2*Math.PI*50/rate, alpha=Math.sin(omega)/(2*10);
  const b=1/(1+alpha), c=-2*Math.cos(omega)*b, a=(1-alpha)*b;
  // Forward and reverse passes avoid moving the QRS in a completed display buffer.
  for(const reverse of [false,true]) {
    let x1=y[reverse ? y.length-1 : 0], x2=x1, y1=x1, y2=x1;
    for(let j=0;j<y.length;j++) {
      const i=reverse ? y.length-1-j : j, x=y[i];
      y[i]=b*(x+x2)+c*(x1-y1)-a*y2;
      x2=x1; x1=x; y2=y1; y1=y[i];
    }
  }
  return Array.from(y.subarray(pad,pad+n));
}

// Compare packet order within a boot. The board and PC need not have the same clock.
const pulseDisplay = (() => {
  const note=document.getElementById("pulseNote");
  let boot=null, lastStamp=0, arrival=null, state="", live=false, delivery=null;
  const retired=new Set();
  const descriptions={
    no_contact:"Không có ngón tay", lost:"Mất tín hiệu mạch",
    acquiring:"Đang tìm nhịp", unavailable:"Không có mẫu cảm biến",
    valid:"Có tín hiệu", legacy:"Firmware cũ", simulated:"Dữ liệu thử"
  };
  function clear(reason) {
    live=false;
    note.textContent=reason;
    // for(const card of [el.cardHr,el.cardSpo2]) resetCardClasses(card);
    for(const card of [el.cardHr,el.cardSpo2]) setCardStatus(card,"status-missing");
    el.hrValue.textContent=el.spo2Value.textContent="--";
    // pushAlerts([]);
    for(let i=alertsState.length-1;i>=0;i--) {
      if(["High Heart Rate","Low Heart Rate","Low SpO2"].includes(alertsState[i].title)) alertsState.splice(i,1);
    }
    renderAlerts();
  }
  function update() {
    if(!live) return;
    const elapsed=performance.now()-arrival;
    // Support older boards that only publish once every three seconds.
    if(elapsed >= (state==="legacy" ? 6500 : 3500)) {
      clear("Mất cập nhật HR");
      return;
    }
    note.textContent=descriptions[state]+" · "+(elapsed/1000).toFixed(1)+" s trước";
    note.title=delivery===null ? "Thời gian từ gói HR gần nhất" :
      "Từ MQTT trên máy đến trình duyệt khoảng "+delivery+" ms";
  }
  function receive(data) {
    const stamp=Date.parse(data.timestamp);
    const id=data.ai_status?.boot_id;
    const lag=Number.isFinite(data.received_ms)?Date.now()-data.received_ms:null;
    if(lag!==null && lag>3500) return false;
    if(!data.simulated) {
      if(id!=null && id!==boot) {
        if(retired.has(id)) return false;
        if(boot!==null) retired.add(boot);
        boot=id;
        lastStamp=0;
      }
      // Recover after an NTP step once the previous value has expired.
      if(Number.isFinite(stamp) && stamp<=lastStamp &&
         (stamp===lastStamp || live || lag===null || lag>1000)) return false;
      if(Number.isFinite(stamp)) lastStamp=stamp;
    }
    delivery=lag;
    state=data.simulated?"simulated":data.pulse_state||"legacy";
    arrival=performance.now();
    live=true;
    update();
    return true;
  }
  setInterval(update,250);
  return {clear,receive};
})();
