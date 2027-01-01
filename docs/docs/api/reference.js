// Shows openapi.json with Scalar, served from this site. Colours come from /site.css, so the theme needs no second setting.
(() => {
  const root = document.documentElement, mount = document.getElementById('reference');
  if (!window.Scalar) return; // The note in the page stays.
  const url = mount.dataset.openapi;
  mount.replaceChildren();
  Scalar.createApiReference(mount, {
    url, layout: 'classic', theme: 'none', withDefaultFonts: false, telemetry: false, agent: { disabled: true }, mcp: { disabled: true },
    hideTestRequestButton: true, hideClientButton: true, hideDarkModeToggle: true, hideSearch: true, showDeveloperTools: 'never',
    persistAuth: false, documentDownloadType: 'none', defaultOpenAllTags: true, hideModels: true, defaultHttpClient: { targetKey: 'shell', clientKey: 'curl' },
    hiddenClients: { shell: ['wget', 'httpie'], ...Object.fromEntries(['c', 'clojure', 'csharp', 'dart', 'fsharp', 'go', 'http', 'java', 'js', 'kotlin',
      'node', 'objc', 'ocaml', 'php', 'powershell', 'python', 'r', 'ruby', 'rust', 'swift'].map(name => [name, true])) },
  });
  const sync = () => {
    const dark = root.dataset.theme === 'dark';
    document.body.classList.toggle('dark-mode', dark);
    document.body.classList.toggle('light-mode', !dark);
  };
  new MutationObserver(sync).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
  // Scalar sets its own class once, after it has started.
  new MutationObserver(() => { if (document.body.classList.contains('dark-mode') !== (root.dataset.theme === 'dark')) sync(); })
    .observe(document.body, { attributes: true, attributeFilter: ['class'] });
  sync();
})();
