/* Local paper theatre. SVG parts are decoded once, then articulated on canvas.
   No fetch, external fonts, CSS animation clock or per-frame SVG rasterization.
   seek(t) is deterministic, including backwards seeks and parallel shards. */
(function () {
  "use strict";
  const W = 1080, H = 1920, TAU = Math.PI * 2;
  const INK = "#352c25", PAPER = "#f6ead3";
  const FONT = '"Nirmala UI", "Noto Sans Devanagari", Mangal, sans-serif';
  const clamp = (n, a, b) => Math.min(b, Math.max(a, n));
  const hi = n => String(n).replace(/[0-9]/g, c => "०१२३४५६७८९"[Number(c)]);
  const ease = p => 1 - Math.pow(1 - clamp(p, 0, 1), 3);
  const animal = kind => ["lion", "rabbit", "mouse", "crow", "deer"].includes(kind);
  const palette = {hero:"#528a79", boss:"#a94e41", narrator:"#4e7891", mother:"#bb6270",
    sage:"#d59047", king:"#b7503d", krishna:"#e4b747", lion:"#d9a14f",
    rabbit:"#fff5e3", mouse:"#a9a0a2", crow:"#4c5669", deer:"#b98656", object:"#ce9c52"};
  const svg = (body, box, width, height) => `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="${box}">
    <defs><pattern id="fibers" width="17" height="23" patternUnits="userSpaceOnUse"><path d="M2 3l5 2m3 13l4-2M3 20l2 1" stroke="#57432b" stroke-width=".6" opacity=".14"/></pattern></defs>${body}</svg>`;
  const edged = body => `<g stroke="#fff4dc" stroke-width="7" stroke-linejoin="round" paint-order="stroke">${body}</g>`;
  function loadSVG(source) {
    return new Promise((resolve, reject) => {
      const image = new Image();
      image.onload = () => resolve(image);
      image.onerror = () => reject(new Error("Local craft SVG could not decode"));
      image.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(source);
    });
  }
  async function part(body, box, w, h) {
    const image = await loadSVG(svg(edged(body), box, w, h));
    const shade = document.createElement("canvas"); shade.width=w; shade.height=h;
    const c=shade.getContext("2d"); c.drawImage(image,0,0); c.globalCompositeOperation="source-in";
    c.fillStyle="rgba(51,36,23,.18)"; c.fillRect(0,0,w,h);
    return {image, shade, w, h};
  }
  async function rig(kind) {
    const color = palette[kind] || palette.hero;
    const skin = kind === "krishna" ? "#89b7c7" : "#dba77c";
    const isAnimal = animal(kind);
    let head;
    if (isAnimal) {
      const ears = kind === "rabbit" ? '<ellipse cx="-40" cy="-101" rx="24" ry="77" fill="#fff5e3"/><ellipse cx="40" cy="-101" rx="24" ry="77" fill="#fff5e3"/><path d="M-40-155v86M40-155v86" stroke="#dfada5" stroke-width="16"/>' :
        kind === "mouse" ? '<circle cx="-65" cy="-62" r="39" fill="#b3a7a6"/><circle cx="65" cy="-62" r="39" fill="#b3a7a6"/>' :
        kind === "deer" ? '<path d="M-48-52Q-122-126-98-29L-48-12M48-52Q122-126 98-29L48-12" fill="#b98656"/>' : "";
      const mane = kind === "lion" ? '<path d="M0-120 29-105 65-110 81-79 111-66 108-28 128 0 109 32 111 68 77 80 63 111 28 107 0 125-28 107-63 111-77 80-111 68-109 32-128 0-108-28-111-66-81-79-65-110-29-105Z" fill="#9d6037"/>' : "";
      head = ears + mane + `<ellipse cx="0" cy="0" rx="79" ry="83" fill="${color}"/><ellipse cx="0" cy="42" rx="45" ry="28" fill="#efdbc0"/><path d="M-10 19Q0 13 10 19L0 30Z" fill="#745445"/>`;
      if(kind === "crow") head += '<path d="M20 17 111 36 28 50Z" fill="#e5b64c"/>';
    } else {
      head = `<path d="M-81-58Q-93 64-48 90Q2 124 56 81Q92 41 78-61Z" fill="${skin}"/><path d="M-85-43Q-108-103-46-115Q37-153 85-80L80-25 50-67 13-58-10-81-58-56-70-17Z" fill="#45372e"/><ellipse cx="-48" cy="48" rx="19" ry="9" fill="#c67d6c" opacity=".35"/><ellipse cx="48" cy="48" rx="19" ry="9" fill="#c67d6c" opacity=".35"/>`;
      if(kind === "boss" || kind === "king") head += '<path d="M0 31Q-30 11-49 39Q-20 57 0 41Q20 57 49 39Q30 11 0 31" fill="#45372e"/>';
      if(kind === "sage") head += '<path d="M-73 36Q-45 74 0 47Q45 74 73 36L40 120 0 143-40 120Z" fill="#f3ece0"/>';
      if(kind === "king") head += '<path d="M-89-55Q-99-136 0-125Q99-136 89-55L32-74 0-63-32-74Z" fill="#e1ae58"/><path d="M-82-77 60-115M-60-115 85-77" stroke="#f7db96" stroke-width="10"/>';
      if(kind === "krishna") head += '<path d="M-76-71-70-127-26-102 0-149 29-102 70-127 76-71Z" fill="#edc459"/><ellipse cx="42" cy="-154" rx="18" ry="40" fill="#547e64"/><ellipse cx="42" cy="-158" rx="8" ry="17" fill="#3e657e"/>';
      if(kind === "mother") head += '<path d="M-96 49-94-73Q0-156 94-73L96 64 76 23 67-57Q0-108-67-57L-76 23Z" fill="#b75a6e"/><circle cy="-24" r="7" fill="#a23c35"/>';
    }
    head += '<ellipse cx="0" cy="0" rx="76" ry="80" fill="url(#fibers)" stroke="none"/>';
    const torso = isAnimal ? `<ellipse cx="0" cy="0" rx="117" ry="77" fill="${color}"/><ellipse cx="0" cy="20" rx="67" ry="50" fill="#f1dec0" opacity=".65"/>` :
      `<path d="M-60-113 60-113 88-60 80 102-80 102-88-60Z" fill="${color}"/><path d="M-11-108 0-80 11-108M0-78V66" fill="none" stroke="#284c4a" stroke-width="4"/><path d="M-73-17-54 90M65-19 52 89" stroke="#fff" opacity=".15" stroke-width="4"/>`;
    const [headPart, body, upper, lower, leg] = await Promise.all([
      part(head, "-145 -190 290 350", 290,350),
      part(torso, "-140 -130 280 260",280,260),
      part(`<path d="M-23 0Q0-16 23 0L28 94Q0 118-25 94Z" fill="${color}"/><circle cy="14" r="6" fill="#d5ba85"/>`,"-40 -20 80 150",80,150),
      part(`<path d="M-19 0 19 0 22 74Q40 84 27 101L5 114-20 100Z" fill="${isAnimal?color:skin}"/><path d="M-20 8 20 8" stroke="#72533a" opacity=".18"/>`,"-40 -10 80 140",80,140),
      part(`<path d="M-27-2 27-2 24 122 46 140Q48 153-37 149Z" fill="${isAnimal?color:kind==='krishna'?'#ebbd4c':kind==='sage'?'#d59047':'#596875'}"/>`,"-50 -15 100 180",100,180)
    ]);
    return {head:headPart,body,upper,lower,leg,animal:isAnimal,kind};
  }
  function grain() {
    const tile=document.createElement("canvas"); tile.width=96; tile.height=96;
    const ctx=tile.getContext("2d"); let seed=8173;
    for(let i=0;i<700;i++) {
      seed=(seed*16807)%2147483647; const x=seed%96;
      seed=(seed*16807)%2147483647; const y=seed%96;
      ctx.fillStyle=i%2?"rgba(90,62,32,.09)":"rgba(255,255,255,.18)";
      ctx.fillRect(x,y,1+(i%3),1);
    }
    return tile;
  }
  window.__kliprCraftInit = async function (D) {
    const stage=document.getElementById("stage"); stage.classList.add("craft");
    let canvas=document.getElementById("craftCanvas");
    if(!canvas) {canvas=document.createElement("canvas");canvas.id="craftCanvas";stage.appendChild(canvas);}
    canvas.width=D.capture_width || 720; canvas.height=Math.round(canvas.width*H/W);
    canvas.style.width=W+"px"; canvas.style.height=H+"px";
    const c=canvas.getContext("2d",{alpha:false});
    const kinds=[...new Set(D.scenes.flatMap(s=>(s.cast||[]).map(a=>a.kind)))];
    const rigs=Object.fromEntries(await Promise.all(kinds.map(async k=>[k,await rig(k)])));
    await document.fonts.ready;
    const texture=c.createPattern(grain(),"repeat");
    const drawPart=(p,x,y) => {c.drawImage(p.shade,x+6,y+10);c.drawImage(p.image,x,y);};
    function ellipse(x,y,rx,ry,fill) {c.fillStyle=fill;c.beginPath();c.ellipse(x,y,rx,ry,0,0,TAU);c.fill();}
    function line(points,color,width=5) {c.beginPath();points.forEach((p,i)=>i?c.lineTo(...p):c.moveTo(...p));c.strokeStyle=color;c.lineWidth=width;c.lineCap="round";c.stroke();}
    function polygon(points,fill) {c.beginPath();points.forEach((p,i)=>i?c.lineTo(...p):c.moveTo(...p));c.closePath();c.fillStyle=fill;c.fill();}
    function text(value,x,y,size=42,color=INK,max=900) {
      c.fillStyle=color;c.font=`800 ${size}px ${FONT}`;c.textAlign="center";c.textBaseline="middle";c.fillText(value,x,y,max);
    }
    function paper(x,y,w,h,color=PAPER) {
      const points=[]; for(let i=0;i<=20;i++)points.push([x+i*w/20,y+(i%3)*4]);
      for(let i=20;i>=0;i--)points.push([x+i*w/20,y+h-(i%4)*4]);
      polygon(points.map(p=>[p[0]+8,p[1]+13]),"rgba(60,40,24,.15)");polygon(points,color);
    }
    function background(s,t,pan) {
      const night=s.stage==="night";
      c.fillStyle=night?"#303b56":s.stage==="lab"?"#d1ddd0":s.stage==="newsroom"?"#c2d4d7":s.stage==="room"?"#e9cfae":"#d8dfcd";
      c.fillRect(0,0,W,H);
      c.save();c.translate(-pan*.25,0);
      if(s.stage==="daylight" || night) {
        ellipse(826,390,92,92,night?"#f4e5b5":"#efc465");
        for(let i=0;i<4;i++){const x=150+i*340+Math.sin(t*.2+i)*16;ellipse(x,500+i%2*110,155,39,night?"#454d66":"#f1ebd7");}
        polygon([[-100,1160],[50,940],[270,1040],[485,775],[730,1030],[980,900],[1200,1050],[1200,1450],[-100,1450]],night?"#4c6670":"#93b2a3");
        polygon([[-100,1260],[140,1040],[400,1200],[690,1070],[1000,1190],[1200,1040],[1200,1570],[-100,1570]],night?"#657b77":"#6f9982");
        if(night)for(let i=0;i<23;i++)ellipse((i*181+73)%1080,310+(i*79)%510,2+i%3,2+i%3,"#f3dfb2");
      } else {
        c.fillStyle="rgba(255,248,225,.4)";for(let x=30;x<W;x+=145)c.fillRect(x,280,3,970);
        paper(90,420,310,450,"#f4e9d2"); c.fillStyle="#a1c2c4";c.fillRect(113,444,264,398);
        line([[245,444],[245,842]],PAPER,16);line([[113,642],[377,642]],PAPER,16);
        paper(620,440,340,270,s.stage==="newsroom"?"#456d78":"#739185");
        text(s.stage==="lab"?"प्रयोगशाला":s.stage==="newsroom"?"आज की खबर":"नई सोच",790,565,42,"#fff1ce",300);
        line([[598,899],[1000,899]],"#926d4f",24);
        for(let i=0;i<5;i++){c.fillStyle=["#b56350","#d0b067","#79998b"][i%3];c.fillRect(625+i*56,774-i%2*45,39,110+i%2*45);}
      }
      c.restore();
      polygon([[0,1330],[260,1300],[530,1340],[820,1310],[1080,1340],[1080,1920],[0,1920]],night?"#af9878":"#d1b68b");
      line([[0,1360],[1080,1375]],"rgba(93,66,42,.15)",6);
      // Foreground paper tufts counter-move faster than the distant hills.
      if(s.stage==="daylight"){c.save();c.translate(pan*.7,0);for(let i=0;i<5;i++)polygon([[i*270-50,1390],[i*270,1230],[i*270+25,1370],[i*270+74,1280],[i*270+110,1400]],"#567e69");c.restore();}
      c.fillStyle=texture;c.fillRect(0,0,W,H);
    }
    function actor(a,s,t,amp,x,y,scale) {
      const r=rigs[a.kind];if(!r)return null;
      const active=a.role===s.speaker;
      const voice=active?clamp(amp,0,1):0;
      const blink=((t+(x%7)*.19)%3.3)<.12;
      const mood=s.emotion; const gesture=s.gesture;
      const lift=Math.sin(t*2.6+x)*3;
      const move=gesture==="wave"?Math.sin(t*9)*.3:Math.sin(t*2.5)*.055;
      c.save();c.translate(x,y+lift);c.scale(scale,scale);
      ellipse(5,172,140,17,"rgba(54,40,24,.14)");
      if(active){ellipse(0,-190,143+voice*16,178+voice*16,`rgba(255,237,176,${.10+voice*.16})`);}
      let shoulder=0, elbow=0;
      if(r.animal) {
        // Four short jointed legs and a species-specific head: no human clothes.
        for(let k=0;k<4;k++){c.save();c.translate(-83+k*55,40);c.rotate(Math.sin(t*2+k)*.045);c.scale(.48,.55);drawPart(r.leg,-50,-15);c.restore();}
        c.save();c.translate(112,-5);c.rotate(Math.sin(t*3)*.18);line([[0,0],[36,-29],[47,-62]],palette[a.kind],13);c.restore();
        drawPart(r.body,-140,-130);
        c.save();c.translate(a.kind==="rabbit"?0:-32,-104);c.rotate(Math.sin(t*1.5)*.045);drawPart(r.head,-145,-190);
      } else {
        for(const side of [-1,1]){c.save();c.translate(side*39,0);c.rotate(side*.07);drawPart(r.leg,-50,-15);c.restore();}
        drawPart(r.body,-140,-230);
        for(const side of [-1,1]) {
          shoulder=side*.16;elbow=-side*.12;
          if(gesture==="hands_up"){shoulder=side*-2.35;elbow=side*.45;}
          if(gesture==="wave"&&side===1){shoulder=-2.6+move;elbow=.5+move;}
          if(gesture==="point"&&side===1){shoulder=-1.25+move;elbow=-.3;}
          if(gesture==="think"&&side===1){shoulder=-.9;elbow=-1.8;}
          c.save();c.translate(side*77,-181);c.rotate(shoulder);drawPart(r.upper,-40,-20);
          c.translate(0,93);c.rotate(elbow);drawPart(r.lower,-40,-10);c.restore();
        }
        c.save();c.translate(0,-302);c.rotate(Math.sin(t*2)*.025+(mood==="thinking"?.055:0));drawPart(r.head,-145,-190);
      }
      // Eyes and mouth share the same articulated head transform.
      for(const side of [-1,1]) {
        ellipse(side*32,-8,17,blink?2:22,"#fff9e8");
        if(!blink){ellipse(side*32+Math.sin(t*.7)*2,-5,7,12,INK);ellipse(side*32+2,-10,2.5,3,"#fff");}
        const slope=mood==="angry"?side*10:mood==="sad"?-side*10:0;
        line([[side*32-16,-40-slope],[side*32+16,-40+slope]],INK,6);
      }
      const mouth=voice>.06?7+voice*15:mood==="shocked"?13:2;
      ellipse(0,62,mood==="happy"?21:14,mouth,"#6a3933");
      if(voice>.3)ellipse(0,65+voice*5,9,4,"#dd8b7c");
      c.restore();c.restore();
      return {id:a.id,kind:a.kind,role:a.role,active,mouth,blink,shoulder,elbow};
    }
    function prop(s,t,p) {
      c.save();c.translate(790,760+Math.sin(t*2.8)*7);c.rotate(Math.sin(t)*.035);
      const kind=s.prop;
      if(kind==="magnifier") {
        ellipse(0,0,98,98,"#f9efdb");ellipse(0,0,79,79,"#91bfbd");ellipse(-22,-22,23,27,"#e6eed7");line([[62,70],[147,161]],"#906849",31);
      } else if(kind==="calendar") {
        paper(-133,-130,266,260);c.fillStyle="#ba6152";c.fillRect(-133,-130,266,55);text("आज",0,20,80);
      } else if(kind==="trophy") {
        polygon([[-82,-106],[82,-106],[56,5],[18,45],[18,106],[80,106],[80,138],[-80,138],[-80,106],[-18,106],[-18,45],[-56,5]],"#d8ad4a");
        for(const side of [-1,1]){c.beginPath();c.arc(side*85,-58,52,0,TAU);c.strokeStyle="#d8ad4a";c.lineWidth=15;c.stroke();}
        text("जीत",0,-50,37,"#fff4d6",120);
      } else if(kind==="clock") {
        ellipse(0,0,119,119,"#fff4dc");ellipse(0,0,101,101,"#dbc8a9");
        for(let k=0;k<12;k++)ellipse(Math.sin(k*TAU/12)*84,-Math.cos(k*TAU/12)*84,4,4,INK);
        line([[0,0],[Math.sin(t)*75,-Math.cos(t)*75]],INK,7);line([[0,0],[47,-35]],"#b65343",11);
      } else if(kind==="comparison") {
        c.translate(-250,0);for(const side of [-1,1]){paper(side*174-145,-110,290,270,side<0?"#ead1bd":"#dae0b9");text(side<0?"बिना":"साथ",side*174,-47,48);text(side<0?"×":"✓",side*174,64,91,side<0?"#a45845":"#497960");}
      } else if(kind==="well") {
        c.translate(-210,440);paper(-220,-85,440,210,"#a79b7d");ellipse(0,-78,218,54,"#e2d5b9");ellipse(0,-78,176,34,"#486c74");
        for(let i=0;i<3;i++)line([[-210,-15+i*55],[210,-15+i*55]],"#7c725f",4);
      } else if(kind==="spotlight") {
        polygon([[-480,570],[-65,-170],[65,-170],[200,570]],"rgba(255,244,199,.23)");ellipse(0,-170,79,32,"#615345");
      }
      c.restore();
    }
    function caption(s,t) {
      const tokens=s.tokens || []; let i=tokens.findIndex(w=>t>=w.start && t<w.end);
      if(i<0)i=Math.max(0,tokens.findIndex(w=>w.start>t)-1);
      const at=Math.floor(i/2)*2;
      return tokens.slice(at,at+2).map(w=>w.w).join(" ");
    }
    function drawScene(index,t,opacity=1) {
      const s=D.scenes[index], p=clamp((t-s.start)/Math.max(.1,s.end-s.start),0,1), since=Math.max(0,t-s.start);
      const amp=(D.amplitudes||[])[Math.min((D.amplitudes||[]).length-1,Math.floor(t*D.fps))]||0;
      const pan=(s.camera_motion==="pan_left"?-1:1)*(p-.5)*36;
      // Canvas projection mirrors perspective(1200px), so the depth is baked
      // into toDataURL frames as well as browser screenshots. All motion is seek-based.
      const dolly=24*Math.sin(p*Math.PI*.5), focal=1200;
      function plane(z,draw){
        const projection=focal/(focal-z-dolly);
        c.save();c.translate(540,960);c.scale(projection,projection);
        c.translate(-540+pan*z/240,-960);draw();c.restore();
      }
      c.save();c.globalAlpha=opacity;
      background(s,t,pan*.25);
      c.save();c.translate(540,1000);
      const zoom=s.camera_motion==="push_in"?1+p*.065:s.camera_motion==="pull_back"?1.065-p*.065:1;
      c.scale(zoom,zoom);c.translate(-540+pan*.35,-1000);
      if(["shake_impact"].includes(s.camera_motion)&&since<.6)c.translate(Math.sin(since*85)*8*(1-since/.6),Math.cos(since*71)*5*(1-since/.6));
      if(s.prop==="spotlight")prop(s,t,p);
      const cast=s.cast||[], actors=[];
      cast.forEach((a,i)=>{
        const count=cast.length;const x=count===1?440:count===2?300+i*480:220+i*325;
        const scale=count===1?1.65:count===2?1.38:1.12;
        plane(18+i*14,()=>actors.push(actor(a,s,t,amp,x,1090,scale)));
      });
      if(s.prop!=="spotlight"&&s.prop!=="none")plane(62,()=>prop(s,t,p));
      c.restore();
      // A few near-plane paper flecks: deterministic positions, no timers.
      for(let i=0;i<12;i++) {
        const x=(i*109+Math.sin(t+i)*14)%1080,y=(420+i*101-t*(7+i%4))%1050;
        plane(110,()=>{c.save();c.translate(x,y);c.rotate(t*.22+i);c.fillStyle=s.mood_light==="tense_crimson"?"#d38464":"#e7c477";c.globalAlpha=opacity*.5;c.fillRect(-3,-5,6,10);c.restore();});
      }
      text("कागज़ की कहानी",250,104,29, s.stage==="night"?PAPER:INK,390);
      text(hi(index+1)+" / "+hi(D.scenes.length),917,104,28,s.stage==="night"?PAPER:INK,180);
      c.save();c.translate(540,255-36*(1-ease(since/.25))+Math.sin(t*1.4)*4);c.transform(1,Math.sin(t*.7)*.018,Math.cos(t*.5)*.015,1,0,0);c.rotate(Math.sin(t*.8)*.012);
      paper(-414,-90,828,180,"#f8edcf");c.fillStyle="rgba(176,144,90,.26)";c.fillRect(-319,-106,117,35);c.fillRect(212,-106,117,35);
      text(s.badge||"असली सच",0,1,64,INK,750);c.restore();
      paper(74,1470,932,234,"#fff1d3");
      const lineText=caption(s,t);
      if(!D.burn_captions)text(lineText,540,1583,70,INK,850);
      c.fillStyle="#b59972";c.fillRect(85,1775,910,8);c.fillStyle="#568476";c.fillRect(85,1775,910*clamp(t/D.duration,0,1),8);
      text("हर मोड़ पर एक नई बात",540,1832,27,s.stage==="night"?PAPER:INK,850);
      c.restore();return {index,stage:s.stage,badge:s.badge,prop:s.prop,actors,caption:lineText,grain:true};
    }
    window.seek = function(t) {
      t=clamp(t,0,Math.max(0,D.duration-.001));
      const index=Math.max(0,D.scenes.findIndex((s,i)=>t<s.end||i===D.scenes.length-1));
      c.setTransform(canvas.width/W,0,0,canvas.height/H,0,0);
      c.globalAlpha=1;
      const since=t-D.scenes[index].start;
      if(index>0&&since<.16){drawScene(index-1,D.scenes[index-1].end-.001);window.__kliprState=drawScene(index,t,ease(since/.16));}
      else window.__kliprState=drawScene(index,t);
    };
    window.__kliprFrame = function(t,quality) {window.seek(t);return canvas.toDataURL("image/jpeg",quality).split(",")[1];};
    window.seek(0);
  };
})();
