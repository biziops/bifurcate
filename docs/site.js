// Enhancements for the pages built from site/. Without this file every section is simply shown.
(() => {
  const zh = document.documentElement.lang.startsWith('zh');

  // Install: one way at a time, addressed by its hash.
  const tabs = document.querySelector('[data-tabs]');
  if (tabs) {
    const links = [...tabs.querySelectorAll('a')], panels = [...document.querySelectorAll('.panel')];
    const show = () => {
      const current = panels.find(panel => '#' + panel.id === location.hash) || panels[0];
      panels.forEach(panel => { panel.hidden = panel !== current; });
      links.forEach(link => link.hash === '#' + current.id ? link.setAttribute('aria-current', 'true') : link.removeAttribute('aria-current'));
    };
    // Keep the page where it is: the panels all start at the same place.
    document.addEventListener('click', event => {
      const link = event.target.closest?.('a[href^="#"]');
      if (!link || event.metaKey || event.ctrlKey || event.shiftKey || !panels.some(panel => '#' + panel.id === link.hash)) return;
      event.preventDefault();
      history.pushState(null, '', link.hash);
      show();
    });
    window.addEventListener('popstate', show);
    window.addEventListener('hashchange', show);
    show();
    if (location.hash) window.scrollTo(0, 0);
  }

  document.querySelectorAll('pre').forEach(pre => {
    const button = document.createElement('button'), box = document.createElement('div');
    const label = zh ? '复制' : 'Copy';
    Object.assign(button, { type: 'button', textContent: label });
    button.setAttribute('aria-live', 'polite');
    button.onclick = async () => {
      try { await navigator.clipboard.writeText(pre.textContent); button.textContent = zh ? '已复制' : 'Copied'; }
      catch { button.textContent = zh ? '请手动复制' : 'Copy by hand'; }
      setTimeout(() => { button.textContent = label; }, 2000);
    };
    box.className = 'code';
    pre.replaceWith(box);
    box.append(pre, button);
  });

  // Commits of the last 14 days, asked at most once an hour. On failure the plain text stays.
  const source = document.querySelector('[data-repo]');
  async function activity() {
    const day = 86400000, today = Math.floor(Date.now() / day), key = 'activity:' + source.dataset.repo;
    let sample;
    try { sample = JSON.parse(localStorage.getItem(key)); } catch { /* blocked or unreadable */ }
    if (sample?.today !== today || !(Date.now() - sample.at < 3600000) || sample.days?.length !== 14) {
      const response = await fetch('https://api.github.com/repos/' + source.dataset.repo + '/commits?per_page=100&since=' +
        new Date((today - 13) * day).toISOString(), { credentials: 'omit', signal: AbortSignal.timeout(10000) });
      if (!response.ok) return;
      const days = Array(14).fill(0);
      for (const { commit } of await response.json()) {
        const index = 13 - today + Math.floor(Date.parse(commit.committer.date) / day);
        if (index >= 0 && index < 14) days[index]++;
      }
      sample = { today, days, more: !!response.headers.get('link')?.includes('rel="next"'), at: Date.now() };
      try { localStorage.setItem(key, JSON.stringify(sample)); } catch { /* blocked */ }
    }
    const { days, more } = sample, total = days.reduce((a, b) => a + b, 0) + (more ? '+' : '');
    source.querySelector('[data-activity]').textContent = zh ? `最近 14 天 ${total} 次提交` : `${total} commits in the last 14 days`;
    const bars = source.querySelector('.bars');
    bars.replaceChildren(...days.map((count, i) => {
      const bar = document.createElement('i');
      bar.style.height = Math.max(6, 100 * count / Math.max(1, ...days)) + '%';
      bar.title = new Date((today - 13 + i) * day).toISOString().slice(0, 10) + ' UTC · ' + count;
      bar.classList.toggle('none', !count);
      return bar;
    }));
    bars.hidden = false;
  }
  if (source) activity().catch(() => {});

  const footer = document.querySelector('re8ch-footer');
  const sync = () => footer.setAttribute('theme', document.documentElement.dataset.theme || 'light');
  new MutationObserver(sync).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  sync();
})();
