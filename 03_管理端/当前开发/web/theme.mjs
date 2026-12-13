// A fixed entry always wins over legacy query parameters or callback state.
export function fixedThemeLocation(href) {
  const url = new URL(href);
  const path = '/blue/'; // One supported interface; preserve legacy entry links.
  url.pathname = path;
  url.searchParams.delete('theme');
  return {
    theme: 'senior',
    path,
    relativeURL: url.pathname + url.search + url.hash,
    label: '中文发音智能诊断与评价系统'
  };
}

export function applyFixedTheme(browser = window) {
  const fixed = fixedThemeLocation(browser.location.href);
  browser.document.body.dataset.theme = fixed.theme;
  browser.document.title = fixed.label;
  const current = browser.location.pathname + browser.location.search + browser.location.hash;
  if (current !== fixed.relativeURL) browser.history.replaceState(null, '', fixed.relativeURL);
  return fixed;
}
