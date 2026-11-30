import { ProCard } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Empty, InputNumber, Space, Spin, Table, Tag, Typography } from 'antd';
import { useState } from 'react';

import { errorMessage } from '@/shared/api';
import { useViewer } from '@/shared/auth';
import { QueryErrorAlert } from '@/shared/ui';

import { travelTimesQueryOptions, useSaveTravelTimes } from '../api/settings.api';

/**
 * «Філії»: сколько минут мастеру нужно на дорогу между этим салоном и другими. Запись мастера
 * в одном филиале закрывает его время в другом с этим запасом до и после. Меняет суперюзер;
 * своё время для конкретного мастера — в его профиле.
 */
export function BranchesTab() {
  const { message } = App.useApp();
  const { viewer } = useViewer();
  const { data, error, isPending, refetch } = useQuery(travelTimesQueryOptions());
  const save = useSaveTravelTimes();
  const [draft, setDraft] = useState<Record<string, number | null>>({});

  if (isPending) return <Spin />;
  if (error) return <QueryErrorAlert error={error} onRetry={() => void refetch()} />;
  const editable = viewer.isSuperuser;
  const changed = Object.keys(draft).length > 0;

  const submit = async () => {
    try {
      await save.mutateAsync(
        Object.entries(draft).map(([salonId, minutes]) => ({ salonId, minutes })),
      );
      setDraft({});
      message.success('Час на дорогу збережено');
    } catch (e) {
      message.error(errorMessage(e));
    }
  };

  return (
    <ProCard variant="outlined">
      <Typography.Paragraph type="secondary">
        Якщо майстер працює в кількох філіях, запис в одній філії закриває його час в іншій — із
        запасом на дорогу до і після запису. Записи в одній філії стоять впритул, без дороги.
      </Typography.Paragraph>
      {data.length === 0 ? (
        <Empty description="Інших філій немає" />
      ) : (
        <>
          <Table
            rowKey="salonId"
            pagination={false}
            dataSource={data}
            style={{ maxWidth: 560 }}
            columns={[
              { title: 'Філія', dataIndex: 'salonName' },
              {
                title: 'Дорога, хв',
                width: 220,
                render: (_, row) => {
                  const value = row.salonId in draft ? draft[row.salonId] : row.minutes;
                  return (
                    <Space>
                      <InputNumber
                        aria-label={`Дорога до ${row.salonName}`}
                        min={0}
                        max={240}
                        step={5}
                        value={value}
                        disabled={!editable}
                        onChange={(v) => {
                          setDraft((d) => ({ ...d, [row.salonId]: v }));
                        }}
                      />
                      {row.isDefault && !(row.salonId in draft) && <Tag>за замовчуванням</Tag>}
                    </Space>
                  );
                },
              },
            ]}
          />
          {editable && (
            <Space style={{ marginTop: 16 }}>
              <Button
                type="primary"
                disabled={!changed}
                loading={save.isPending}
                onClick={() => void submit()}
              >
                Зберегти
              </Button>
              <Button
                disabled={!changed}
                onClick={() => {
                  setDraft({});
                }}
              >
                Скасувати зміни
              </Button>
            </Space>
          )}
        </>
      )}
    </ProCard>
  );
}
