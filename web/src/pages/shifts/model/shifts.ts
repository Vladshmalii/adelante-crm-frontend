import dayjs from 'dayjs';

import type { Schema } from '@/shared/api';
import { inSalonTz } from '@/shared/lib';
import { clock } from '@/widgets/shift-cell';

type Cell = Schema<'ShiftCellOut'>;

export const todayInSalon = () => inSalonTz(new Date()).format('YYYY-MM-DD');

/** Понедельник недели, в которую попадает день. */
export const mondayOf = (date: string) => {
  const d = dayjs(date);
  return d.subtract((d.day() + 6) % 7, 'day').format('YYYY-MM-DD');
};

/** Дни сетки (включительно) начиная с `from`. */
export function periodDays(from: string, weeks: number): string[] {
  const start = dayjs(from);
  return Array.from({ length: weeks * 7 }, (_, i) => start.add(i, 'day').format('YYYY-MM-DD'));
}

/** Текст ячейки: «09:00–18:00» у смены; у отметки и выходного — пусто (их рисует тег). */
export const shiftText = (cell: Pick<Cell, 'kind' | 'start' | 'end'>) =>
  cell.kind === 'shift' ? `${clock(cell.start)}–${clock(cell.end)}` : '';

/** Подсказка к смене: перерыв и комментарий. */
export function shiftHint(cell: Cell): string | null {
  const parts: string[] = [];
  if (cell.breakStart && cell.breakEnd)
    parts.push(`Перерва ${clock(cell.breakStart)}–${clock(cell.breakEnd)}`);
  if (cell.comment) parts.push(cell.comment);
  return parts.length ? parts.join('. ') : null;
}

// Форма ячейки смены живёт в виджете (её открывает и Розклад).
export {
  cellBody,
  cellValues,
  hoursOutside,
  isPast,
  shiftFieldErrors,
  toTime,
} from '@/widgets/shift-cell';
