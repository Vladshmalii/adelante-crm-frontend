import { ProCard } from '@ant-design/pro-components';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Table, Tag, Typography } from 'antd';

import { api, type Schema, unwrap } from '@/shared/api';
import { formatMoney } from '@/shared/lib';
import { QueryErrorAlert } from '@/shared/ui';

type Row = Schema<'PayrollRowOut'>;
type Branch = Schema<'PayrollBranchOut'>;

interface Period {
  dateFrom: string;
  dateTo: string;
}

const percent = (v: string | number | null | undefined) =>
  v === null || v === undefined ? '—' : `${Number(v)}%`;

/**
 * «Зарплата майстрів» — только суперюзеру: мастера этого салона, по каждому — филиалы, где он
 * работает (виручка за послуги, % і до виплати), и итог (backend/docs/multi-branch-masters.md).
 */
export function PayrollReport({ period }: { period: Period }) {
  const { data, error, isPending, refetch } = useQuery({
    queryKey: ['reports', 'payroll', period],
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/reports/payroll', { params: { query: period }, signal }))
        .data,
    placeholderData: keepPreviousData,
  });

  return (
    <ProCard title="Зарплата майстрів по філіях" loading={isPending} variant="outlined">
      <QueryErrorAlert error={error} onRetry={() => void refetch()} />
      <Typography.Paragraph type="secondary">
        Виручка за послуги — за оплаченими чеками записів майстра в періоді (без товарів); відсоток
        — з профілю майстра в кожній філії.
      </Typography.Paragraph>
      <Table<Row>
        rowKey="masterId"
        size="small"
        pagination={false}
        dataSource={data ?? []}
        expandable={{
          rowExpandable: (row) => row.branches.length > 1,
          defaultExpandAllRows: true,
          expandedRowRender: (row) => (
            <Table<Branch>
              rowKey="salonId"
              size="small"
              pagination={false}
              dataSource={row.branches}
              columns={[
                {
                  title: 'Філія',
                  dataIndex: 'salonName',
                  render: (name: string, b) =>
                    b.available ? (
                      name
                    ) : (
                      <>
                        {name} <Tag color="warning">недоступна</Tag>
                      </>
                    ),
                },
                { title: 'Візитів', dataIndex: 'visits', align: 'right' },
                {
                  title: 'Виручка',
                  dataIndex: 'revenue',
                  align: 'right',
                  render: (v: string) => formatMoney(v),
                },
                {
                  title: 'Відсоток',
                  dataIndex: 'commissionPercent',
                  align: 'right',
                  render: percent,
                },
                {
                  title: 'До виплати',
                  dataIndex: 'payout',
                  align: 'right',
                  render: (v: string | null) => (v === null ? '—' : formatMoney(v)),
                },
              ]}
            />
          ),
        }}
        columns={[
          {
            title: 'Майстер',
            dataIndex: 'name',
            render: (name: string, row) => (
              <>
                {name}{' '}
                {row.branches.length > 1 && (
                  <Typography.Text type="secondary">({row.branches.length} філії)</Typography.Text>
                )}
              </>
            ),
          },
          { title: 'Візитів', dataIndex: 'visits', align: 'right' },
          {
            title: 'Виручка',
            dataIndex: 'revenue',
            align: 'right',
            render: (v: string) => formatMoney(v),
          },
          {
            title: 'До виплати',
            dataIndex: 'payout',
            align: 'right',
            render: (v: string | null) => (v === null ? '—' : <b>{formatMoney(v)}</b>),
          },
        ]}
      />
    </ProCard>
  );
}
