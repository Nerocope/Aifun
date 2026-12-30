# -*- coding: utf-8 -*-
"""生成人工校准审阅页（自包含单文件，零依赖）与内部选样记录。"""
import json, random, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
REVIEW_DIR = ROOT / "review"

SAMPLE = {
    "明显该留": [
        "modelscope:YEYIstart/shouye-nightwatch-upload",
        "modelscope:gmm2009/mother-identification-survey",
        "github:JayJayBinks/infinite-tales-rpg",
        "github:matthewthedude/rallybench",
        "bilibili:BV1yxr9B8EjY",
        "bilibili:BV19iLv6bEKh",
    ],
    "边缘可疑": [
        "github:SpicyMarinara/rpg-companion-sillytavern",
        "bilibili:BV1KwkszTE2H",
        "bilibili:BV1oJCkzrEqi",
        "modelscope:amap_cvlab/abot-world-0",
        "github:ledbetterljoshua/functional-emotions-video",
        "bilibili:BV1DwU1zEEVE",
    ],
    "明显该删": [
        "modelscope:Paradise999/minimax-h3-context-ir",
        "modelscope:Qwen/Qwen3-TTS-Demo",
        "github:specmatic/specmatic",
        "github:aiequity/ai_equity_systems",
    ],
    "随机": [
        "github:miqdadbadjuber/anti-slop",
        "github:jamez-bondos/awesome-gpt4o-images",
        "github:devill/refakts",
        "bilibili:BV1dPXNBzE8A",
    ],
}
SRC = {"github": "GitHub", "bilibili": "B站", "modelscope": "魔搭创空间", "qbitai": "量子位"}

items = {i["id"]: i for i in json.loads((DATA / "items.json").read_text(encoding="utf-8"))}
record, page = [], []
for bucket, ids in SAMPLE.items():
    for sid in ids:
        it = items[sid]
        l = it["llm"]
        record.append({
            "id": sid, "bucket": bucket, "title": l["title_zh"], "source": it["source"],
            "category": l["category"], "fun_score": l["fun_score"], "url": it["url"],
        })
        page.append({
            "id": sid, "title": l["title_zh"], "source": SRC.get(it["source"], it["source"]),
            "summary": l["summary_zh"], "evidence": l.get("ai_evidence") or "未知",
            "cover": it.get("cover") or "", "url": it["url"],
        })
random.Random(7).shuffle(page)
(DATA / "review_sample.json").write_text(json.dumps({
    "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    "total_published": sum(1 for i in items.values() if i.get("llm", {}).get("relevant") is True and i.get("status") != "rejected"),
    "random_seed": 20261231,
    "samples": record,
}, ensure_ascii=False, indent=1), encoding="utf-8")

