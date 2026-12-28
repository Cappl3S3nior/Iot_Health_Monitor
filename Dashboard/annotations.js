// Display annotations only. The ESP32 transmits the R count, not individual positions.
// Mirror the firmware's 250 Hz energy detector on the samples actually visible here.
const ecgMarks = (() => {
  const median = list => {
    const sorted = [...list].sort((a,b) => a-b);
    const i = Math.floor(sorted.length/2);
    return (sorted[i]+sorted[sorted.length-1-i])/2;
  };

  function detect(x, rate=250) {
    const n = x.length;
    if (rate !== 250 || n < 250) return [];
    const mean = x.reduce((a,b)=>a+b,0)/n;
    const sd = Math.sqrt(x.reduce((a,b)=>a+(b-mean)**2,0)/n);
    if (!(sd > 1e-8)) return [];
    const z = Float32Array.from(x, v=>(v-mean)/sd);
    const y = new Float64Array(n+30);
    y.set(z,15);
    for (let j=1;j<=15;j++) {
      y[15-j]=2*z[0]-z[j];
      y[14+n+j]=2*z[n-1]-z[n-1-j];
    }
    // Forward/backward 6-30 Hz bandpass, solely for peak detection.
    for (const reverse of [false,true]) {
      const first = y[reverse ? y.length-1 : 0];
      for (const [b0,b1,b2,a1,a2,s0,t0] of [
        [.06297370587483145,.1259474117496629,.06297370587483145,-1.1795445414204402,.5099827327512428,.6993317119246296,-.32578889428561564],
        [1,-2,1,-1.8115528060710313,.838125964066194,-.7623054177994628,.7623054177994625],
      ]) {
        let s=s0*first,t=t0*first;
        for (let j=0;j<y.length;j++) {
          const i=reverse ? y.length-1-j : j;
          const v=y[i], out=b0*v+s;
          s=b1*v-a1*out+t;
          t=b2*v-a2*out;
          y[i]=out;
        }
      }
    }
    const power=i=>y[15+(i<0 ? -1-i : i>=n ? 2*n-1-i : i)]**2;
    const energy=new Float64Array(n);
    let sum=0;
    for(let i=-10;i<10;i++) sum+=power(i);
    for(let i=0;i<n;i++) {
      energy[i]=sum/20;
      sum+=power(i+10)-power(i-10);
    }
    const ordered=Float32Array.from(energy).sort();
    const index=(n-1)*.96, lo=Math.floor(index);
    const h=ordered[lo]+(ordered[lo+1]-ordered[lo])*(index-lo);
    if (!(h>0)) return [];
    function locate(height,prominence) {
      const candidates=[],chosen=[],peaks=[];
      for(let i=1;i<n-1;i++)
        if(energy[i]>=height*h && energy[i]>energy[i-1] && energy[i]>=energy[i+1]) candidates.push(i);
      candidates.sort((a,b)=>energy[b]-energy[a] || b-a);
      for (const i of candidates) {
        if(chosen.some(p=>Math.abs(p-i)<50)) continue;
        chosen.push(i);
        let l=energy[i],r=l;
        for(let j=i-1;j>=0 && energy[j]<=energy[i];j--) l=Math.min(l,energy[j]);
        for(let j=i+1;j<n && energy[j]<=energy[i];j++) r=Math.min(r,energy[j]);
        if(energy[i]-Math.max(l,r)>=prominence*h) peaks.push(i);
      }
      return peaks.sort((a,b)=>a-b);
    }
    let p=locate(.19,.10);
    const gaps=arr=>arr.slice(1).map((v,i)=>v-arr[i]);
    if(p.length>=3) {
      const rr=gaps(p), mid=median(rr), d=Math.max(55,.4*mid);
      if(rr.some(g=>g>1.4*mid)) {
        const weak=locate(.05,.025);
        const add=[];
        rr.forEach((g,i)=>{
          if(g<=1.4*mid) return;
          const sub=weak.filter(v=>v>=p[i]+d && v<=p[i+1]-d);
          if(sub.length) add.push(sub.reduce((a,b)=>energy[b]>energy[a]?b:a));
        });
        p=p.concat(add).sort((a,b)=>a-b);
      }
    }
    if(p.length>=7) {
      const d=gaps(p);
      const weak=p.filter((v,i)=>d[i]<=65 && energy[v]<.42*energy[p[i+1]] && (!i || d[i-1]>110));
      if(weak.length>=3) {
        const mid=median(weak.map(v=>d[p.indexOf(v)]));
        const omit=weak.filter(v=>Math.abs(d[p.indexOf(v)]-mid)<=7);
        if(omit.length>=3) p=p.filter(v=>!omit.includes(v));
      }
    }
    return p.map(i=>{
      let best=Math.max(0,i-16);
      for(let j=best+1;j<=i+16 && j<n;j++) if(Math.abs(z[j])>Math.abs(z[best])) best=j;
      return best;
    });
  }

  // R is an estimated location. Only a human or a matching reference can supply N/A/V.
  // Display heuristic for one continuous 10 s strip at 250 Hz. None of the
  // thresholds are clinical criteria. Unknown is preferable to forcing a code.
  function estimateRhythm(samples, peaks) {
    if(samples.length!==2500) return {reason:"Chờ đủ 10 giây liên tục"};
    if(!samples.every(Number.isFinite)) return {reason:"Tín hiệu bị gián đoạn"};
    if(peaks.length<8) return {reason:"Chưa đủ 7 khoảng RR"};
    const rr=peaks.slice(1).map((p,i)=>p-peaks[i]);
    if(rr.some(d=>d<65 || d>450) || peaks[0]>450 || samples.length-peaks.at(-1)>450)
      return {reason:"Kiểm tra đỉnh bỏ sót hoặc đỉnh giả"};

    // Require most rapid changes to be concentrated near detected QRS.
    let total=0, near=0, j=0, flat=0;
    for(let i=1;i<samples.length;i++) {
      const d=samples[i]-samples[i-1];
      flat=d===0 ? flat+1 : 0;
      if(flat>=125) return {reason:"Có đoạn tín hiệu phẳng"};
      while(j<peaks.length && peaks[j]<i-15) j++;
      total+=d*d;
      if(j<peaks.length && peaks[j]<=i+15) near+=d*d;
    }
    if(!total || near<.60*total) return {reason:"QRS chưa rõ hoặc có nhiễu"};

    const mid=median(rr);
    const mad=median(rr.map(d=>Math.abs(d-mid)))/mid;
    const jumps=rr.slice(1).filter((d,i)=>Math.abs(d-rr[i])>.10*mid).length;
    const regular=rr.filter(d=>Math.abs(d-mid)<=.12*mid).length;
    // Recurring short/long intervals can mimic irregularity. Test for
    // repetition before considering AFib. Require wider short-coupled
    // complexes for (B, using normalized energy as a width proxy.
    const repeats=lag=>rr.slice(lag).filter((d,i)=>Math.abs(d-rr[i])<=.10*mid).length
      >=.80*(rr.length-lag);
    const odd=median(rr.filter((_,i)=>i%2)), even=median(rr.filter((_,i)=>!(i%2)));
    const widths=rr.map((d,i)=>{
      const p=peaks[i+1];
      if(p<20 || p+20>=samples.length) return 0;
      const beat=Array.from(samples.slice(p-20,p+21));
      const base=median([...beat.slice(0,5),...beat.slice(-5)]);
      const height=beat[20]-base;
      return height ? beat.reduce((s,v)=>s+((v-base)/height)**2,0) : 0;
    });
    if(Math.abs(odd-even)>.25*mid && repeats(2)) {
      const split=(odd+even)/2;
      const short=widths.filter((w,i)=>w && rr[i]<split);
      const long=widths.filter((w,i)=>w && rr[i]>=split);
      if(short.length>=3 && long.length>=3 && median(short)>1.5*median(long))
        return {code:"(B",reason:"RR ngắn–dài luân phiên, QRS sớm rộng hơn"};
      return {reason:"RR ngắn–dài luân phiên, chưa rõ loại nhịp"};
    }
    if(mad<=.06 && regular>=rr.length-2 && jumps<=.40*(rr.length-1))
      return {code:"(N",reason:"RR chủ yếu đều"};
    // Repeated wider early beats followed by pauses can also drive RR
    // variability. Abstain even if the sequence is not strictly periodic.
    const typical=widths.filter((w,i)=>w && rr[i]>=.90*mid);
    if(typical.length<3) return {reason:"Thiếu QRS đủ rõ để so sánh"};
    const wide=1.35*median(typical);
    const pairs=widths.filter((w,i)=>w>wide && rr[i]<.90*mid && rr[i+1]>1.05*mid);
    if(pairs.length>=3) return {reason:"Nhiều QRS sớm, rộng, theo sau là RR dài"};
    if(rr.length>=9 && mad>=.09 && jumps>=.55*(rr.length-1) &&
       !repeats(2) && !repeats(3) && !repeats(4))
      return {code:"(AFIB",reason:"Nghi ngờ do RR không đều · Chưa đánh giá sóng P"};
    return {reason:"RR thay đổi, chưa đủ căn cứ phân loại"};
  }

  function showRhythm(id, result, source="Ước tính ECG/RR · 10 s") {
    const bar=document.getElementById(id);
    bar.hidden=!result;
    if(!result) return;
    const text=source+"   |   "+(result.code || "Chưa xác định")+"   ·   "+result.reason;
    if(bar.textContent!==text) bar.textContent=text;
    bar.dataset.rhythm=result.code || "";
  }

  // function draw(ctx, peaks, x, y, top, bottom, marks=[], selected=null) {
  // Live hints describe similarity to the dominant beat in this buffer only.
  // S is the broader suggestion. Only a reference or reviewer supplies A.
  // Unknown beats keep their timing marker without a letter.
  // function suggest(samples, peaks, rhythm) {
  function suggest(samples, peaks) {
    const hints=new Map();
    // if(peaks.length<6 || rhythm==="AFib") return hints;
    if(peaks.length<6) return hints;
    const rr=peaks.slice(1).map((p,i)=>p-peaks[i]);
    const period=median(rr);
    // if(period<65 || median(rr.map(d=>Math.abs(d-period)))>.12*period) return hints;
    if(period<65) return hints;
    // RR variability limits timing-based hints, not morphology comparisons.
    // const variableRR=median(rr.map(d=>Math.abs(d-period)))>.12*period;
    const variableRR=median(rr.map(d=>Math.abs(d-period)))>=.09*period;
    const beats=peaks.map(p=>{
      if(p<20 || p+20>=samples.length) return null;
      const v=Array.from(samples.slice(p-20,p+21));
      const baseline=median([...v.slice(0,5),...v.slice(-5)]);
      const height=Math.abs(v[20]-baseline);
      if(!(height>0)) return null;
      const shape=v.map(a=>(a-baseline)/height);
      if(Math.max(...shape.map(Math.abs))>1.35) return null;
      return shape;
    });
    const valid=beats.filter(Boolean);
    if(valid.length<5) return hints;
    const template=valid[0].map((_,i)=>median(valid.map(b=>b[i])));
    const dot=(a,b)=>a.reduce((s,v,i)=>s+v*b[i],0);
    const power=dot(template,template);
    if(power<1) return hints;
    const similarity=beats.map(b=>b ? dot(b,template)/Math.sqrt(dot(b,b)*power) : 0);
    if(similarity.filter(s=>s>=.90).length<.65*peaks.length) return hints;
    peaks.forEach((p,i)=>{
      const b=beats[i];
      if(!b) return;
      const before=rr[i-1]/period, after=rr[i]/period;
      const regular=r=>r>=.82 && r<=1.18;
      const similar=similarity[i]>=.92;
      // if(similar && (regular(before) || (!i && regular(after)))) hints.set(p,"N");
      // // The rolling trace can include parts of two different rhythm windows.
      // const afib=(typeof rhythm==="function" ? rhythm(p) : rhythm)==="AFib";
      const relativePower=dot(b,b)/power;
      // if(variableRR || afib) {
      if(variableRR) {
        // N describes a close shape match only. Leave short-coupled beats
        // unresolved unless there is independent evidence for a wide outlier.
        const timing=i===0 ? after : before;
        if(timing>=.80 && similarity[i]>=.95 && relativePower>=.75 && relativePower<=1.30)
          hints.set(p,"N");
      } else if(similar && (regular(before) || (!i && regular(after)))) hints.set(p,"N");
      // Only isolated, early beats with both neighbors available. These
      // relative thresholds are display heuristics, not model outputs.
      if(!(before>.45 && before<.80 && after>=.95 && after<1.6)) return;
      // if(similar) hints.set(p,"S");
      // else if(similarity[i]<.72 && dot(b,b)>power*1.40 && after>1.1) hints.set(p,"V");
      // A short RR alone cannot distinguish a supraventricular beat in AFib.
      // if(similar && !afib && !variableRR) hints.set(p,"S");
      if(similar && !variableRR) hints.set(p,"S");
      else if(similarity[i]<.72 && relativePower>1.40 && after>1.1) hints.set(p,"V");
    });
    return hints;
  }

  // Source: AI/dataset/mitdb/{100,203}.atr. Times are relative to the
  // replay start, rounded from 360 to 250 Hz. Match the complete float32
  // replay payload, never its predicted class or its fixture number alone.
  const replayNotes=new Map([
    // [616812367, ["100 · 10–20 s",[182,396,601,808,1014,1212,1412,1610,1815,2033,2238,2435],{}]],
    [616812367, ["100 · 10–20 s",[182,396,601,808,1014,1212,1412,1610,1815,2033,2238,2435],{},"(N"]],
    // [271103281, ["203 · 10–20 s",[79,176,273,442,653,779,874,1029,1144,1274,1423,1524,1688,1806,1968,2160,2322],{176:"V",653:"V"}]],
    [271103281, ["203 · 10–20 s",[79,176,273,442,653,779,874,1029,1144,1274,1423,1524,1688,1806,1968,2160,2322],{176:"V",653:"V"},"(AFIB"]],
    // [2242269608, ["100 · 180–190 s",[53,260,461,660,854,1047,1253,1383,1618,1829,2033,2227,2432],{1383:"A"}]]
    [2242269608, ["100 · 180–190 s",[53,260,461,660,854,1047,1253,1383,1618,1829,2033,2227,2432],{1383:"A"},"(N"]]
  ]);
  function annotate(w, bytes, samples, peaks) {
    if(w.source==="replay") {
      let crc=-1;
      for(const byte of bytes) {
        crc^=byte;
        for(let j=0;j<8;j++) crc=(crc>>>1) ^ ((crc&1)?0xedb88320:0);
      }
      const ref=replayNotes.get((~crc)>>>0);
      if(ref) {
        // const [record, times, exceptions]=ref;
        const [record, times, exceptions, rhythm]=ref;
        const labels=new Map();
        for(const t of times) {
          const nearby=peaks.find(p=>Math.abs(t-p)<=15 && !labels.has(p));
          labels.set(nearby??t,exceptions[t]||"N");
        }
        // return {record,labels};
        return {record,labels,rhythm};
      }
    }
    // return {record:null,labels:suggest(samples,peaks,w.label)};
    return {record:null,labels:suggest(samples,peaks),estimate:estimateRhythm(samples,peaks)};
  }
  function draw(ctx, peaks, x, y, top, bottom, marks=[], selected=null, notes={}) {
    ctx.save();
    // ctx.font="bold 12px monospace";
    ctx.font="bold 13px monospace";
    ctx.textAlign="center";
    // let previous=-Infinity, lastRR=-Infinity;
    let lastRR=-Infinity;
    const badges=[];
    const manual=new Map(marks.map(m=>[m.sample,m.symbol]));
    // const positions=[...new Set([...peaks,...manual.keys()])].sort((a,b)=>a-b);
    const labels=notes.labels || new Map();
    const positions=[...new Set([...peaks,...labels.keys(),...manual.keys()])].sort((a,b)=>a-b);
    for(const i of positions) {
      const px=x(i), py=Math.max(top+2,Math.min(bottom-2,y(i)));
      // const color=selected===i ? "#ffffff" : manual.has(i) ? "#ffcd76" : "#71dcff";
      // const symbol=manual.get(i) || "R";
      // const symbol=manual.get(i) || labels.get(i) || "R";
      // const estimate=!manual.has(i) && !notes.record && labels.has(i);
      // const caption=symbol+(estimate?"?":"");
      const symbol=manual.get(i) || labels.get(i);
      const classified=Boolean(symbol && symbol!=="?");
      // const color=({R:"#65deff",N:"#60e6a5",A:"#d9a1ff",V:"#ff8397",S:"#ffb080",F:"#91a8ff",Q:"#ffdc5c"})[symbol] || "#eee";
      const color=({N:"#60e6a5",A:"#d9a1ff",V:"#ff8397",S:"#ffb080",F:"#91a8ff",Q:"#ffdc5c"})[symbol] || "#65deff";
      // ctx.beginPath();
      // ctx.strokeStyle="#6dc4ff38";
      // ctx.setLineDash([3,4]);
      // ctx.moveTo(px,top-3);
      // ctx.lineTo(px,py);
      // ctx.stroke();
      // ctx.setLineDash([]);
      // Keep the label next to its marker. Stagger close neighbors on phones.
      // const half=estimate?11:8;
      const half=8;
      const cx=Math.max(half+1,Math.min(ctx.canvas.width/ctx.getTransform().a-half-1,px));
      const gap=selected===i ? 21 : 17;
      const choices=[py-gap,py+gap,py-gap-21,py+gap+21];
      const cy=choices.find(v=>v>=top-14 && v<=bottom-10 &&
        !badges.some(b=>Math.abs(cx-b.x)<half+b.half+1 && Math.abs(v-b.y)<20)) ?? py-gap;
      // if(symbol!=="R") {
      if(classified) {
        badges.push({x:cx,y:cy,half});
        ctx.beginPath();
        ctx.strokeStyle=color;
        ctx.lineWidth=1.25;
        ctx.moveTo(cx,cy);
        ctx.lineTo(px,py);
        ctx.stroke();
      }
      ctx.beginPath();
      // ctx.arc(px,py,selected===i ? 5 : 3,0,2*Math.PI);
      // ctx.fillStyle="#091421";
      const size=manual.has(i)?5:4;
      // if(symbol==="R") {
      if(!classified) {
        // ctx.moveTo(px,py-size-1); ctx.lineTo(px+size,py);
        // ctx.lineTo(px,py+size+1); ctx.lineTo(px-size,py); ctx.closePath();
        ctx.arc(px,py,3.6,0,2*Math.PI);
      } else if(symbol==="A" || symbol==="S") {
        ctx.moveTo(px,py-size-1); ctx.lineTo(px+size,py+size); ctx.lineTo(px-size,py+size); ctx.closePath();
      } else if(symbol==="V" || symbol==="F") ctx.rect(px-size,py-size,2*size,2*size);
      else ctx.arc(px,py,size,0,2*Math.PI);
      ctx.fillStyle=color;
      ctx.fill();
      // ctx.lineWidth=1.6;
      // ctx.strokeStyle=color;
      ctx.lineWidth=1.5;
      ctx.strokeStyle="#081220";
      ctx.stroke();
      if(selected===i) {
        ctx.beginPath();
        ctx.arc(px,py,9,0,2*Math.PI);
        ctx.strokeStyle="white";
        ctx.stroke();
      }
      // ctx.fillStyle=color;
      // if(px-previous>12 || manual.has(i) || selected===i) {
      // {
      // if(symbol!=="R") {
      if(classified) {
        // ctx.fillText(manual.get(i)||"R",px,top-9);
        // ctx.fillStyle="#102238";
        // ctx.fillRect(px-8,top-22,16,17);
        // ctx.fillStyle=color;
        // ctx.fillText(symbol,px,top-9);
        // previous=px;
        ctx.beginPath();
        ctx.roundRect(cx-half,cy-9,half*2,18,4);
        ctx.fillStyle=manual.has(i)?color:"#081522";
        ctx.fill();
        ctx.strokeStyle=selected===i?"#fff":color;
        ctx.stroke();
        ctx.fillStyle=manual.has(i)?"#081522":color;
        // ctx.fillText(caption,cx,cy+4.5);
        ctx.fillText(symbol,cx,cy+4.5);
      }
    }
    // ctx.fillStyle="#adc1da";
    ctx.fillStyle="#ffd479";
    ctx.font="bold 12px monospace";
    // for(let i=1;i<peaks.length;i++) {
      // const a=x(peaks[i-1]),b=x(peaks[i]),mid=(a+b)/2;
    // Include recovered reference beats and manually inserted beats in displayed RR.
    for(let i=1;i<positions.length;i++) {
      const a=x(positions[i-1]),b=x(positions[i]),mid=(a+b)/2;
      if(b-a>=26 && mid-lastRR>32) {
        // ctx.fillText((peaks[i]-peaks[i-1])*4,mid,top-27);
        // const ms=String((peaks[i]-peaks[i-1])*4);
        const ms=String((positions[i]-positions[i-1])*4);
        const half=ctx.measureText(ms).width/2+4;
        if(b-a>2*half+14) {
          ctx.strokeStyle="#af8847";
          ctx.lineWidth=1;
          ctx.beginPath();
          ctx.moveTo(a,top-28);ctx.lineTo(a,top-33);ctx.lineTo(mid-half,top-33);
          ctx.moveTo(b,top-28);ctx.lineTo(b,top-33);ctx.lineTo(mid+half,top-33);
          ctx.stroke();
        }
        ctx.fillText(ms,mid,top-29);
        lastRR=mid;
      }
    }
    ctx.restore();
  }

  const palette={Normal:"#52dfb4",Premature:"#ffc678",AFib:"#ff929c"};
  // function band(ctx, left, right, top, label) {
  // function band(ctx, left, right, top, label, rhythm=null) {
  function band(ctx, left, right, top, label) {
    const width=right-left;
    if(width<2) return;
    ctx.save();
    ctx.fillStyle=palette[label]+"25";
    ctx.fillRect(left,top,width,19);
    ctx.fillStyle=palette[label];
    ctx.fillRect(left,top,2,19);
    ctx.fillRect(right-2,top,2,19);
    ctx.textAlign="center";
    ctx.font="bold 11px Arial";
    // const text="AI · "+label;
    // const text=label==="AFib" ? "(AFIB · AI" : "AI · "+label;
    // const text=rhythm ? "MITDB "+rhythm+"   |   AI · "+label :
      // label==="AFib" ? "(AFIB · AI" : "AI · "+label;
    const text="AI · "+label;
    if(width>ctx.measureText(text).width+5) ctx.fillText(text,(left+right)/2,top+13);
    ctx.restore();
  }

  const realtime={
    id:"realtimeAnnotations",
    afterDatasetsDraw(chart) {
      if(!ecgStream || !ecgSeries.length) return;
      const {ctx,chartArea:{top,bottom},scales:{x,y}}=chart;
      const px=i=>x.getPixelForValue(i/ecgStream.sampleRate);
      if(!ecgStream.simulated && ecgStream.end) {
        const start=ecgStream.end-1000*ecgSeries.length/ecgStream.sampleRate;
        for(const w of windowReview.liveIntervals()) {
          if(w.start_ms>=ecgStream.end || w.end_ms<=start) continue;
          band(ctx,x.getPixelForValue(Math.max(0,w.start_ms-start)/1000),
            x.getPixelForValue((Math.min(ecgStream.end,w.end_ms)-start)/1000),top-60,w.label);
        }
      }
      // draw(ctx,ecgStream.peaks||[],px,i=>y.getPixelForValue(ecgSeries[i]),top,bottom);
      // draw(ctx,ecgStream.peaks||[],px,i=>y.getPixelForValue(ecgStream.display[i]),top,bottom);
      // const peaks=ecgStream.peaks||[];
      // draw(ctx,peaks,px,i=>y.getPixelForValue(ecgStream.display[i]),top,bottom,[],null,
        // {labels:suggest(ecgSeries,peaks)});
      for(const run of ecgStream.runs) {
        const offset=run.start-ecgStream.shift;
        const peaks=run.peaks.filter(i=>i+offset>=0);
        if(!peaks.length) continue;
        const labels=new Map();
        for(const i of peaks) if(run.labels.has(i)) labels.set(i,run.labels.get(i));
        draw(ctx,peaks,i=>px(i+offset),i=>y.getPixelForValue(ecgStream.display[i+offset]),
          top,bottom,[],null,{labels});
      }
    }
  };
  // return {draw,detect,band,realtime};
  // return {draw,detect,band,realtime,annotate,suggest};
  return {draw,detect,band,realtime,annotate,suggest,estimateRhythm,showRhythm};
})();
