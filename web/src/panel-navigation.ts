import { CONFIG } from './config';

export function panelView(hash: string): string {
  const view = hash.slice(1);
  return CONFIG.nav.some(entry => entry.id === view) ? view : 'home';
}

export function navigatePanel(browser: Pick<Window, 'history' | 'location'>, selection: string): string {
  const next = panelView('#' + selection);
  // A route change stays in the same document but must still be reachable by
  // the browser's Back/Forward controls (usually the phone's system Back).
  if (panelView(browser.location.hash) !== next) browser.history.pushState(null, '', '#' + next);
  return next;
}
