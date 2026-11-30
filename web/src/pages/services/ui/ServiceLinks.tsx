import { useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Select, Space, Typography } from 'antd';

import { api, errorMessage, unwrap } from '@/shared/api';
import { formatMoney } from '@/shared/lib';
import { useSessionStore } from '@/shared/session';

const linksKey = (serviceId: string) => ['services', 'links', serviceId] as const;

/**
 * «Та сама послуга в інших філіях»: если мастер работает в нескольких филиалах, клиент,
 * записываясь онлайн к нему, увидит свободное время и в другом филиале — со связанной услугой
 * и её ценой. Не больше одной услуги из каждого филиала; изменения сохраняются сразу.
 */
export function ServiceLinks({ serviceId }: { serviceId: string }) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const salonId = useSessionStore((s) => s.salonId);
  const branches = useQuery({
    queryKey: ['network', 'branches'],
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/network/branches', { signal })).data,
    staleTime: 5 * 60_000,
  });
  const others = (branches.data ?? []).filter((b) => b.id !== salonId);
  const links = useQuery({
    queryKey: linksKey(serviceId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/admin/v1/network/services/{service_id}/links', {
          params: { path: { service_id: serviceId } },
          signal,
        }),
      ).data,
    enabled: others.length > 0,
  });
  const services = useQueries({
    queries: others.map((b) => ({
      queryKey: ['network', 'branch-services', b.id],
      queryFn: async ({ signal }: { signal: AbortSignal }) =>
        unwrap(
          await api.GET('/api/admin/v1/network/branches/{branch_id}/services', {
            params: { path: { branch_id: b.id } },
            signal,
          }),
        ).data,
      staleTime: 60_000,
    })),
  });

  if (others.length === 0) return null;
  const current = links.data ?? [];

  const save = async (branchId: string, otherServiceId: string | undefined) => {
    const next = [
      ...current
        .filter((l) => l.salonId !== branchId)
        .map((l) => ({ salonId: l.salonId, serviceId: l.serviceId })),
      ...(otherServiceId ? [{ salonId: branchId, serviceId: otherServiceId }] : []),
    ];
    try {
      const saved = unwrap(
        await api.PUT('/api/admin/v1/network/services/{service_id}/links', {
          params: { path: { service_id: serviceId } },
          body: { links: next },
        }),
      ).data;
      queryClient.setQueryData(linksKey(serviceId), saved);
      message.success('Зв’язок послуг збережено');
    } catch (e) {
      message.error(errorMessage(e));
    }
  };

  return (
    <div style={{ marginTop: 8 }}>
      <Typography.Text strong>Та сама послуга в інших філіях</Typography.Text>
      <Typography.Paragraph type="secondary" style={{ marginBottom: 8 }}>
        Для онлайн-запису до майстра, який працює в кількох філіях: клієнт побачить вільний час і
        там.
      </Typography.Paragraph>
      <Space orientation="vertical" style={{ display: 'flex' }}>
        {others.map((b, i) => (
          <Space key={b.id} style={{ display: 'flex' }}>
            <Typography.Text style={{ width: 140, display: 'inline-block' }}>
              {b.name}
            </Typography.Text>
            <Select
              aria-label={`Послуга в ${b.name}`}
              allowClear
              showSearch={{ optionFilterProp: 'label' }}
              placeholder="Не пов’язано"
              style={{ width: 340 }}
              loading={(services[i]?.isPending ?? false) || links.isPending}
              value={current.find((l) => l.salonId === b.id)?.serviceId}
              onChange={(value?: string) => void save(b.id, value)}
              options={(services[i]?.data ?? []).map((s) => ({
                value: s.id,
                label: `${s.name} · ${formatMoney(s.price)} · ${s.durationMinutes} хв`,
              }))}
            />
          </Space>
        ))}
      </Space>
    </div>
  );
}
