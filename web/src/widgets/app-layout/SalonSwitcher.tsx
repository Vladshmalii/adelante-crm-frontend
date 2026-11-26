import { useQueryClient, useSuspenseQuery } from '@tanstack/react-query';
import { Select, Typography } from 'antd';

import { meQueryOptions } from '@/shared/auth';
import { useSessionStore } from '@/shared/session';

/**
 * Текущий салон в шапке слева (вместо логотипа): выбор, если салонов несколько,
 * и просто название, если салон один.
 */
export function SalonSwitcher() {
  const queryClient = useQueryClient();
  const { data: me } = useSuspenseQuery(meQueryOptions);
  const salonId = useSessionStore((s) => s.salonId);
  const setSalonId = useSessionStore((s) => s.setSalonId);

  const switchSalon = (id: string) => {
    setSalonId(id);
    // Все данные, кроме профиля, принадлежат салону — сбрасываем и грузим заново.
    void queryClient.resetQueries({ predicate: (q) => q.queryKey[0] !== 'auth' });
    // Профиль тоже зависит от салона (должность, оклад в этом салоне).
    void queryClient.invalidateQueries({ queryKey: meQueryOptions.queryKey });
  };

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
