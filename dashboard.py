"""Builds a single self-contained HTML dashboard (docs/index.html) from archive + stats.

Works offline in any browser. Served by GitHub Pages (public repos / paid plans)
or sent to you on demand with /dashboard.  All post text is inserted with textContent
(never innerHTML), so channel content cannot inject scripts.
"""
import json
import os
import re

import analyze
import store

OUT = os.path.join("docs", "index.html")

TEMPLATE = r"""<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>رادار کانال‌ها</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--tx:#1b1f24;--mut:#6b7280;--bd:#e5e7eb;--pos:#16a34a;--neg:#dc2626;--neu:#9ca3af;--ac:#2563eb}
@media(prefers-color-scheme:dark){:root{--bg:#0f1216;--card:#171b21;--tx:#e6e8eb;--mut:#9aa3af;--bd:#262c35;--ac:#60a5fa}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);font:15px/1.8 Vazirmatn,Tahoma,system-ui,sans-serif}
.wrap{max-width:980px;margin:0 auto;padding:16px}
h1{font-size:20px;margin:6px 0 14px}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));margin-bottom:12px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:14px;margin-bottom:12px}
.grid .card{margin:0}
.row{display:grid;gap:12px;grid-template-columns:200px 1fr}
@media(max-width:640px){.row{grid-template-columns:1fr}}
.k{color:var(--mut);font-size:12px}.v{font-size:24px;font-weight:700}
.mut{color:var(--mut);font-size:12px}
#donut{width:110px;height:110px;border-radius:50%;margin:10px auto}
#bars{display:flex;align-items:flex-end;gap:6px;height:110px;margin-top:10px}
#bars div{flex:1;background:var(--ac);border-radius:4px 4px 0 0;min-height:2px;position:relative}
#bars span{position:absolute;top:-18px;width:100%;text-align:center;font-size:10px;color:var(--mut)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.chip{background:var(--bg);border:1px solid var(--bd);border-radius:99px;padding:0 10px;font-size:12px}
.cloud span{display:inline-block;margin:2px 8px;color:var(--ac)}
table{width:100%;border-collapse:collapse;font-size:13px}
td,th{padding:6px 4px;border-bottom:1px solid var(--bd);text-align:right}
a{color:var(--ac);text-decoration:none}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px}
input,select{font:inherit;padding:6px 10px;border:1px solid var(--bd);border-radius:8px;background:var(--bg);color:var(--tx)}
input{flex:1;min-width:160px}
.post{padding:10px 0;border-bottom:1px solid var(--bd)}
.pt{white-space:pre-wrap;word-break:break-word}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-left:6px;background:var(--neu)}
.dot.pos{background:var(--pos)}.dot.neg{background:var(--neg)}
</style></head><body><div class="wrap">
<h1>📡 رادار کانال‌ها</h1>
<div class="grid" id="cards"></div>
<div class="row">
 <div class="card"><div class="k">احساس کلی</div><div id="donut"></div><div class="mut" id="dl"></div></div>
 <div class="card"><div class="k">پیام در روزهای اخیر</div><div id="bars"></div></div>
</div>
<div class="card"><div class="k">🔥 موضوعات داغ امروز</div><div id="trends" class="chips"></div></div>
<div class="card"><div class="k">کلیدواژه‌های پرتکرار</div><div id="cloud" class="cloud"></div></div>
<div class="card"><div class="k">کانال‌ها</div><table id="chs"></table></div>
<div class="card">
 <div class="bar"><input id="q" placeholder="جستجو در پیام‌ها…"><select id="fc"></select>
 <select id="fs"><option value="">همهٔ احساس‌ها</option><option value="pos">مثبت</option><option value="neg">منفی</option><option value="neu">خنثی</option></select></div>
 <div id="list"></div>
</div></div>
<script id="d" type="application/json">__DATA__</script>
<script>
(function(){
const D=JSON.parse(document.getElementById('d').textContent),S=D.stats;
const $=id=>document.getElementById(id);
const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e};
const fa=n=>Number(n).toLocaleString('fa-IR');
const SN={pos:'مثبت',neg:'منفی',neu:'خنثی'};
const norm=s=>(s||'').replace(/ي/g,'ی').replace(/ك/g,'ک').toLowerCase();
const days=Object.entries(S.days||{});
const last=days.length?days[days.length-1][1]:0;
const sn=S.sentiment||{pos:0,neg:0,neu:0};
const tot=(sn.pos+sn.neg+sn.neu)||1;
const chs=Object.entries(S.channels||{});
[['کل پیام‌ها',S.total],['آخرین روز',last],['پیام‌های مثبت',Math.round(100*sn.pos/tot)+'٪'],['کانال‌ها',chs.length]].forEach(a=>{
 const c=el('div','card');c.append(el('div','k',a[0]),el('div','v',typeof a[1]==='number'?fa(a[1]):a[1]));$('cards').append(c)});
const p1=100*sn.pos/tot,p2=p1+100*sn.neg/tot;
$('donut').style.background='conic-gradient(var(--pos) 0 '+p1+'%,var(--neg) '+p1+'% '+p2+'%,var(--neu) '+p2+'% 100%)';
$('dl').textContent='🟢 '+fa(sn.pos)+'  🔴 '+fa(sn.neg)+'  ⚪️ '+fa(sn.neu);
const mx=Math.max(1,...days.map(d=>d[1]));
days.slice(-14).forEach(d=>{const b=el('div');b.style.height=Math.max(2,100*d[1]/mx)+'%';b.title=d[0];b.append(el('span',null,fa(d[1])));$('bars').append(b)});
if(D.trends.length)D.trends.forEach(t=>$('trends').append(el('span','chip','🔥 '+t.w+' ×'+fa(t.r)+' ('+fa(t.n)+')')));else $('trends').append(el('span','mut','فعلاً موضوع غیرعادی نیست'));
const kws=Object.entries(S.keywords||{}).slice(0,30),km=Math.max(1,...kws.map(k=>k[1]));
kws.forEach(k=>{const s=el('span',null,k[0]);s.style.fontSize=(12+18*k[1]/km)+'px';s.title=k[1];$('cloud').append(s)});
const th=el('tr');['کانال','پیام','مثبت','منفی'].forEach(h=>th.append(el('th',null,h)));$('chs').append(th);
chs.sort((a,b)=>b[1].n-a[1].n).forEach(([ch,c])=>{const r=el('tr'),td=el('td'),a=el('a',null,'@'+ch);a.href='https://t.me/'+ch;a.target='_blank';a.rel='noopener';td.append(a);
 r.append(td,el('td',null,fa(c.n)),el('td',null,fa(c.pos)),el('td',null,fa(c.neg)));$('chs').append(r)});
const fc=$('fc');fc.append(new Option('همهٔ کانال‌ها',''));chs.forEach(([ch])=>fc.append(new Option('@'+ch,ch)));
const posts=D.posts.slice().reverse();
function item(p){const d=el('div','post'),h=el('div');
 const a=el('a',null,'@'+p.ch);a.href='https://t.me/'+p.ch+'/'+p.id;a.target='_blank';a.rel='noopener';
 const dot=el('span','dot '+p.s);dot.title=SN[p.s]||'';const t=new Date(p.ts);
 h.append(dot,a,el('span','mut',isNaN(t)?'':' · '+t.toLocaleString('fa-IR')));d.append(h,el('div','pt',p.text));
 if(p.kw&&p.kw.length){const k=el('div','chips');p.kw.slice(0,5).forEach(w=>k.append(el('span','chip',w)));d.append(k)}return d}
function render(){const q=norm($('q').value.trim()),c=fc.value,s=$('fs').value,L=$('list');L.replaceChildren();let n=0;
 for(const p of posts){if(c&&p.ch!==c)continue;if(s&&p.s!==s)continue;if(q&&!norm(p.text).includes(q))continue;L.append(item(p));if(++n>=80)break}
 if(!n)L.append(el('div','mut','موردی پیدا نشد'))}
['input','change'].forEach(e=>{$('q').addEventListener(e,render);fc.addEventListener(e,render);$('fs').addEventListener(e,render)});
render();
})();
</script></body></html>
"""


def build():
    """Write docs/index.html and return its bytes."""
    posts = []
    for p in store.recent_posts(500):
        ch, pid = str(p.get("ch", "")), p.get("id")
        if re.fullmatch(r"[a-z][a-z0-9_]{2,31}", ch) and isinstance(pid, int):
            posts.append({"ch": ch, "id": pid, "ts": p.get("ts", ""), "text": str(p.get("text", "")),
                          "s": p.get("s") if p.get("s") in ("pos", "neg", "neu") else "neu",
                          "kw": [str(w) for w in (p.get("kw") or [])][:5]})
    st = analyze.STATS
    data = {
        "posts": posts,
        "stats": {
            "total": st.get("total", 0),
            "sentiment": st.get("sentiment", {}),
            "channels": st.get("channels", {}),
            "days": dict(sorted(st.get("days", {}).items())[-14:]),
            "keywords": dict(sorted(st.get("keywords", {}).items(), key=lambda kv: -kv[1])[:40]),
        },
        "trends": [{"w": w, "n": n, "r": r} for w, n, r in analyze.trends(min_count=3)],
    }
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    out = TEMPLATE.replace("__DATA__", blob)
    os.makedirs("docs", exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(out)
    return out.encode("utf-8")