HTML = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>AI 奇趣 · 人工审阅</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;height:100%}
body{background:#0c0d12;color:#e8e9f0;font:15px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:520px;margin:0 auto;min-height:100%;display:flex;flex-direction:column;padding:14px 14px calc(96px + env(safe-area-inset-bottom))}
header{display:flex;align-items:center;justify-content:space-between;gap:8px}
.brand{font-size:18px;font-weight:800;letter-spacing:.5px}
.brand span{background:linear-gradient(90deg,#7c5cff,#22d3a6);-webkit-background-clip:text;background-clip:text;color:transparent}
.small{font-size:12px;color:#9a9cae}
.btn{border:1px solid #272936;background:#16171f;color:#cfd1e0;border-radius:10px;padding:7px 11px;font-size:12.5px;cursor:pointer}
.btn:disabled{opacity:.35;cursor:default}
.progress{height:4px;background:#1c1e28;border-radius:99px;margin:12px 0 4px;overflow:hidden}
.progress i{display:block;height:100%;width:0;background:linear-gradient(90deg,#7c5cff,#22d3a6);transition:width .2s}
.card{background:#16171f;border:1px solid #272936;border-radius:16px;overflow:hidden;margin-top:12px}
.coverwrap{position:relative;width:100%;aspect-ratio:16/9;background:linear-gradient(135deg,#7c5cff,#22d3a6);display:flex;align-items:center;justify-content:center}
.cover{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.coverfb{color:rgba(255,255,255,.92);font-weight:700;letter-spacing:2px;font-size:14px}
.body{padding:14px 16px 18px}
.meta{display:flex;align-items:center;gap:8px;font-size:12px;color:#9a9cae;margin-bottom:6px}
.tag{padding:2px 8px;border-radius:6px;background:#232437;color:#b9bcd4}
h2{font-size:19px;line-height:1.4;margin:4px 0 8px;overflow-wrap:anywhere}
.summary{margin:0 0 12px;color:#d3d5e2;overflow-wrap:anywhere}
.box{background:#1c1e28;border:1px solid #272936;border-radius:10px;padding:10px 12px}
.box h3{margin:0 0 4px;font-size:12px;color:#22d3a6;font-weight:600}
.box p{margin:0;font-size:13.5px;color:#b9bcd4;overflow-wrap:anywhere}
.bar{position:fixed;left:0;right:0;bottom:0;padding:10px 14px calc(12px + env(safe-area-inset-bottom));background:linear-gradient(180deg,rgba(12,13,18,0),#0c0d12 28%);}
.barin{max-width:492px;margin:0 auto;display:grid;grid-template-columns:1fr 1fr;gap:12px}
.big{border:0;border-radius:16px;padding:16px 0;font-size:19px;font-weight:800;cursor:pointer;color:#fff;letter-spacing:2px}
.keep{background:#12805f}
.del{background:#b33a4a}
.big.sel{outline:3px solid #fff;outline-offset:2px}
.big:active{transform:scale(.98)}
.nav{display:flex;gap:8px;align-items:center;margin-top:10px;flex-wrap:wrap}
.done{text-align:center;padding:30px 8px}
.done h2{font-size:22px}
.done .btns{display:flex;flex-direction:column;gap:10px;margin-top:18px}
.done .btns .btn{padding:13px;font-size:15px}
textarea{width:100%;height:180px;background:#0c0d12;color:#cfd1e0;border:1px solid #272936;border-radius:10px;padding:10px;font:12px/1.5 ui-monospace,Consolas,monospace;margin-top:10px}
.toast{position:fixed;left:50%;bottom:110px;transform:translateX(-50%);background:#232437;color:#e8e9f0;padding:8px 14px;border-radius:9px;font-size:13px;opacity:0;transition:.2s;pointer-events:none;z-index:9}
.toast.on{opacity:1}
.overlay{position:fixed;inset:0;background:rgba(5,6,10,.82);display:none;align-items:flex-start;justify-content:center;z-index:20;overflow:auto;padding:24px 14px}
.overlay.on{display:flex}
.panel{max-width:520px;width:100%;background:#16171f;border:1px solid #272936;border-radius:16px;padding:16px}
.panel h3{margin:0 0 4px;font-size:17px}
.panel .row{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap}
.panel .btn{padding:10px 14px;font-size:13.5px}
.hide{display:none!important}
</style></head>
<body>
<div class="wrap">
<header>
  <div><div class="brand">AI <span>奇趣</span> · 人工审阅</div><div class="small" id="counter"></div></div>
  <button class="btn" id="exportTop">导出</button>
</header>
<div class="progress"><i id="bar"></i></div>
<div id="main"></div>
</div>
<div class="bar" id="barArea">
  <div class="barin">
    <button class="big keep" id="btnKeep">留</button>
    <button class="big del" id="btnDel">删</button>
  </div>
</div>
<div class="toast" id="toast"></div>
<div class="overlay" id="overlay">
  <div class="panel">
    <h3>导出 labels.json</h3>
    <div class="small" id="exportInfo"></div>
    <textarea id="out" readonly></textarea>
    <div class="row">
      <button class="btn" id="btnDownload">下载 labels.json</button>
      <button class="btn" id="btnCopy">复制内容</button>
      <button class="btn" id="btnClose">关闭</button>
    </div>
  </div>
</div>
<script>
var DATA = __DATA__;
var KEY = "aiq_review_v1";
var state = {decisions:{}, history:[], cursor:0};
try { var s = localStorage.getItem(KEY); if (s) state = JSON.parse(s); } catch(e) {}
if (!state.decisions) state.decisions = {};
if (!state.history) state.history = [];
var main = document.getElementById("main");
var barArea = document.getElementById("barArea");
var toastTimer = null;

function save(){ try { localStorage.setItem(KEY, JSON.stringify(state)); } catch(e){} }
function toast(t){ var el=document.getElementById("toast"); el.textContent=t; el.classList.add("on"); clearTimeout(toastTimer); toastTimer=setTimeout(function(){el.classList.remove("on");},1400); }
function esc(s){ return String(s==null?"":s).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];}); }
function decidedCount(){ return DATA.filter(function(it){return !!state.decisions[it.id];}).length; }
function nextUndecided(from){
  for (var k=1;k<=DATA.length;k++){ var j=(from+k)%DATA.length; if(!state.decisions[DATA[j].id]) return j; }
  return -1;
}
function exportData(){
  var arr = [];
  DATA.forEach(function(it){ var d=state.decisions[it.id]; if(d) arr.push({id:it.id, decision:d.decision, time:d.time}); });
  return arr;
}
function render(){
  var total = DATA.length, doneN = decidedCount();
  document.getElementById("counter").textContent = "第 " + Math.min(state.cursor+1,total) + " / " + total + " 条 · 已决定 " + doneN;
  document.getElementById("bar").style.width = (doneN/total*100) + "%";
  if (doneN >= total) { renderDone(); return; }
  var it = DATA[state.cursor];
  if (!it) { state.cursor = 0; it = DATA[0]; }
  var d = state.decisions[it.id];
  barArea.classList.remove("hide");
  document.getElementById("btnKeep").classList.toggle("sel", !!d && d.decision==="keep");
  document.getElementById("btnDel").classList.toggle("sel", !!d && d.decision==="delete");
  var cover = it.cover ? '<img class="cover" referrerpolicy="no-referrer" src="'+esc(it.cover)+'" alt="" onerror="this.style.display=\'none\'"><span class="coverfb">'+esc(it.source)+'</span>' : '<span class="coverfb">'+esc(it.source)+'</span>';
  main.innerHTML =
    '<div class="card"><div class="coverwrap">'+cover+'</div><div class="body">'+
    '<div class="meta"><span class="tag">'+esc(it.source)+'</span>'+(d?'<span>已标记：'+(d.decision==="keep"?"留":"删")+'</span>':'')+'</div>'+
    '<h2>'+esc(it.title)+'</h2><p class="summary">'+esc(it.summary)+'</p>'+
    '<div class="box"><h3>AI 证据</h3><p>'+esc(it.evidence)+'</p></div>'+
    '</div></div>'+
    '<div class="nav">'+
      '<button class="btn" id="btnPrev"'+(state.cursor<=0?' disabled':'')+'>← 上一条</button>'+
      '<button class="btn" id="btnUndo"'+(state.history.length?'':' disabled')+'>撤销上一步</button>'+
      '<a class="small" style="margin-left:auto;color:#9a9cae" href="'+esc(it.url)+'" target="_blank" rel="noopener">看原文 ↗</a>'+
    '</div>';
  var p = document.getElementById("btnPrev"); if(p) p.onclick = function(){ if(state.cursor>0){ state.cursor--; save(); render(); } };
  var u = document.getElementById("btnUndo"); if(u) u.onclick = undo;
}
function renderDone(){
  barArea.classList.add("hide");
  var arr = exportData(), keep = arr.filter(function(x){return x.decision==="keep";}).length;
  main.innerHTML = '<div class="card"><div class="done"><h2>20 条已全部审完</h2>'+
    '<p class="small">留 '+keep+' 条 · 删 '+(arr.length-keep)+' 条</p>'+
    '<div class="btns"><button class="btn" id="btnOpenExport">导出 labels.json</button>'+
    '<button class="btn" id="btnUndo2"'+(state.history.length?'':' disabled')+'>撤销上一步</button>'+
    '<button class="btn" id="btnReset">清空重来</button></div></div></div>';
  document.getElementById("btnOpenExport").onclick = openExport;
  document.getElementById("btnUndo2").onclick = undo;
  document.getElementById("btnReset").onclick = function(){ if(confirm("确定清空全部决定？")){ state={decisions:{},history:[],cursor:0}; save(); render(); } };
}
function decide(decision){
  if (decidedCount() >= DATA.length && state.decisions[DATA[state.cursor].id]) { openExport(); return; }
  var it = DATA[state.cursor];
  var prev = state.decisions[it.id];
  state.history.push({id:it.id, prev:prev?{decision:prev.decision,time:prev.time}:null, cursor:state.cursor});
  state.decisions[it.id] = {decision:decision, time:new Date().toISOString()};
  var nxt = nextUndecided(state.cursor);
  if (nxt >= 0) state.cursor = nxt;
  save(); render();
  toast(decision==="keep" ? "已标为 留" : "已标为 删");
}
function undo(){
  var h = state.history.pop();
  if (!h) return;
  if (h.prev) state.decisions[h.id] = h.prev; else delete state.decisions[h.id];
  state.cursor = h.cursor;
  save(); render(); toast("已撤销");
}
function openExport(){
  var arr = exportData();
  document.getElementById("out").value = JSON.stringify(arr, null, 2);
  document.getElementById("exportInfo").textContent = "已决定 " + arr.length + " / " + DATA.length + " 条；每项含 id、决定（keep/delete）、时间。";
  document.getElementById("overlay").classList.add("on");
}
function download(){
  var txt = document.getElementById("out").value;
  try {
    var blob = new Blob([txt], {type:"application/json"});
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = "labels.json";
    document.body.appendChild(a); a.click(); a.remove();
    toast("已触发下载");
  } catch(e){ toast("下载不可用，请手动复制"); }
}
document.getElementById("btnKeep").onclick = function(){ decide("keep"); };
document.getElementById("btnDel").onclick = function(){ decide("delete"); };
document.getElementById("exportTop").onclick = openExport;
document.getElementById("btnDownload").onclick = download;
document.getElementById("btnCopy").onclick = function(){
  var ta = document.getElementById("out"); ta.select(); ta.setSelectionRange(0, 999999);
  var ok = false; try { ok = document.execCommand("copy"); } catch(e){}
  if (navigator.clipboard) { navigator.clipboard.writeText(ta.value).then(function(){toast("已复制");}, function(){ if(ok) toast("已复制"); }); }
  else toast(ok ? "已复制" : "复制失败，请长按选择");
};
document.getElementById("btnClose").onclick = function(){ document.getElementById("overlay").classList.remove("on"); };
render();
</script>
</body></html>
"""
html_out = HTML.replace("__DATA__", json.dumps(page, ensure_ascii=False))
REVIEW_DIR.mkdir(exist_ok=True)
(REVIEW_DIR / "review.html").write_text(html_out, encoding="utf-8")
print("review/review.html", len(html_out.encode("utf-8")), "bytes; sample", len(record))
print(json.dumps(record, ensure_ascii=False, indent=1))
