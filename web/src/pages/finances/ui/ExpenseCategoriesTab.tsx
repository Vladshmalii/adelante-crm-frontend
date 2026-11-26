import { DeleteOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons';
import { type ProColumns, ProTable } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Input, Popconfirm, Space } from 'antd';
import { useState } from 'react';

import { errorMessage, type Schema } from '@/shared/api';
import { QueryErrorAlert } from '@/shared/ui';

import {
  useCreateExpenseCategory,
  useDeleteExpenseCategory,
  useRenameExpenseCategory,
} from '../api/finances.mutations';
import { expenseCategoriesQueryOptions } from '../api/finances.queries';

type Category = Schema<'ExpenseCategoryOut'>;

/**
 * Справочник категорий расходов. Переименование бекенд переносит и в проведённые расходы;
 * удалённая категория пропадает из списка, но в истории операций остаётся.
 */
export function ExpenseCategoriesTab() {
  const { message } = App.useApp();
  const { data, error, isFetching, refetch } = useQuery(expenseCategoriesQueryOptions());
  const create = useCreateExpenseCategory();
  const rename = useRenameExpenseCategory();
  const remove = useDeleteExpenseCategory();
  const [newName, setNewName] = useState('');
  const [editing, setEditing] = useState<{ id: string; name: string } | null>(null);

  const add = () => {
    const name = newName.trim();
    if (!name) return;
    create.mutate(name, {
      onSuccess: () => {
        setNewName('');
        void message.success('Категорію додано');
      },
      onError: (e) => void message.error(errorMessage(e)),
    });
  };

  const saveRename = () => {
    if (!editing) return;
    const name = editing.name.trim();
    if (!name) return;
    rename.mutate(
      { id: editing.id, name },
      {
        onSuccess: () => {
          setEditing(null);
          void message.success('Категорію перейменовано');
        },
        onError: (e) => void message.error(errorMessage(e)),
      },
    );
  };

  const columns: ProColumns<Category>[] = [
    {
      title: 'Назва',
      key: 'name',
      render: (_, c) =>
        editing?.id === c.id ? (
          <Space.Compact style={{ width: '100%', maxWidth: 560 }}>
            <Input
              autoFocus
              value={editing.name}
              maxLength={255}
              onChange={(e) => {
                setEditing({ id: c.id, name: e.target.value });
              }}
              onPressEnter={saveRename}
              onKeyDown={(e) => {
                if (e.key === 'Escape') setEditing(null);
              }}
            />
            <Button
              type="primary"
              loading={rename.isPending}
              disabled={!editing.name.trim()}
              onClick={saveRename}
            >
              Зберегти
            </Button>
            <Button
              onClick={() => {
                setEditing(null);
              }}
            >
              Скасувати
            </Button>
          </Space.Compact>
        ) : (
          c.name
        ),
    },
    {
      title: '',
      key: 'actions',
      width: 88,
      render: (_, c) => (
        <Space size={0}>
          <Button
            type="text"
            aria-label="Перейменувати"
            icon={<EditOutlined />}
            onClick={() => {
              setEditing({ id: c.id, name: c.name });
            }}
          />
          <Popconfirm
            title={`Видалити категорію «${c.name}»?`}
            description="Проведені витрати збережуть цю категорію."
            okText="Видалити"
            okButtonProps={{ danger: true }}
            cancelText="Скасувати"
            onConfirm={() =>
              remove.mutateAsync(c.id).then(
                () => void message.success('Категорію видалено'),
                (e: unknown) => void message.error(errorMessage(e)),
              )
            }
          >
            <Button type="text" danger aria-label="Видалити" icon={<DeleteOutlined />} />
          </Popconfirm>
        </Space>
      ),
    },
  ];

  return (
    <>
      <QueryErrorAlert error={error} onRetry={() => void refetch()} />
      <ProTable<Category>
        rowKey="id"
        headerTitle="Категорії витрат"
        columns={columns}
        dataSource={data}
        loading={isFetching}
        search={false}
        pagination={false}
        options={{ reload: () => void refetch(), density: true, setting: false }}
        toolBarRender={() => [
          <Space.Compact key="create" style={{ width: 360 }}>
            <Input
              placeholder="Нова категорія"
              value={newName}
              maxLength={255}
              onChange={(e) => {
                setNewName(e.target.value);
              }}
              onPressEnter={add}
            />
            <Button
              type="primary"
              icon={<PlusOutlined />}
              loading={create.isPending}
              disabled={!newName.trim()}
              onClick={add}
            >
              Додати
            </Button>
          </Space.Compact>,
        ]}
      />
    </>
  );
}
