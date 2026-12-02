// A fixed entry always wins over legacy query parameters or callback state.
export function fixedThemeLocation(href) {
  const url = new URL(href);
  const path = '/blue/'; // Current delivery: one supported Academy Blue interface.
  url.pathname = path;
  url.searchParams.delete('theme');
  return {
    theme: 'senior',
    path,
    relativeURL: url.pathname + url.search + url.hash,
    label: '学院蓝'
  };
}

export function applyFixedTheme(browser = window) {
  const fixed = fixedThemeLocation(browser.location.href);
  browser.document.body.dataset.theme = fixed.theme;
  const label = browser.document.getElementById('interface-label');
  if (label) label.textContent = fixed.label;
  browser.document.title = fixed.label + ' · 中文发音数据采集平台';
  const current = browser.location.pathname + browser.location.search + browser.location.hash;
  if (current !== fixed.relativeURL) browser.history.replaceState(null, '', fixed.relativeURL);
  return fixed;
}
