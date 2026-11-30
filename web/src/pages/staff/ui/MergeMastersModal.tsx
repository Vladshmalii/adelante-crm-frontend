import { useQuery } from '@tanstack/react-query';
import { Alert, App, Modal, Select, Typography } from 'antd';
import { useState } from 'react';

import { errorMessage, type Schema } from '@/shared/api';
import { formatPhone } from '@/shared/lib';

import { masterCandidatesQueryOptions, useMergeMasters } from '../api/network.api';
import { staffFullName } from '../model/labels';

interface MergeMastersModalProps {
  /** Профиль, который остаётся (в него переносится всё). */
  target: Schema<'StaffOut'> | null;
  onClose: () => void;
}

/**
 * Склейка профилей (суперюзер): после импорта из Altegio у мастера, который работает в двух
 * филиалах, два профиля. Записи, смены, услуги и отзывы второго профиля переходят в этот,
 * второй профиль исчезает. Нельзя склеить профили, которые оба работают в одном салоне.
 */
export function MergeMastersModal({ target, onClose }: MergeMastersModalProps) {
  const { message, modal } = App.useApp();
  const [sourceId, setSourceId] = useState<string>();
  const candidates = useQuery({ ...masterCandidatesQueryOptions(), enabled: !!target });
  const merge = useMergeMasters();
  const source = candidates.data?.find((c) => c.id === sourceId);

  const submit = () => {
    if (!target || !source) return;
    modal.confirm({
      title: 'Об’єднати профілі?',
      content: `Усе з профілю «${source.name}» (${source.salons.join(', ')}) перейде до «${staffFullName(target)}». Скасувати це не можна.`,
      okText: 'Об’єднати',
      okButtonProps: { danger: true },
      cancelText: 'Скасувати',
      onOk: () =>
        merge.mutateAsync({ sourceId: source.id, targetId: target.id }).then(
          (result) => {
            void message.success(`Профілі об’єднано, перенесено записів: ${result.records}`);
            setSourceId(undefined);
            onClose();
          },
          (e: unknown) => void message.error(errorMessage(e)),
        ),
    });
  };

  return (
    <Modal
      open={!!target}
      title={target ? `Об’єднати з профілем: ${staffFullName(target)}` : ''}
      okText="Далі"
      cancelText="Скасувати"
      okButtonProps={{ disabled: !source, loading: merge.isPending }}
      onOk={submit}
      onCancel={onClose}
      destroyOnHidden
    >
      <Typography.Paragraph type="secondary">
        Якщо це та сама людина, що й профіль в іншій філії (наприклад, після імпорту з Altegio),
        оберіть той профіль: його записи, зміни, послуги й відгуки перейдуть сюди.
      </Typography.Paragraph>
      {candidates.error && <Alert type="error" title={errorMessage(candidates.error)} />}
      <Select
        aria-label="Профіль в іншій філії"
        showSearch={{ optionFilterProp: 'label' }}
        placeholder="Профіль в іншій філії"
        loading={candidates.isPending}
        style={{ width: '100%' }}
        value={sourceId}
        onChange={setSourceId}
        notFoundContent="Немає майстрів інших філій"
        options={(candidates.data ?? []).map((c) => ({
          value: c.id,
          label: [c.name, formatPhone(c.phone), c.salons.join(', ')].filter(Boolean).join(' · '),
        }))}
      />
    </Modal>
  );
}
