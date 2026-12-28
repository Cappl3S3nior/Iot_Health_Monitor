const examPanel = (() => {
  const el=id=>document.getElementById(id);
  const device=new URLSearchParams(location.search).get("device") || "esp32_01";
  const base=()=>API_BASE+"/exams/"+encodeURIComponent(device);
  const date=t=>new Date(t).toLocaleString("vi-VN");
  const name=el("patientName"), filter=el("examFilter"), status=el("examStatus");
  const label=el("humanLabel"), beat=el("beatIndex"), tag=el("beatTag");
  const save=el("saveReview"), undo=el("undoReview"), box=el("reviewBox");
  let sessions=[], current=null, active=null, draft=[], peaks=[], dirty=false, busy=false;
  let redraw=()=>{};
  let changing=false, sessionRequest=0;
  function feedback(message, error=false) {
    status.textContent=message;
    status.dataset.error=String(error);
  }
  // Use several packets to distinguish clock skew from a single late delivery.
  // Never rewrite acquisition times or a patient's exam boundaries here.
  const offsets=[];
  // function checkClock(stamp,received) {
  function checkClock(stamp,received,offset) {
    const line=el("examClock");
    if(offset!==undefined) {
      line.hidden=false;
      line.dataset.ready=String(Number.isFinite(offset));
      const text=Number.isFinite(offset) ?
        "Độ lệch ước tính · giờ máy = giờ ECG "+(offset<0?"− ":"+ ")+(Math.abs(offset)/1000).toFixed(1)+" s" :
        "Đang đối chiếu giờ ECG. Nếu thiếu mốc thời gian, cửa sổ sẽ được lưu ngoài phiên.";
      if(line.textContent!==text) line.textContent=text;
      return;
    }
    offsets.push(stamp-received);
    if(offsets.length<10) return;
    if(offsets.length>25) offsets.shift();
    const seconds=Math.round(Math.max(...offsets)/1000);
    const warning=el("examClock");
    warning.hidden=Math.abs(seconds)<3;
    if(!warning.hidden) {
      const message="Giờ gói ECG "+(seconds>0?"nhanh":"chậm")+" khoảng "+Math.abs(seconds)+
        " s so với máy. Kiểm tra đồng hồ trước khi đối chiếu phiên.";
      if(warning.textContent!==message) warning.textContent=message;
    }
  }
  function progress(rows) {
    // if(!current || changing || filter.value!==String(current.id)) return;
    // const count=rows.filter(w=>w.source==="live" && w.exam_id===current.id).length;
    // el("examHint").textContent=count ? "Đã tải "+count+" cửa sổ Live của phiên · "+device :
      // "Đang chờ cửa sổ Live đầu tiên nằm trọn trong phiên (10 s) · "+device;
    if(changing) return;
    const exam=filter.value ? find(Number(filter.value)) : current;
    const hint=el("examHint");
    if(!exam) {
      hint.textContent="Chọn phiên để xem số cửa sổ đã lưu · "+device;
      return;
    }
    const loaded=rows.filter(w=>w.source==="live" && w.exam_id===exam.id).length;
    const count=Math.max(loaded,exam.window_count??0);
    const total=exam.window_count==null?"Đã tải ":"Đã lưu ";
    hint.textContent="Phiên #"+exam.id+" · "+exam.patient_name+" · "+total+count+" cửa sổ Live"+
      (exam.legacy_count ? " · "+exam.legacy_count+" cửa sổ cũ cần kiểm tra giờ" :
       !count && !exam.ended_ms ? " · Chờ đủ 10 s nằm trọn trong phiên" : "");
  }
  function sessionTitle(e) {
    const total=e.window_count==null?"":e.window_count+" cửa sổ · ";
    return "#"+e.id+" · "+e.patient_name+" · "+total+date(e.started_ms)+(e.ended_ms?"":" · Đang đo");
  }
  function noteSaved(w) {
    const link=el("examLinkStatus");
    link.hidden=true;
    if(current && !w.exam_id && !changing && (!filter.value || filter.value===String(current.id))) {
      link.hidden=false;
      link.textContent=w.clock_state==="unverified" ?
        "Cửa sổ vừa nhận đã lưu ngoài phiên vì thiếu mốc giờ tin cậy." :
        w.clock_state==="aligned" ? "Cửa sổ vừa nhận đã lưu ngoài phiên vì nằm ngoài hoặc quá sát mốc bắt đầu hay kết thúc." :
        "Chưa có thông tin đối chiếu giờ. Kiểm tra phiên bản backend đang chạy.";
    }
    if(!w.exam_id || !Number.isInteger(w.window_count)) return;
    const exam=find(w.exam_id);
    if(!exam || w.window_count<(exam.window_count??0)) return;
    exam.window_count=w.window_count;
    exam.legacy_count=w.legacy_count;
    const option=Array.from(filter.options).find(o=>o.value===String(exam.id));
    if(option) option.textContent=sessionTitle(exam);
  }
  let notes={labels:new Map()};
  const candidates=()=>[...new Set([...peaks,...notes.labels.keys(),...draft.map(b=>b.sample)])].sort((a,b)=>a-b);
  const find=id=>sessions.find(e=>e.id===id);
  const describe=w=>w.source==="replay" ? "Replay · không thuộc phiên khám" :
    w.exam_id ? find(w.exam_id)?.patient_name || "Phiên #"+w.exam_id : "Ngoài phiên đo";

  async function api(path="", method="GET", data) {
    // const r=await fetch(base()+path,{method,cache:"no-store",
    const r=await fetch(base()+path,{method,cache:"no-store",signal:AbortSignal.timeout(8000),
      headers:data?{"Content-Type":"application/json"}:{},
      body:data?JSON.stringify(data):undefined});
    if(!r.ok) {
      const err=await r.json().catch(()=>({}));
      // throw Error(typeof err.detail==="string" ? err.detail : "Không thể lưu hoặc tải dữ liệu.");
      const reason=typeof err.detail==="string" ? err.detail :
        r.status===422 ? "Kiểm tra lại tên hoặc dữ liệu nhập." : "Không thể lưu hoặc tải dữ liệu.";
      throw Error(reason+" (HTTP "+r.status+")");
    }
    return r.json();
  }

  function updateSessions() {
    const previous=filter.value;
    filter.replaceChildren(new Option("Tất cả phiên",""));
    for(const e of sessions) {
      // const title=e.patient_name+" · "+date(e.started_ms)+(e.ended_ms ? "" : " · Đang đo");
      const title=sessionTitle(e);
      filter.add(new Option(title,String(e.id)));
    }
    filter.value=previous;
    current=sessions.find(e=>e.ended_ms==null);
    el("startExam").hidden=!!current;
    el("startExam").disabled=false;
    el("finishExam").hidden=!current;
    name.disabled=!!current;
    // name.value=current?.patient_name || "";
    // status.textContent=current ? "Đang đo · "+date(current.started_ms) : "Chưa bắt đầu phiên đo";
    if(current) name.value=current.patient_name;
    // feedback(current ? "Đang đo · Phiên #"+current.id+" · "+date(current.started_ms) : "Chưa bắt đầu phiên đo");
    feedback(current ? "Đã lưu tên · Đang đo phiên #"+current.id+" · "+date(current.started_ms) : "Chưa bắt đầu phiên đo");
    el("examHint").textContent="Chỉ lưu cửa sổ Live nằm trọn trong phiên · "+device;
    if(active) el("windowExam").textContent=describe(active);
  }

  // async function init() {
    // try {
      // sessions=await api();
  async function init() {
    const request=++sessionRequest;
    try {
      const loaded=await api();
      if(request!==sessionRequest) return;
      sessions=loaded;
      updateSessions();
      if(current && !dirty && !filter.value) {
        filter.value=String(current.id);
        el("windowSource").value="live";
      }
    } catch {
      // status.textContent="Không tải được phiên đo. Kiểm tra backend.";
      if(request===sessionRequest) feedback("Không tải được phiên đo. Kiểm tra backend rồi thử lại.",true);
    }
  }

  async function changeExam(start) {
    if(changing || start===Boolean(current)) return;
    if(start && !name.value.trim()) {
      name.focus();
      // status.textContent="Nhập tên người khám.";
      feedback("Nhập tên người khám.",true);
      return;
    }
    if(dirty || busy) {
      // status.textContent="Lưu hoặc hoàn tác đối chiếu trước khi đổi phiên.";
      feedback("Lưu hoặc hoàn tác đối chiếu trước khi đổi phiên.",true);
      return;
    }
    changing=true;
    ++sessionRequest;
    const button=el(start?"startExam":"finishExam");
    const caption=button.textContent;
    button.textContent=start?"Đang bắt đầu…":"Đang kết thúc…";
    feedback("Đang lưu phiên đo…");
    name.disabled=true;
    el("startExam").disabled=el("finishExam").disabled=true;
    try {
      const result=await api(start?"":"/"+current.id+"/finish","POST",
        start ? {patient_name:name.value.trim()} : undefined);
      sessions=[result,...sessions.filter(e=>e.id!==result.id)];
      if(!start) name.value="";
      changing=false;
      updateSessions();
      filter.value=String(result.id);
      el("windowSource").value="live";
      el("windowClass").value="";
      windowReview.switchExam();
      resetRealtime();
      // if(!start) status.textContent="Đã kết thúc · "+result.patient_name;
    // } catch(error) {
      // await init();
      // status.textContent=error.message;
    // } finally {
      if(!start) feedback("Đã kết thúc · "+result.patient_name);
    } catch(error) {
      const previous=current;
      await init();
      if(current!==previous && current) windowReview.switchExam();
      const reason=error.name==="TimeoutError"?"Backend phản hồi quá chậm. Kiểm tra trạng thái phiên." :
        error instanceof TypeError?"Không kết nối được backend. Kiểm tra cổng 8000." : error.message;
      feedback(reason+(current?" · Đang đo phiên #"+current.id:""),true);
    } finally {
      changing=false;
      button.textContent=caption;
      name.disabled=!!current;
      el("startExam").disabled=el("finishExam").disabled=false;
    }
  }
  el("examForm").onsubmit=e=>{ e.preventDefault(); if(!current) changeExam(true); };
  el("finishExam").onclick=()=>changeExam(false);

  function setEditing(value) {
    dirty=value;
    save.disabled=!value || busy;
    undo.hidden=!value || busy;
    for(const id of ["windowClass","windowSource","examFilter","followLatest","olderWindows"])
      el(id).disabled=value || busy;
    el("windowList").inert=value || busy;
    el("windowSource").disabled=value || busy || Boolean(filter.value);
    for(const input of [label,beat,tag]) input.disabled=busy || (input===tag && !beat.value);
    if(value) windowReview.pin();
  }
  function showMatch() {
    const result=el("matchStatus");
    const value=label.value;
    const comparable=value && value!=="Uncertain";
    result.dataset.match=comparable ? (active.label===value?"yes":"no") : "";
    result.textContent=(dirty?"Chưa lưu":active.review?.revision?"Đã lưu":"Chưa đối chiếu")+
      (comparable ? (value===active.label?" · Khớp AI":" · Khác AI") : "")+
      (draft.length ? " · "+draft.length+" ký hiệu" : "");
  }
  function choose() {
    const i=beat.value==="" ? null : Number(beat.value);
    tag.disabled=i===null || busy;
    tag.value=draft.find(b=>b.sample===i)?.symbol || "";
    // const ix=peaks.indexOf(i);
    const displayed=candidates();
    const ix=displayed.indexOf(i);
    el("beatHint").textContent=i===null ?
      "Chọn đỉnh R để gán ký hiệu. Bấm vào vùng trống trên sóng để thêm nhịp bị bỏ sót." :
      "Mẫu "+i+" · "+(i/250).toFixed(3)+" s"+
      // (ix>0 ? " · RR trước "+(i-peaks[ix-1])*4+" ms" : "")+
      // (ix>=0 && ix+1<peaks.length ? " · RR sau "+(peaks[ix+1]-i)*4+" ms" : "");
      (ix>0 ? " · RR trước "+(i-displayed[ix-1])*4+" ms" : "")+
      (ix>=0 && ix+1<displayed.length ? " · RR sau "+(displayed[ix+1]-i)*4+" ms" : "");
    if(notes.labels.has(i)) el("beatHint").textContent+=
      // (notes.record?" · MITDB ":" · Gợi ý ")+notes.labels.get(i)+(notes.record?"":"?");
      (notes.record?" · MITDB ":" · Ước tính ")+notes.labels.get(i);
    redraw();
  }
  function options(sample=null) {
    beat.replaceChildren(new Option("Chọn đỉnh",""));
    // const indices=new Set([...peaks,...draft.map(b=>b.sample)]);
    const indices=new Set(candidates());
    if(sample!==null) indices.add(sample);
    for(const p of [...indices].sort((a,b)=>a-b)) {
      // const symbol=draft.find(b=>b.sample===p)?.symbol || (peaks.includes(p)?"R":"+");
      // const fallback=notes.labels.has(p) ? notes.labels.get(p)+(notes.record?"":"?") : peaks.includes(p)?"R":"+";
      // const fallback=notes.labels.has(p) ? notes.labels.get(p)+(notes.record?"":"?") : peaks.includes(p)?"●":"+";
      const fallback=notes.labels.get(p) || (peaks.includes(p)?"●":"+");
      const symbol=draft.find(b=>b.sample===p)?.symbol || fallback;
      // beat.add(new Option(symbol+" · "+(p/250).toFixed(3)+" s",String(p)));
      beat.add(new Option((symbol==="?"?"●":symbol)+" · "+(p/250).toFixed(3)+" s",String(p)));
    }
    beat.value=sample===null ? "" : String(sample);
    choose();
  }
  // function bind(w,detected,draw,force=false) {
  function bind(w,detected,draw,force=false,annotations=notes) {
    if(active===w && !force) return;
    active=w;
    box.hidden=!w;
    if(!w) return;
    notes=annotations;
    peaks=detected;
    redraw=draw;
    draft=[...(w.review?.beats||[])];
    label.value=w.review?.label || "";
    el("windowExam").textContent=describe(w);
    setEditing(false);
    options();
    showMatch();
  }
  label.onchange=()=>{setEditing(true);showMatch();};
  beat.onchange=()=>{windowReview.pin();choose();};
  tag.onchange=()=>{
    if(!beat.value) return;
    const sample=Number(beat.value);
    draft=draft.filter(b=>b.sample!==sample);
    if(tag.value) draft.push({sample,symbol:tag.value});
    setEditing(true);
    options(sample);
    showMatch();
  };
  el("windowTrace").onclick=e=>{
    if(!active || busy) return;
    const rect=e.currentTarget.getBoundingClientRect();
    const px=e.clientX-rect.left-12;
    const width=rect.width-24;
    if(px<0 || px>width) return;
    const sample=Math.min(2499,Math.round(px*2500/width));
    // const positions=[...peaks,...draft.map(b=>b.sample)];
    const positions=candidates();
    const nearest=positions.sort((a,b)=>Math.abs(a-sample)-Math.abs(b-sample))[0];
    windowReview.pin();
    options(Math.abs(nearest-sample)*width/2500<=12 ? nearest : sample);
  };
  undo.onclick=()=>bind(active,peaks,redraw,true);
  save.onclick=async()=>{
    const w=active;
    busy=true;
    el("matchStatus").textContent="Đang lưu…";
    setEditing(true);
    try {
      w.review=await api("/windows/"+encodeURIComponent(w.window_id)+"/review","PUT",
        {end_ms:w.end_ms,label:label.value||null,beats:draft,revision:w.review?.revision||0});
      busy=false;
      setEditing(false);
      showMatch();
      windowReview.refresh();
    } catch(error) {
      busy=false;
      setEditing(true);
      el("matchStatus").textContent=error.message;
    }
  };
  // return {init,bind,describe,device,filter,
  // return {init,bind,describe,device,filter,progress,
  // return {init,bind,describe,device,filter,progress,checkClock,
  return {init,bind,describe,device,filter,progress,checkClock,noteSaved,
    get marks(){return draft;}, get picked(){return beat.value===""?null:Number(beat.value);},
    get editing(){return dirty||busy;}};
})();
