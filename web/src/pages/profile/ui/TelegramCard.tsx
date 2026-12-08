import { CheckCircleFilled, SendOutlined } from '@ant-design/icons';
import { ProCard } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { Alert, App, Button, Space, Typography, theme } from 'antd';
import { useEffect, useRef, useState } from 'react';

import { errorMessage, type Schema } from '@/shared/api';
import { meQueryOptions } from '@/shared/auth';
import { formatPhone } from '@/shared/lib';

import { useTelegramLink, useUnlinkTelegram } from '../api/profile.mutations';

/** Пока ссылка открыта — опрашиваем /me, чтобы показать «підключено» сразу после «Старт». */
const POLL_MS = 3000;

/**
 * Telegram в профиле: одноразовая ссылка в бот (номер телефона не важен), отвязка.
 * Старый способ — «Поділитися контактом» в боте по номеру из профиля — тоже работает.
 */
export function TelegramCard({ me }: { me: Schema<'MeOut'> }) {
  const { message, modal } = App.useApp();
  const { token } = theme.useToken();
  const link = useTelegramLink();
  const unlink = useUnlinkTelegram();
  // relink — ссылка для другого аккаунта, когда Telegram уже подключён
  const [pending, setPending] = useState<{ url: string; until: number; relink: boolean } | null>(
    null,
  );

  const waiting = pending !== null && !me.telegramLinked;
  useQuery({ ...meQueryOptions, refetchInterval: waiting ? POLL_MS : false, enabled: waiting });

  const wasLinked = useRef(me.telegramLinked);
  useEffect(() => {
    if (!wasLinked.current && me.telegramLinked) message.success('Telegram підключено');
    wasLinked.current = me.telegramLinked;
  }, [me.telegramLinked, message]);

  useEffect(() => {
    if (!pending) return;
    const timer = setTimeout(() => {
      setPending(null);
    }, pending.until - Date.now());
    return () => {
      clearTimeout(timer);
    };
  }, [pending]);

  const createLink = async () => {
    try {
      const { url, expiresInSeconds } = await link.mutateAsync();
      setPending({
        url,
        until: Date.now() + expiresInSeconds * 1000,
        relink: me.telegramLinked,
      });
    } catch (e) {
      message.error(errorMessage(e));
    }
  };

  const confirmUnlink = () =>
    modal.confirm({
      title: "Відв'язати Telegram?",
      content: 'Сповіщення про записи перестануть надходити в бот.',
      okText: "Відв'язати",
      okButtonProps: { danger: true },
      cancelText: 'Скасувати',
      onOk: async () => {
        try {
          await unlink.mutateAsync();
          message.success("Telegram відв'язано");
        } catch (e) {
          message.error(errorMessage(e));
        }
      },
    });

  return (
    <ProCard title="Telegram" variant="outlined" style={{ marginTop: 16 }}>
      {me.telegramLinked ? (
        <Space orientation="vertical">
          <Space>
            <CheckCircleFilled style={{ color: token.colorSuccess }} />
            Telegram підключено — сповіщення про записи приходять у бот.
          </Space>
          <Space>
            <Button onClick={() => void createLink()} loading={link.isPending}>
              Підключити інший акаунт
            </Button>
            <Button danger onClick={confirmUnlink}>
              Відв'язати
            </Button>
          </Space>
          {pending?.relink && <PendingLink url={pending.url} />}
        </Space>
      ) : (
        <Alert
          type="info"
          showIcon
          title="Telegram не підключено"
          description={
            pending ? (
              <PendingLink url={pending.url} />
            ) : (
              <>
                Натисніть «Підключити Telegram», відкрийте бот за посиланням і натисніть «Старт».
                Або надішліть боту свій контакт — тоді номер у Telegram має збігатися з телефоном у
                профілі{me.phone ? ` (${formatPhone(me.phone)})` : ''}.
              </>
            )
          }
          action={
            !pending && (
              <Button
                type="primary"
                icon={<SendOutlined />}
                loading={link.isPending}
                onClick={() => void createLink()}
              >
                Підключити Telegram
              </Button>
            )
          }
        />
      )}
    </ProCard>
  );
}

function PendingLink({ url }: { url: string }) {
  return (
    <Space orientation="vertical">
      <Typography.Text>
        Відкрийте бот і натисніть «Старт». Посилання одноразове і діє 10 хвилин.
      </Typography.Text>
      <Button
        type="primary"
        icon={<SendOutlined />}
        href={url}
        target="_blank"
        rel="noopener noreferrer"
      >
        Відкрити бот
      </Button>
    </Space>
  );
}
