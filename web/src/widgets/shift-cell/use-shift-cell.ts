import { useQueryClient } from '@tanstack/react-query';
import { App } from 'antd';
import { useState } from 'react';

import { errorMessage } from '@/shared/api';

import { shiftGridQueryOptions } from './api';
import type { OpenCell } from './ShiftCellModal';

/**
 * Окно смены сотрудника на день вне «Графіка роботи» (например, из колонки мастера в
 * Розкладі): грузит сетку смен на этот день и открывает ту же форму, что и в графике.
 */
export function useShiftCell() {
  const queryClient = useQueryClient();
  const { message } = App.useApp();
  const [open, setOpen] = useState<OpenCell | null>(null);

  const openFor = async (staffId: string, date: string) => {
    try {
      const grid = await queryClient.query(shiftGridQueryOptions(date, date));
      const row = grid.staff.find((r) => r.staffId === staffId);
      if (!row) {
        void message.warning('Співробітника немає в графіку роботи цього салону');
        return;
      }
      setOpen({
        row,
        cell: row.days.find((c) => c.date === date) ?? { date, kind: null, recordsCount: 0 },
        salon: grid.days.find((d) => d.date === date),
        salonConfigured: grid.salonScheduleConfigured,
      });
    } catch (error) {
      void message.error(errorMessage(error));
    }
  };

  return {
    open,
    openFor: (staffId: string, date: string) => void openFor(staffId, date),
    close: () => {
      setOpen(null);
    },
  };
}
