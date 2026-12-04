import { create } from 'zustand';
import { persist } from 'zustand/middleware';

export type ThemeMode = 'light' | 'dark';

interface PreferencesState {
  themeMode: ThemeMode;
  siderCollapsed: boolean;
  /** Последний выбранный шаг сетки Розкладу (хв); `null` — не выбирали. */
  calendarStep: number | null;
  toggleTheme: () => void;
  setSiderCollapsed: (collapsed: boolean) => void;
  setCalendarStep: (step: number) => void;
}

/** Локальные UI-настройки пользователя (переживают перезагрузку). */
export const usePreferencesStore = create<PreferencesState>()(
  persist(
    (set) => ({
      // По умолчанию — тёмная тема; выбор пользователя сохраняется в браузере.
      themeMode: 'dark',
      siderCollapsed: false,
      calendarStep: null,
      toggleTheme: () => {
        set((s) => ({ themeMode: s.themeMode === 'light' ? 'dark' : 'light' }));
      },
      setSiderCollapsed: (siderCollapsed) => {
        set({ siderCollapsed });
      },
      setCalendarStep: (calendarStep) => {
        set({ calendarStep });
      },
    }),
    { name: 'adelante.preferences' },
  ),
);
