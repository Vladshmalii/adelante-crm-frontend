import { useNavigate } from '@tanstack/react-router';

import { useSwitchSalon } from '@/shared/auth';

import { dayOf } from '../model/time';

/** Перейти в другой филиал и открыть там запись (переключение салона в шапке). */
export function useOpenInBranch() {
  const switchSalon = useSwitchSalon();
  const navigate = useNavigate();
  return (salonId: string, recordId: string, startAt: string) => {
    switchSalon(salonId);
    void navigate({
      to: '/calendar',
      search: { view: 'day', date: dayOf(startAt), recordId, step: 30, staff: 'all' },
    });
  };
}
