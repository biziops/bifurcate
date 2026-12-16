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
  function draw(values,label,href) {
    const link = get('.reading');
    const archived = new URL(href).hostname === 'advfab.org';
    get('.trace').previousElementSibling.textContent = archived
      ? (zh?'历史回放 · AdvFab 路径':'Replay · AdvFab paths')
      : (zh?'工作负载健康度':'Workload health');
    link.href=href;
    link.textContent=label+' ↗';
    get('.trace').replaceChildren(...values.map(n=>{
      const bar=document.createElement('i');
      bar.style.flexGrow=n;
      return bar;
    }));
  }
  async function observe() {
    const url='https://flux-status.re8ch.com/';
    try {
      const res=await fetch(url+'metrics',options());
      if (!res.ok) throw Error();
      const rows=new Set((await res.text()).split('\n'));
      const domain='networking';
      if (rows.has('re8ch_gitops_observation_current{domain="'+domain+'"} 1')) {
        const values=['healthy','unhealthy','unknown'].map(state=>{
          const prefix='re8ch_gitops_health_workloads{domain="'+domain+'",health="'+state+'"} ';
          return Number([...rows].find(r=>r.startsWith(prefix))?.slice(prefix.length));
        });
        if (values.every(n=>Number.isSafeInteger(n)&&n>=0&&n<=1000000)) {
          const [ok,bad,unknown]=values;
          draw(values,zh ? '网络域 · 健康 '+ok+' / 异常 '+bad+' / 未知 '+unknown : 'Networking · '+ok+' healthy / '+bad+' unhealthy / '+unknown+' unknown',url);
          return;
        }
      }
    } catch { /* Keep the dated public sample separate from current health. */ }
    draw([11,4,3],zh?'观测不可用 · 2026-12-14 · 就绪 11 / 过期 4 / 部分 3':'Live data unavailable · 14 Dec 2026 · 11 ready / 4 stale / 3 partial','https://advfab.org/snapshot/');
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
