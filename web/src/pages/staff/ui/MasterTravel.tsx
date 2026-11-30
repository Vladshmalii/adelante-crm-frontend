import { useQuery } from '@tanstack/react-query';
import { App, InputNumber, Space, Table, Typography } from 'antd';

import { errorMessage } from '@/shared/api';
import { useViewer } from '@/shared/auth';

import { masterTravelQueryOptions, useSaveMasterTravel } from '../api/network.api';

/**
 * Другие филиалы мастера и время на дорогу до них от этого салона. Пусто — действует настройка
 * пары филиалов («Налаштування → Філії»); своё время мастера меняет суперюзер.
 */
export function MasterTravel({ masterId }: { masterId: string }) {
  const { message } = App.useApp();
  const { viewer } = useViewer();
  const { data = [] } = useQuery(masterTravelQueryOptions(masterId));
  const save = useSaveMasterTravel(masterId);
  if (data.length === 0) return null;

  const change = (salonId: string, minutes: number | null) => {
    save.mutate([{ salonId, minutes }], {
      onSuccess: () => void message.success('Час на дорогу збережено'),
      onError: (e) => void message.error(errorMessage(e)),
    });
  };

  return (
    <div style={{ marginTop: 24 }}>
      <Typography.Title level={5}>Інші філії майстра</Typography.Title>
      <Table
        rowKey="salonId"
        size="small"
        pagination={false}
        dataSource={data}
        columns={[
          { title: 'Філія', dataIndex: 'salonName' },
          {
            title: 'Дорога, хв',
            render: (_, row) => (
              <Space>
                <InputNumber
                  aria-label={`Дорога до ${row.salonName}`}
                  min={0}
                  max={240}
                  step={5}
                  placeholder={String(row.salonMinutes)}
                  defaultValue={row.minutes ?? undefined}
                  disabled={!viewer.isSuperuser || save.isPending}
                  onBlur={(e) => {
                    const raw = e.target.value.trim();
                    const next = raw === '' ? null : Number(raw);
                    if (next !== row.minutes && (next === null || !Number.isNaN(next)))
                      change(row.salonId, next);
                  }}
                />
                <Typography.Text type="secondary">
                  {row.minutes === null ? `як для філій (${row.salonMinutes})` : 'своє'}
                </Typography.Text>
              </Space>
            ),
          },
        ]}
      />
    </div>
  );
}
