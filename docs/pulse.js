(() => {
  const panel = document.querySelector('aside[data-repo]');
  const get = selector => panel.querySelector(selector);
  const zh = document.documentElement.lang.startsWith('zh');
  const options = () => ({credentials:'omit', cache:'no-store', signal:AbortSignal.timeout(10000)});
  const day = 86400000;
  async function activity() {
    const today = Math.floor(Date.now()/day);
    const key = 'activity:'+panel.dataset.repo;
    let sample;
    try { sample=JSON.parse(localStorage.getItem(key)); } catch {}
    if (!sample || sample.end!==new Date().toISOString().slice(0,10)) {
      try { sample=await (await fetch('/activity.json')).json(); } catch {}
    }
    if (sample && Array.isArray(sample.days) && sample.days.length===14 &&
        sample.days.every(n=>Number.isSafeInteger(n)&&n>=0)) {
      const end=Date.parse(sample.end)/day;
      renderDays(sample.days,end,sample.more);
      if (end===today && Date.now()-sample.at<3600000) return;
    }
    const since = new Date((today-13)*day).toISOString();
    const res = await fetch('https://api.github.com/repos/'+panel.dataset.repo+'/commits?per_page=100&since='+since,options());
    if (!res.ok) return;
    const commits = await res.json();
    const days = Array(14).fill(0);
    for (const {commit} of commits) {
      const index = 13-today+Math.floor(Date.parse(commit.committer.date)/day);
      if (index>=0 && index<14) days[index]++;
    }
    const more=res.headers.get('link')?.includes('rel="next"');
    try { localStorage.setItem(key,JSON.stringify({end:new Date().toISOString().slice(0,10),days,more,at:Date.now()})); } catch {}
    renderDays(days,today,more);
  }
  function renderDays(days,today,more) {
    const total = days.reduce((a,b)=>a+b,0);
    const count = total+(more?'+':'');
    const end = new Date(today*day).toISOString().slice(0,10);
    get('.activity').textContent = zh ? '截至 '+end+' 的 14 天 · '+count+' 次提交 ↗' : count+' commits · 14 days through '+end+' ↗';
    get('.bars').replaceChildren(...days.map((n,i)=>{
      const bar = document.createElement('i');
      bar.style.height = Math.max(4,100*n/Math.max(1,...days))+'%';
      bar.title = new Date((today-13+i)*day).toISOString().slice(0,10)+' UTC · '+n;
      if (!n) bar.style.opacity='.2';
      return bar;
    }));
  }
  const reading=get('.reading');
  const trace=get('.trace');
  const hour=3600000;
  let busy=false;
  async function observe() {
    if (busy) return;
    busy=true;
    try {
      const response=await fetch('https://pillars-infra.github.io/network-gitops/customer-network/network.json',options());
      if (!response.ok) throw Error();
      const data=await response.json();
      const history=data.history;
      if (data.schemaVersion!=='pillars-network-public-v1'||data.preview||data.step!=='1h'||
          !Array.isArray(history.t)||!history.t.length||history.t.length>168) throw Error();
      const samples=new Map();
      history.t.forEach((time,i)=>{
        const t=Date.parse(time), median=history.p50Ms[i], high=history.p95Ms[i];
        if (t%hour===0 && t<=Date.now() && Number.isFinite(median) && median>=0 &&
            Number.isFinite(high) && high>=median && high<60000) samples.set(t,{median,high});
      });
      const last=Math.max(...samples.keys());
      if (!Number.isFinite(last)) throw Error();
      const replay=data.stale!==false||Date.now()-last>3*hour;
      const {median,high}=samples.get(last);
      const stamp=new Date(last).toISOString().slice(0,16).replace('T',' ')+' UTC';
      const max=Math.max(1,...Array.from(samples.values(),s=>s.median));
      const bars=Array.from({length:24},(_,i)=>{
        const t=last-(23-i)*hour;
        const point=samples.get(t);
        const bar=document.createElement('i');
        bar.style.height=point?Math.max(5,100*point.median/max)+'%':'3px';
        bar.style.animationDelay=(i*35)+'ms';
        if (!point) bar.className='missing';
        bar.title=new Date(t).toISOString().slice(0,13).replace('T',' ')+':00 UTC · '+
          (point?'P50 '+point.median+' ms':(zh?'无采样':'No sample'));
        return bar;
      });
      trace.replaceChildren(...bars);
      reading.textContent=(replay?(zh?'历史回放 · ':'Replay · '):'')+stamp+' · P50 '+median+' ms · P95 '+high+' ms ↗';
    } catch {
      trace.replaceChildren();
      reading.textContent=zh?'暂无网络观测 · 查看数据源 ↗':'Network sample unavailable · View source ↗';
    } finally { busy=false; }
  }
  activity().catch(()=>{}); // Keep the commits link on API errors.
  observe();
  setInterval(()=>{if(!document.hidden) observe();},300000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden) observe();});
  const footer=document.querySelector('re8ch-footer');
  const sync=()=>footer.setAttribute('theme',document.documentElement.dataset.theme||'light');
  new MutationObserver(sync).observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
  sync();
})();
