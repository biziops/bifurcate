window.RE8CH_NAVIGATOR_CONFIG={products:{bifurcate:{label:'Bifurcate',href:'/',icon:'https://brand-assets.re8ch.com/PRODUCTS/bifurcate/SVG/icon-light.svg',color:'#07856f'}}};

// Match the favicon and inline product marks to the navigator's resolved theme.
(function () {
  function syncMarks() {
    var mode = document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
    document.querySelectorAll('link[rel="icon"], img[src*="/PRODUCTS/"]').forEach(function (el) {
      var prop = el.tagName === 'IMG' ? 'src' : 'href';
      var next = el[prop].replace(/(PRODUCTS\/(?:among-clusters|advfab|public-edge|bifurcate)\/SVG\/)icon(?:-light|-dark)?\.svg/, '$1icon-' + mode + '.svg');
      if (el[prop] !== next) el[prop] = next;
    });
  }
  document.addEventListener('DOMContentLoaded', syncMarks);
  window.addEventListener('re8ch-theme-change', syncMarks);
})();
