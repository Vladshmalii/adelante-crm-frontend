import { CheckCircleFilled } from '@ant-design/icons';
import { ProCard, ProForm, ProFormText } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { Alert, App, Button, Descriptions, Space, Spin, Typography, theme } from 'antd';

import { errorMessage } from '@/shared/api';
import { QueryErrorAlert } from '@/shared/ui';

import {
  telegramBotQueryOptions,
  useDeleteTelegramBot,
  useSaveTelegramBot,
} from '../api/settings.api';

interface FormValues {
  token?: string;
}

const SOURCE_LABELS = {
  crm: 'введено в CRM',
  env: 'зі змінної оточення сервера',
} as const;

/**
 * «Telegram-бот» (только суперюзер): токен единого бота сети. Токен с бекенда не
 * приходит — только маска; бот и воркер подхватывают новый токен в течение минуты.
 */
export function TelegramBotTab() {
  const { message, modal } = App.useApp();
  const { token: theme_ } = theme.useToken();
  const { data, error, isPending, refetch } = useQuery(telegramBotQueryOptions());
  const save = useSaveTelegramBot();
  const remove = useDeleteTelegramBot();

  if (isPending) return <Spin />;
  if (error) return <QueryErrorAlert error={error} onRetry={() => void refetch()} />;

  const removeToken = () =>
    modal.confirm({
      title: 'Видалити токен бота з CRM?',
      content:
        'Бот повернеться до токена зі змінної оточення сервера. Якщо його немає — бот і ' +
        'сповіщення в Telegram перестануть працювати.',
      okText: 'Видалити',
      okButtonProps: { danger: true },
      cancelText: 'Скасувати',
      onOk: async () => {
        try {
          await remove.mutateAsync();
          message.success('Токен видалено з CRM');
        } catch (e) {
          message.error(errorMessage(e));
        }
      },
    });

  return (
    <ProCard variant="outlined" title="Telegram-бот мережі">
      {data.configured ? (
        <Descriptions column={1} size="small" style={{ marginBottom: 24 }}>
          <Descriptions.Item label="Бот">
            <Space>
              <CheckCircleFilled style={{ color: theme_.colorSuccess }} />
              {data.url ? (
                <Typography.Link href={data.url} target="_blank" rel="noopener noreferrer">
                  @{data.username}
                </Typography.Link>
              ) : (
                'Telegram не прийняв токен'
              )}
            </Space>
          </Descriptions.Item>
          <Descriptions.Item label="Токен">
            {data.tokenMask} ({data.source ? SOURCE_LABELS[data.source] : ''})
          </Descriptions.Item>
        </Descriptions>
      ) : (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 24 }}
          title="Бот не налаштований"
          description="Сповіщення в Telegram не надсилаються, співробітники не можуть підключити Telegram."
        />
      )}

      <ProForm<FormValues>
        layout="vertical"
        submitter={{
          searchConfig: { submitText: 'Зберегти токен' },
          resetButtonProps: false,
        }}
        onFinish={async (values) => {
          const token = values.token?.trim() ?? '';
          try {
            const saved = await save.mutateAsync(token);
            message.success(`Токен збережено: бот @${saved.username ?? ''}`);
            return true;
          } catch (e) {
            message.error(errorMessage(e));
            return false;
          }
        }}
      >
        <ProFormText.Password
          name="token"
          label={data.configured ? 'Новий токен бота' : 'Токен бота'}
          width="lg"
          placeholder="123456789:AA…"
          extra="Токен видає @BotFather у Telegram (команда /newbot або /token). Перед збереженням CRM перевіряє його в Telegram."
          fieldProps={{ autoComplete: 'new-password', maxLength: 128 }}
          rules={[{ required: true, message: 'Вкажіть токен' }]}
        />
      </ProForm>

      {data.source === 'crm' && (
        <Button danger onClick={removeToken} style={{ marginTop: 8 }}>
          Видалити токен з CRM
        </Button>
      )}

      <Typography.Paragraph type="secondary" style={{ marginTop: 16, marginBottom: 0 }}>
        Бот один на всі салони мережі. Новий токен підхоплюється протягом хвилини, без перезапуску.
        Якщо змінити бота на іншого, прив'язки співробітників і клієнтів зберігаються, але кожен має
        відкрити нового бота й натиснути «Старт» — інакше Telegram не дозволить йому писати.
      </Typography.Paragraph>
    </ProCard>
  );
}
