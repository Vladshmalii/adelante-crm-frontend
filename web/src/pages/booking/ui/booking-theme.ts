import { createContext, useContext, useEffect, useState } from 'react';

import type { ThemeMode } from '@/shared/preferences';

const DARK_QUERY = '(prefers-color-scheme: dark)';

/** Тема устройства клиента: у сайта записи нет настроек — светлая или тёмная, как в системе. */
export function useSystemTheme(): ThemeMode {
  const [mode, setMode] = useState<ThemeMode>(() =>
    window.matchMedia(DARK_QUERY).matches ? 'dark' : 'light',
  );
  useEffect(() => {
    const media = window.matchMedia(DARK_QUERY);
    const onChange = (e: MediaQueryListEvent) => {
      setMode(e.matches ? 'dark' : 'light');
    };
    media.addEventListener('change', onChange);
    return () => {
      media.removeEventListener('change', onChange);
    };
  }, []);
  return mode;
}

/** Текущая тема сайта записи (для логотипа). */
export const BookingThemeContext = createContext<ThemeMode>('light');

export const useBookingTheme = () => useContext(BookingThemeContext);
