import { useSuspenseQuery } from '@tanstack/react-query';
import { Select, Typography } from 'antd';

import { meQueryOptions, useSwitchSalon } from '@/shared/auth';
import { useSessionStore } from '@/shared/session';

/**
 * Текущий салон в шапке слева (вместо логотипа): выбор, если салонов несколько,
 * и просто название, если салон один.
 */
export function SalonSwitcher() {
  const { data: me } = useSuspenseQuery(meQueryOptions);
  const salonId = useSessionStore((s) => s.salonId);
  const switchSalon = useSwitchSalon();

  if (me.salons.length <= 1) {
    const name = me.salons[0]?.name ?? 'Adelante CRM';
    return (
      <Typography.Text strong ellipsis style={{ fontSize: 16, maxWidth: 240 }} title={name}>
        {name}
      </Typography.Text>
    );
  }
  return (
    <Select
      aria-label="Салон"
      style={{ minWidth: 200, maxWidth: 280 }}
      value={salonId}
      onChange={switchSalon}
      options={me.salons.map((s) => ({ value: s.id, label: s.name }))}
    />
  );
}
