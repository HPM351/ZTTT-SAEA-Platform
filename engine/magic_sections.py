"""Self-contained local geometric preview. No network, no solver output, no imported scripts."""
import json
from html import escape


def sections(mapping):
    data = {
        "parts": [p for p in mapping["operations"] if p["material"] != "selection"],
        "guide": mapping["geometry"]["domain_mm"], "emitter": mapping["geometry"]["emitter"],
        "volts": mapping["physics"]["requested_V"], "bz": mapping["physics"]["magnetic_T"][2],
        "duration": mapping["physics"]["duration_ns"],
        "probes": mapping["numerics"]["probes"],
    }
    choice = mapping["candidate"]
    label = mapping["source"]["file"]
    if choice:
        label += " · BO #" + str(choice["index"])
    payload = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    return _PAGE.replace("__TITLE__", escape(label)).replace("__DATA__", payload).encode("utf8")


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>CST → MAGIC3D | 几何核对</title>
<style>
*{box-sizing:border-box}body{margin:0;padding:clamp(14px,3vw,42px);background:#f2f5f7;color:#172d37;
font:15px/1.55 system-ui,"Microsoft YaHei",sans-serif}main{max-width:1220px;margin:auto}
header,.top,.controls,.legend{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header{justify-content:space-between}h1,h2,p{margin:0}h1{font-size:26px;letter-spacing:-.6px}
h2{font-size:17px}.sub,small{color:#526674;overflow-wrap:anywhere}.flag{font-weight:600;background:#fff1d3;
color:#725106;padding:5px 12px;border-radius:7px}.controls{margin:19px 0}.controls button{border:1px solid #b9cbd1;
border-radius:7px;font:inherit;background:white;color:#183542;padding:6px 14px;cursor:pointer}
.controls button:hover{background:#def4ef}.legend{font-size:13px;gap:17px;margin-bottom:13px}.legend i{
width:11px;height:11px;display:inline-block;background:var(--ink);border-radius:2px;margin-right:5px}
.grid{display:grid;grid-template-columns: .93fr 1.65fr;gap:16px}article{background:#fff;padding:18px;
border:1px solid #d7e0e4;border-radius:14px;min-width:0}canvas{display:block;width:100%;height:auto}
.top{justify-content:space-between;margin-bottom:6px}.top output{font-variant-numeric:tabular-nums;font-weight:650;color:#00695d}
input{width:100%;margin:15px 0 9px;accent-color:#007a68}.facts{padding:15px 0;display:flex;flex-wrap:wrap;gap:10px 20px}
#detail{margin-top:14px;padding-top:14px;border-top:1px solid #e0e7ea;font-size:14px}
#warn{color:#974416}footer{margin:16px 0;color:#526674;font-size:13px}
@media(max-width:820px){.grid{grid-template-columns:1fr}#cross{max-width:410px;margin:auto}h1{font-size:22px}}
</style></head>
<body><main>
<header><div><h1>模型截面核对</h1><p class="sub">__TITLE__</p></div>
<span class="flag">静态几何 · 未求解</span></header>
<div class="facts" id="facts"></div>
<div class="legend"><span><i style="--ink:#243e4d"></i>理想导体 / 背景</span>
<span><i style="--ink:#a9653d"></i>铜（按理想导体）</span><span><i style="--ink:#e5edf1"></i>真空</span>
<span><i style="--ink:#00b28c"></i>发射体</span><span><i style="--ink:#7755b8"></i>入口电壁</span><span><i style="--ink:#f0a53b"></i>当前剖切位置</span></div>
<div class="controls"><strong>定位结构</strong><button id="emit">发射体</button><button id="cavity">谐振腔</button>
<button id="slot">耦合槽</button><button id="cone">模式转换器</button>
<button id="plane">输出面</button></div>
<div class="grid">
<article><div class="top"><h2>横截面</h2><output id="pos"></output></div>
<canvas id="cross" width="900" height="900" aria-label="横截面"></canvas>
<input id="z" type="range" aria-label="截面轴向位置" step="0.001"><small>沿管轴移动截面。角度从右侧起，逆时针增加。</small></article>
<article><div class="top"><h2>轴向剖面</h2><output id="angle"></output></div>
<canvas id="long" width="1560" height="620" aria-label="轴向剖面"></canvas>
<input id="phi" type="range" aria-label="径向剖切角" min="0" max="359.999" step="0.001">
<small>上半部对应选定角度，下半部对应反向。按实际比例绘制，细小边界请结合 mapping.json 核对。</small>
<div id="detail"></div><p id="warn"></p></article></div>
<footer>剖面依据导出前的连续几何和材料顺序绘制。紫色为原入口平面外侧的电壁，右侧截止到 CST 原输出面，未显示数值吸收延长段。图中不包含原生网格、场强或求解结果。</footer>
</main><script>
"use strict";
const data=__DATA__;
const $=id=>document.getElementById(id), g=data.guide, parts=data.parts, e=data.emitter;
const deg=Math.PI/180, fmt=x=>Number(x.toFixed(4)), rad=g.radius, span=g.z_max-g.z_min;
const lookup=name=>parts.find(p=>p.name===name);
const color=p=>p.name==="entrywall"?"#7755b8":p.name==="emitter"?"#00b28c":({pec:"#243e4d",copper:"#a9653d",void:"#e5edf1"})[p.material];
const mid=p=>(p.lo[2]+p.hi[2])/2, az=p=>(p.lo[1]+p.hi[1])/2;
$("z").min=g.z_min;$("z").max=g.z_max;
$("facts").textContent=[fmt(data.volts/1000)+" kV",fmt(data.bz)+" T",fmt(data.duration)+" ns",
"发射长度 "+fmt(e.z_mm[1]-e.z_mm[0])+" mm","出口半径 "+fmt(g.output_radius)+" mm"].join("　 · 　");
if(data.probes.some(p=>p.status!=="field"))$("warn").textContent="有探针位于已核实的同轴真空区以外。未移动原始坐标，详见 mapping.json。";
function range(p,z){
 let [r,,a]=p.lo,[R,,b]=p.hi,t=(z-a)/(b-a),[x,y,u,v]=p.shape;
 if(p.kind==="cone"){r=x+(y-x)*t;R=u+(v-u)*t}
 if(p.kind==="round"){let h=Math.max(0,z-b+x,y===2?a+x-z:0);R=R-x+Math.sqrt(Math.max(0,x*x-h*h))}
 if(p.kind==="notch")r+=(u-r)*Math.max(0,(z-y)/(x-y));
 if(p.kind==="slot" && x!==y){
   const end=r+(R-r)*Math.max(0,Math.min(1,(z-x)/(y-x)));if(y>x)R=end;else r=end
 }
 return [r,R]
}
function cross(z,phi){
 const c=$("cross").getContext("2d"),k=395/rad;c.clearRect(0,0,900,900);c.save();c.translate(450,450);
 for(const p of parts){
  if(z<p.lo[2]||z>=p.hi[2])continue;
  const [r,R]=range(p,z),a=-p.lo[1]*deg,b=-p.hi[1]*deg;
  if(R<=r)continue;
  c.beginPath();c.arc(0,0,R*k,a,b,true);if(r)c.arc(0,0,r*k,b,a);else c.lineTo(0,0);
  c.closePath();c.fillStyle=color(p);c.fill()
 }
 c.save();c.rotate(-phi*deg);c.beginPath();c.moveTo(-409,0);c.lineTo(409,0);
 c.strokeStyle="#f0a53b";c.lineWidth=4;c.stroke();c.beginPath();c.arc(409,0,10,0,Math.PI*2);c.fillStyle="#f0a53b";c.fill();c.restore();
 c.font="24px system-ui";c.fillStyle="#4d626d";c.textAlign="center";c.fillText("0°",432,8);c.fillText("90°",0,-421);c.restore()
}
function longitudinal(z,phi){
 const c=$("long").getContext("2d"),k=Math.min(1460/span,490/rad/2),x=v=>780+(v-g.z_min-span/2)*k;
 c.clearRect(0,0,1560,620);
 for(const sign of [1,-1]){
  const a=sign>0?phi:(phi+180)%360;
  for(const p of parts){
   if(a<p.lo[1]||a>=p.hi[1])continue;
   const l=p.lo[2],h=Math.min(g.z_max,p.hi[2]);if(l>=h)continue;
   let levels=[l,h];
   if(p.kind==="round")levels=Array.from({length:121},(_,i)=>l+(h-l)*i/120);
   if(p.kind==="slot")levels.push(Math.max(...p.shape));
   if(p.kind==="notch")levels.push(p.shape[1]);
   levels.sort((a,b)=>a-b);c.beginPath();
   for(const i of [1,0]){
    for(const t of levels)c.lineTo(x(t),290-sign*range(p,t)[i]*k);
    levels.reverse()
   }
   c.closePath();c.fillStyle=color(p);c.fill()
  }
 }
 c.strokeStyle="#f0a53b";c.lineWidth=4;c.beginPath();c.moveTo(x(z),23);c.lineTo(x(z),555);c.stroke();
 c.font="26px system-ui";c.textAlign="center";c.fillStyle="#4d626d";
 for(const t of [g.z_min,0,g.z_max])c.fillText(fmt(t)+" mm",Math.max(85,Math.min(1460,x(t))),595)
}
function draw(){
 const z=Number($("z").value),phi=Number($("phi").value);
 $("pos").textContent="z = "+fmt(z)+" mm";$("angle").textContent="φ = "+fmt(phi)+"°";
 cross(Math.min(z,g.z_max-1e-7),phi);longitudinal(z,phi);
 $("detail").textContent="发射体半径 "+fmt(e.radius_mm)+" mm，z 从 "+fmt(e.z_mm[0])+" 到 "+fmt(e.z_mm[1])+
 " mm。入口电壁内面位于 z = "+fmt(g.z_min)+" mm，原输出面位于 z = "+fmt(g.z_max)+" mm。";
}
function jump(z,angle){$("z").value=z;$("phi").value=angle;draw()}
const cavity=lookup("cav00"),slot=lookup("slot00"),taper=lookup("taper");
$("z").oninput=draw;$("phi").oninput=draw;$("cavity").onclick=()=>jump(mid(cavity),az(cavity));
$("slot").onclick=()=>jump(mid(slot),az(slot));$("cone").onclick=()=>jump(mid(taper),0);
$("plane").onclick=()=>jump(g.z_max,0);$("emit").onclick=()=>jump(mid(lookup("emitter")),az(cavity));
$("slot").click();
</script></body></html>
"""
