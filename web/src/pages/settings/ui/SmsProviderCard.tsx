import { ProCard, ProForm, ProFormText, type ProFormInstance } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Space, Spin, Typography } from 'antd';
import { useRef } from 'react';

import { errorMessage } from '@/shared/api';
import { QueryErrorAlert } from '@/shared/ui';

import {
  smsSettingsQueryOptions,
  useCheckSmsSettings,
  useUpdateSmsSettings,
} from '../api/settings.api';

/** Альфа-имя: до 11 символов (ограничение операторов). */
const SENDER_MAX = 11;

interface FormValues {
  apiKey?: string;
  sender?: string;
}

/**
 * «SMS (AlphaSMS)»: свой кабинет салона. Ключ с бекенда не приходит — только маска;
 * пустое поле ключа при сохранении оставляет текущий ключ.
 */
export function SmsProviderCard() {
  const { message, modal } = App.useApp();
  const formRef = useRef<ProFormInstance<FormValues>>(undefined);
  const { data, error, isPending, refetch } = useQuery(smsSettingsQueryOptions());
  const update = useUpdateSmsSettings();
  const check = useCheckSmsSettings();

  if (isPending) return <Spin />;
  if (error) return <QueryErrorAlert error={error} onRetry={() => void refetch()} />;

  const runCheck = async () => {
    const typed = String(formRef.current?.getFieldValue('apiKey') ?? '').trim();
    const apiKey = typed === '' ? undefined : typed;
    if (!apiKey && !data.apiKeySet) {
      message.warning('Вкажіть API-ключ AlphaSMS');
      return;
    }
    try {
      const { balance, currency } = await check.mutateAsync({ apiKey });
      message.success(`Ключ працює. Баланс AlphaSMS: ${Number(balance).toFixed(2)} ${currency}`);
    } catch (e) {
      message.error(errorMessage(e));
    }
  };

  const removeKey = () =>
    modal.confirm({
      title: 'Видалити API-ключ AlphaSMS?',
      content: 'SMS-нагадування салону перестануть надсилатися через ваш кабінет AlphaSMS.',
      okText: 'Видалити',
      okButtonProps: { danger: true },
      cancelText: 'Скасувати',
      onOk: async () => {
        try {
          await update.mutateAsync({ apiKey: null });
          message.success('API-ключ видалено');
        } catch (e) {
          message.error(errorMessage(e));
        }
      },
    });

  return (
    <ProCard variant="outlined" title="SMS (AlphaSMS)">
      <ProForm<FormValues>
        key={JSON.stringify(data)}
        formRef={formRef}
        layout="vertical"
        initialValues={{ sender: data.sender ?? '' }}
        submitter={{
          searchConfig: { submitText: 'Зберегти', resetText: 'Скасувати зміни' },
        }}
        onFinish={async (values) => {
          const body: { apiKey?: string; sender?: string | null } = {};
          const apiKey = values.apiKey?.trim();
          if (apiKey) body.apiKey = apiKey;
          const trimmed = values.sender?.trim() ?? '';
          const sender = trimmed === '' ? null : trimmed;
          if (sender !== (data.sender ?? null)) body.sender = sender;
          if (Object.keys(body).length === 0) {
            message.info('Змін немає');
            return true;
          }
          try {
            await update.mutateAsync(body);
            message.success('Налаштування SMS збережено');
            return true;
          } catch (e) {
            message.error(errorMessage(e));
            return false;
          }
        }}
      >
        <ProFormText.Password
          name="apiKey"
          label="API-ключ AlphaSMS"
          width="lg"
          placeholder={
            data.apiKeySet ? `Збережено ${data.apiKeyMask ?? ''}` : 'Ключ з кабінету AlphaSMS'
          }
          extra={
            data.apiKeySet
              ? 'Ключ збережено. Щоб замінити — введіть новий.'
              : 'Кабінет AlphaSMS → розділ API → ключ.'
          }
          fieldProps={{ autoComplete: 'new-password', maxLength: 128 }}
        />
        <ProFormText
          name="sender"
          label="Альфа-ім'я відправника"
          width="sm"
          placeholder={data.defaultSender}
          extra={`Має бути активоване у вашому кабінеті AlphaSMS. Порожньо — ${data.defaultSender}.`}
          fieldProps={{ maxLength: SENDER_MAX }}
        />
        <Space style={{ marginBottom: 24 }}>
          <Button onClick={() => void runCheck()} loading={check.isPending}>
            Перевірити ключ
          </Button>
          {data.apiKeySet && (
            <Button danger onClick={removeKey}>
              Видалити ключ
            </Button>
          )}
        </Space>
        <Typography.Paragraph type="secondary">
          З ключем SMS-нагадування клієнтам салону надсилаються з вашого рахунку AlphaSMS. Перевірка
          ключа лише запитує баланс — SMS не надсилається.
        </Typography.Paragraph>
      </ProForm>
    </ProCard>
  );
}
