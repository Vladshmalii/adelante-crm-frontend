import { useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Drawer, Popconfirm, Space, Table, Tag, Typography } from 'antd';
import { useState } from 'react';

import { errorMessage } from '@/shared/api';
import { formatDate, formatDateTime } from '@/shared/lib';
import { QueryErrorAlert } from '@/shared/ui';

import { type ImportBatch, importKeys, type ImportKind, importsQueryOptions } from './api';

interface ImportHistoryDrawerProps {
  kind: ImportKind;
  open: boolean;
  onClose: () => void;
  /** Откат пакета; без него кнопки «Відкотити» нет (каталог услуг не откатывается). */
  onRollback?: (batchId: string) => Promise<unknown>;
  /** Подписи счётчиков из stats: { movements: 'Операцій' }; неизвестные ключи — как есть. */
  statLabels?: Record<string, string>;
}

/** История импортов из Altegio (backend/docs/altegio-import-base.md, раздел 5). */
export function ImportHistoryDrawer({
  kind,
  open,
  onClose,
  onRollback,
  statLabels = {},
}: ImportHistoryDrawerProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const [rollingBack, setRollingBack] = useState<string | null>(null);
  const { data, error, isFetching, refetch } = useQuery({
    ...importsQueryOptions(kind, page),
    enabled: open,
  });

  const rollback = async (batch: ImportBatch) => {
    if (!onRollback) return;
    setRollingBack(batch.id);
    try {
      await onRollback(batch.id);
      void message.success('Імпорт відкочено');
      await queryClient.invalidateQueries({ queryKey: importKeys.all });
    } catch (e) {
      void message.error(errorMessage(e));
    } finally {
      setRollingBack(null);
    }
  };

  return (
    <Drawer
      open={open}
      onClose={() => {
        setPage(1);
        onClose();
      }}
      size="large"
      destroyOnHidden
      title="Історія імпортів"
    >
      <QueryErrorAlert error={error} onRetry={() => void refetch()} />
      <Table<ImportBatch>
        rowKey="id"
        size="small"
        loading={isFetching}
        dataSource={data?.data}
        locale={{ emptyText: 'Імпортів ще не було' }}
        pagination={{
          current: page,
          pageSize: 20,
          total: data?.meta?.total,
          showSizeChanger: false,
          onChange: setPage,
        }}
        expandable={{
          rowExpandable: (b) => b.errors.length > 0,
          expandedRowRender: (b) => (
            <ul style={{ margin: 0, maxHeight: 240, overflow: 'auto' }}>
              {b.errors.map((e, i) => (
                <li key={i}>{e}</li>
              ))}
            </ul>
          ),
        }}
        columns={[
          {
            title: 'Дата',
            key: 'date',
            render: (_, b) => (
              <Space orientation="vertical" size={0}>
                {formatDateTime(b.createdAt)}
                <Typography.Text type="secondary">{b.author.name}</Typography.Text>
              </Space>
            ),
          },
          {
            title: 'Файл',
            key: 'file',
            render: (_, b) => (
              <Space orientation="vertical" size={0}>
                <Typography.Text ellipsis style={{ maxWidth: 220 }} title={b.fileName}>
                  {b.fileName}
                </Typography.Text>
                {b.periodFrom && b.periodTo && (
                  <Typography.Text type="secondary">
                    {formatDate(b.periodFrom)} – {formatDate(b.periodTo)}
                  </Typography.Text>
                )}
              </Space>
            ),
          },
          {
            title: 'Результат',
            key: 'stats',
            render: (_, b) => (
              <Space size={[0, 4]} wrap>
                {Object.entries(b.stats).map(([key, value]) => (
                  <Tag key={key}>
                    {statLabels[key] ?? key}: {String(value)}
                  </Tag>
                ))}
                {b.errors.length > 0 && <Tag color="orange">Помилок: {b.errors.length}</Tag>}
              </Space>
            ),
          },
          {
            title: '',
            key: 'status',
            align: 'right',
            render: (_, b) =>
              b.status === 'rolled_back' ? (
                <Tag
                  title={
                    b.rolledBackAt
                      ? `${formatDateTime(b.rolledBackAt)} · ${b.rolledBackBy?.name ?? ''}`
                      : undefined
                  }
                >
                  Відкочено
                </Tag>
              ) : (
                onRollback && (
                  <Popconfirm
                    title="Відкотити імпорт?"
                    description="Усе, що створив цей імпорт, буде видалено."
                    okText="Відкотити"
                    okButtonProps={{ danger: true }}
                    onConfirm={() => rollback(b)}
                  >
                    <Button size="small" danger loading={rollingBack === b.id}>
                      Відкотити
                    </Button>
                  </Popconfirm>
                )
              ),
          },
        ]}
      />
    </Drawer>
  );
}
