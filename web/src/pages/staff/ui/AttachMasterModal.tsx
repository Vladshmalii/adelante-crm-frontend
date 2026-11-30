import { useQuery } from '@tanstack/react-query';
import { Alert, App, Modal, Select, Typography } from 'antd';
import { useState } from 'react';

import { errorMessage } from '@/shared/api';
import { formatPhone } from '@/shared/lib';

import { masterCandidatesQueryOptions, useAttachMaster } from '../api/network.api';

interface AttachMasterModalProps {
  open: boolean;
  onClose: () => void;
}

/**
 * «Майстер з іншої філії»: мастер уже работает в другом салоне сети и начинает работать и
 * здесь. Профиль один — занятость в одном филиале закрывает время в другом (с дорогой).
 */
export function AttachMasterModal({ open, onClose }: AttachMasterModalProps) {
  const { message } = App.useApp();
  const [masterId, setMasterId] = useState<string>();
  const candidates = useQuery({ ...masterCandidatesQueryOptions(), enabled: open });
  const attach = useAttachMaster();

  const submit = async () => {
    if (!masterId) return;
    try {
      await attach.mutateAsync({ id: masterId, body: {} });
      message.success('Майстра додано до салону');
      setMasterId(undefined);
      onClose();
    } catch (e) {
      message.error(errorMessage(e));
    }
  };

  return (
    <Modal
      open={open}
      title="Майстер з іншої філії"
      okText="Додати"
      cancelText="Скасувати"
      okButtonProps={{ disabled: !masterId, loading: attach.isPending }}
      onOk={() => void submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      <Typography.Paragraph type="secondary">
        Майстер працюватиме в обох філіях з одним розкладом зайнятості: запис в одній філії
        автоматично закриває його час в іншій (з урахуванням дороги). Посада, спеціалізації й
        комісія — як в іншій філії, їх можна змінити потім.
      </Typography.Paragraph>
      {candidates.error && <Alert type="error" title={errorMessage(candidates.error)} />}
      <Select
        aria-label="Майстер"
        showSearch={{ optionFilterProp: 'label' }}
        placeholder="Оберіть майстра"
        loading={candidates.isPending}
        style={{ width: '100%' }}
        value={masterId}
        onChange={setMasterId}
        notFoundContent="Немає майстрів інших філій"
        options={(candidates.data ?? []).map((c) => ({
          value: c.id,
          label: [c.name, formatPhone(c.phone), c.salons.join(', ')].filter(Boolean).join(' · '),
        }))}
      />
    </Modal>
  );
}
