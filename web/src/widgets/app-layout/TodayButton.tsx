import { CalendarOutlined } from '@ant-design/icons';
import { useLocation, useNavigate } from '@tanstack/react-router';
import { Button } from 'antd';

import { canAccess, useViewer } from '@/shared/auth';

/**
 * «Сьогодні» в шапке: из любого раздела — Розклад на сегодняшний день. Шаг сетки —
 * последний выбранный; фильтры мастеров сохраняются, если уже в Розкладе.
 */
export function TodayButton({ compact = false }: { compact?: boolean }) {
  const { viewer } = useViewer();
  const navigate = useNavigate();
  const location = useLocation();
  if (!canAccess(viewer, 'calendar')) return null;
  return (
    <Button
      icon={<CalendarOutlined />}
      aria-label="Сьогодні"
      onClick={() => {
        const prev =
          location.pathname === '/calendar'
            ? (location.search as { staff?: 'all' | 'working'; hide?: string[] })
            : {};
        void navigate({
          to: '/calendar',
          search: { view: 'day', staff: prev.staff, hide: prev.hide },
        });
      }}
    >
      {compact ? null : 'Сьогодні'}
    </Button>
  );
}
