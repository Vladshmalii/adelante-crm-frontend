import { useQuery } from '@tanstack/react-query';
import { Table, Tag, Typography } from 'antd';

import type { Schema } from '@/shared/api';
import { formatDateTime, formatMoney } from '@/shared/lib';
import { QueryErrorAlert } from '@/shared/ui';

import { operationHistoryQueryOptions } from '../api/finances.queries';
import { historyActionLabels, operationTypeLabels } from '../model/labels';

type Step = Schema<'OperationHistoryItem'>;

/** Поле изменилось на этом шаге — выделяем жирным. */
const changed = (s: Step, ...keys: string[]) => keys.some((k) => s.changes && k in s.changes);

const register = (s: Step) =>
  s.targetCashRegister
    ? `${s.cashRegister ?? '—'} → ${s.targetCashRegister}`
    : (s.cashRegister ?? '—');

/** История операции: каждый шаг — какой операция стала после него. */
export function OperationHistory({ operationId }: { operationId: string }) {
  const { data, error, isFetching, refetch } = useQuery(operationHistoryQueryOptions(operationId));

  return (
    <>
      <Typography.Title level={5} style={{ marginTop: 0 }}>
        Історія змін
      </Typography.Title>
      <QueryErrorAlert error={error} onRetry={() => void refetch()} />
      <Table<Step>
        rowKey="id"
        size="small"
        pagination={false}
        loading={isFetching}
        dataSource={data}
        scroll={{ x: 'max-content', y: 420 }}
        locale={{ emptyText: 'Змін ще немає' }}
        columns={[
          {
            title: 'Коли',
            key: 'at',
            render: (_, s) => (
              <>
                <div>{formatDateTime(s.at)}</div>
                <Tag color={historyActionLabels[s.action].color} style={{ marginInlineEnd: 0 }}>
                  {historyActionLabels[s.action].text}
                </Tag>
              </>
            ),
          },
          { title: 'Хто', key: 'author', render: (_, s) => s.author.name ?? '—' },
          {
            title: 'Тип',
            key: 'type',
            render: (_, s) => (
              <Tag color={operationTypeLabels[s.type].color}>
                {operationTypeLabels[s.type].text}
              </Tag>
            ),
          },
          {
            title: 'Каса',
            key: 'register',
            render: (_, s) => (
              <Typography.Text strong={changed(s, 'cashRegister', 'targetCashRegister')}>
                {register(s)}
              </Typography.Text>
            ),
          },
          {
            title: 'Сума',
            key: 'amount',
            align: 'right',
            render: (_, s) => (
              <Typography.Text strong={changed(s, 'amount')}>
                {formatMoney(s.amount)}
              </Typography.Text>
            ),
          },
        ]}
      />
    </>
  );
}
