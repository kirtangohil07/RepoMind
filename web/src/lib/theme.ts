/** Theme choice shared by the header toggle and the account menu. Stored under the key the layout script reads. */
export type ThemeChoice = 'light' | 'dark' | 'system';
const KEY = 'repomind-theme';
export const THEME_EVENT = 'repomind:theme';

export function readThemeChoice(): ThemeChoice {
  try {
    const t = localStorage.getItem(KEY);
    return t === 'light' || t === 'dark' ? t : 'system';
  } catch { return 'system'; }
}

export function resolveTheme(choice: ThemeChoice): 'light' | 'dark' {
  if (choice !== 'system') return choice;
  return window.matchMedia?.('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
}

export function applyTheme(choice: ThemeChoice): void {
  try {
    if (choice === 'system') localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, choice);
  } catch { /* storage unavailable: still apply for this page */ }
  document.documentElement.dataset.theme = resolveTheme(choice);
  window.dispatchEvent(new Event(THEME_EVENT));
}
