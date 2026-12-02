const CALLBACK_PATHS = new Set(['/static/auth.html']);
const THEME_PATH_KEY = 'shengcai-verification-entry';

// A fixed entry always wins over legacy query parameters or callback state.
export function fixedThemeLocation(href, callbackPath = null) {
  const url = new URL(href);
  let path;
  if (/^\/blue\/?$/.test(url.pathname)) path = '/blue/';
  else if (/^\/teal\/?$/.test(url.pathname)) path = '/teal/';
  else if (url.searchParams.has('theme')) path = url.searchParams.get('theme') === 'senior' ? '/blue/' : '/teal/';
  else if (CALLBACK_PATHS.has(url.pathname) && callbackPath === '/blue/') path = '/blue/';
  else path = '/teal/';
  url.pathname = path;
  url.searchParams.delete('theme');
  return {
    theme: path === '/blue/' ? 'senior' : 'ours',
    path,
    relativeURL: url.pathname + url.search + url.hash,
    label: path === '/blue/' ? '学院蓝' : '声采 · 青绿'
  };
}

export function applyFixedTheme(browser = window) {
  let callbackPath = null;
  try { callbackPath = browser.sessionStorage.getItem(THEME_PATH_KEY); } catch {}
  const fixed = fixedThemeLocation(browser.location.href, callbackPath);
  browser.document.body.dataset.theme = fixed.theme;
  const label = browser.document.getElementById('interface-label');
  if (label) label.textContent = fixed.label;
  browser.document.title = fixed.label + ' · 中文发音数据采集平台';
  const current = browser.location.pathname + browser.location.search + browser.location.hash;
  if (current !== fixed.relativeURL) browser.history.replaceState(null, '', fixed.relativeURL);
  // This is only a same-tab email callback hint; it never changes a fixed URL.
  try { browser.sessionStorage.setItem(THEME_PATH_KEY, fixed.path); } catch {}
  return fixed;
}
