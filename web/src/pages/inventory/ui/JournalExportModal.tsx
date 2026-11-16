import { App, Modal, Space, Typography } from 'antd';
import { useState } from 'react';

import { errorMessage } from '@/shared/api';
import { currentMonth } from '@/shared/lib';
import { DateRangeFilter } from '@/shared/ui';

import { useExportJournal } from '../api/inventory.mutations';

interface JournalExportModalProps {
  open: boolean;
  onClose: () => void;
}

/** Экспорт журнала складских операций в формате Altegio (.xlsx) за период. */
export function JournalExportModal({ open, onClose }: JournalExportModalProps) {
  const { message } = App.useApp();
  const exportJournal = useExportJournal();
  const [range, setRange] = useState<[string, string] | null>(currentMonth);

  return (
    <Modal
      title="Експорт журналу складу (Altegio)"
      open={open}
      width={440}
      destroyOnHidden
      onCancel={onClose}
      okText="Завантажити"
      cancelText="Скасувати"
      okButtonProps={{ disabled: !range, loading: exportJournal.isPending }}
      onOk={() => {
        if (!range) return;
        exportJournal.mutate(
          { from: range[0], to: range[1] },
          { onSuccess: onClose, onError: (e) => void message.error(errorMessage(e)) },
        );
      }}
      afterOpenChange={(visible) => {
        if (visible) setRange(currentMonth());
      }}
    >
      <Space orientation="vertical" style={{ width: '100%' }}>
        <Typography.Text type="secondary">
          Усі рухи складу за період, включно з імпортованими, — у колонках «Складських операцій»
          Altegio.
        </Typography.Text>
        <DateRangeFilter
          from={range?.[0]}
          to={range?.[1]}
          allowClear={false}
          onChange={(from, to) => {
            setRange(from && to ? [from, to] : null);
          }}
        />
      </Space>
    </Modal>
  );
}
