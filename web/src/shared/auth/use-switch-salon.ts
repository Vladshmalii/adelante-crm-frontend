import { useQueryClient } from '@tanstack/react-query';

import { useSessionStore } from '@/shared/session';

import { meQueryOptions } from './me.query';

/**
 * Переключить текущий салон: все данные, кроме профиля, принадлежат салону — сбрасываем
 * их и грузим заново; профиль тоже зависит от салона (должность, оклад в этом салоне).
 */
export function useSwitchSalon() {
  const queryClient = useQueryClient();
  const setSalonId = useSessionStore((s) => s.setSalonId);
  return (id: string) => {
    setSalonId(id);
    void queryClient.resetQueries({ predicate: (q) => q.queryKey[0] !== 'auth' });
    void queryClient.invalidateQueries({ queryKey: meQueryOptions.queryKey });
  };
}
