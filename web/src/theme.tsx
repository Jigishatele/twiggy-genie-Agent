import { useState } from 'react';

/** Light unless this browser chose dark before. */
export function applySavedTheme() {
  document.documentElement.dataset.theme = localStorage.getItem('theme') ?? 'light';
}

export function ThemeButton() {
  const [theme, setTheme] = useState(document.documentElement.dataset.theme);
  const other = theme === 'dark' ? 'light' : 'dark';
  const change = () => {
    document.documentElement.dataset.theme = other;
    localStorage.setItem('theme', other);
    setTheme(other);
  };
  return <button type="button" className="quiet" onClick={change}>{other === 'dark' ? 'Dark' : 'Light'}<span className="wide"> mode</span></button>;
}
