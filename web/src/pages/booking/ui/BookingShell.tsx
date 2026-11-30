import { CheckOutlined } from '@ant-design/icons';
import { Link } from '@tanstack/react-router';
import {
  App as AntApp,
  ConfigProvider,
  Grid,
  Progress,
  Steps,
  theme,
  type ThemeConfig,
  Typography,
} from 'antd';
import { type CSSProperties, type ReactNode, useEffect, useMemo } from 'react';

import type { ThemeMode } from '@/shared/preferences';
import { getTheme, logoFor } from '@/shared/theme';

import { BookingThemeContext, useBookingTheme, useSystemTheme } from './booking-theme';

/** Фон страницы и `color-scheme` под тему сайта записи (их задаёт браузер, не antd). */
function PageColors({ mode }: { mode: ThemeMode }) {
  const { token } = theme.useToken();
  useEffect(() => {
    const root = document.documentElement;
    const before = {
      scheme: root.style.colorScheme,
      rootBg: root.style.backgroundColor,
      bodyBg: document.body.style.backgroundColor,
      color: document.body.style.color,
    };
    root.style.colorScheme = mode;
    root.style.backgroundColor = token.colorBgLayout;
    document.body.style.backgroundColor = token.colorBgLayout;
    document.body.style.color = token.colorText;
    return () => {
      root.style.colorScheme = before.scheme;
      root.style.backgroundColor = before.rootBg;
      document.body.style.backgroundColor = before.bodyBg;
      document.body.style.color = before.color;
    };
  }, [mode, token.colorBgLayout, token.colorText]);
  return null;
}

/** Шапка как в CRM: логотип и название сети слева, «Усі салони» справа. */
function TopBar({ back }: { back?: boolean }) {
  const { token } = theme.useToken();
  const mode = useBookingTheme();
  return (
    <div
      style={{
        position: 'sticky',
        top: 0,
        zIndex: 10,
        background: token.colorBgContainer,
        borderBottom: `1px solid ${token.colorBorderSecondary}`,
      }}
    >
      <div
        style={{
          maxWidth: 760,
          margin: '0 auto',
          padding: '0 16px',
          height: 56,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 12,
        }}
      >
        <Link to="/booking" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <img src={logoFor(mode)} alt="" width={28} height={28} />
          <Typography.Text strong style={{ fontSize: 16 }}>
            Adelante
          </Typography.Text>
        </Link>
        {back && (
          <Link to="/booking" style={{ color: token.colorPrimaryText }}>
            Усі салони
          </Link>
        )}
      </div>
    </div>
  );
}

/**
 * Оболочка сайта записи в стиле CRM: та же тема antd (цвета, кнопки, карточки), светлая или
 * тёмная по системной теме устройства. Узкая колонка — удобно на телефоне.
 */
export function BookingShell({
  children,
  backToSalons,
}: {
  children: ReactNode;
  /** Ссылка «Усі салони» в шапке (на странице конкретного салона). */
  backToSalons?: boolean;
}) {
  const mode = useSystemTheme();
  const config = useMemo<ThemeConfig>(() => getTheme(mode), [mode]);
  return (
    <ConfigProvider theme={config}>
      <BookingThemeContext value={mode}>
        {/* Сообщения и диалоги — в теме сайта записи, а не админки */}
        <AntApp>
          <PageColors mode={mode} />
          <TopBar back={backToSalons} />
          <div style={{ maxWidth: 760, margin: '0 auto', padding: '16px 12px 32px' }}>
            {children}
            <Typography.Paragraph
              type="secondary"
              style={{ textAlign: 'center', fontSize: 12, marginTop: 24, marginBottom: 0 }}
            >
              © {new Date().getFullYear()} Adelante CRM
            </Typography.Paragraph>
          </div>
        </AntApp>
      </BookingThemeContext>
    </ConfigProvider>
  );
}

/** Карточка как в CRM: фон контейнера, тонкая рамка, без тяжёлой тени. */
export function BookingCard({ children, style }: { children: ReactNode; style?: CSSProperties }) {
  const { token } = theme.useToken();
  return (
    <div
      style={{
        background: token.colorBgContainer,
        borderRadius: token.borderRadiusLG,
        border: `1px solid ${token.colorBorderSecondary}`,
        padding: 'clamp(16px, 4vw, 24px)',
        ...style,
      }}
    >
      {children}
    </div>
  );
}

interface StepsBarProps {
  steps: { key: string; label: string; icon: ReactNode }[];
  current: number;
}

/**
 * Прогресс записи: на широком экране — шаги antd, на телефоне — «Крок 2 з 5 · Майстер» и
 * тонкая полоска (подписи пяти шагов в ширину телефона не помещаются).
 */
export function StepsBar({ steps, current }: StepsBarProps) {
  const screens = Grid.useBreakpoint();
  const { token } = theme.useToken();
  if (!screens.md) {
    return (
      <div style={{ margin: '4px 0 12px' }}>
        <Typography.Text type="secondary" style={{ fontSize: token.fontSizeSM }}>
          Крок {current + 1} з {steps.length} ·{' '}
          <Typography.Text strong style={{ fontSize: token.fontSizeSM }}>
            {steps[current]?.label}
          </Typography.Text>
        </Typography.Text>
        <Progress
          percent={((current + 1) / steps.length) * 100}
          showInfo={false}
          size="small"
          strokeColor={token.colorPrimary}
          style={{ margin: 0 }}
        />
      </div>
    );
  }
  return (
    <Steps
      size="small"
      current={current}
      style={{ margin: '8px 0 16px' }}
      items={steps.map((s, i) => ({
        title: s.label,
        icon: i < current ? <CheckOutlined /> : s.icon,
      }))}
    />
  );
}

interface ChoiceCardProps {
  selected?: boolean;
  onClick: () => void;
  children: ReactNode;
  extra?: ReactNode;
  disabled?: boolean;
}

/** Карточка выбора (салон, услуга, мастер): рамка основного цвета и галочка у выбранной. */
export function ChoiceCard({ selected, onClick, children, extra, disabled }: ChoiceCardProps) {
  const { token } = theme.useToken();
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      style={{
        width: '100%',
        minHeight: 56,
        display: 'flex',
        alignItems: 'center',
        gap: 12,
        padding: '12px 14px',
        textAlign: 'left',
        font: 'inherit',
        cursor: disabled ? 'not-allowed' : 'pointer',
        borderRadius: token.borderRadiusLG,
        border: `1px solid ${selected ? token.colorPrimary : token.colorBorderSecondary}`,
        background: selected ? token.colorPrimaryBg : token.colorBgContainer,
        color: token.colorText,
        transition: 'border-color .15s, background .15s',
        opacity: disabled ? 0.5 : 1,
      }}
    >
      <div style={{ flex: 1, minWidth: 0 }}>{children}</div>
      {extra}
      {selected && (
        <span
          style={{
            width: 22,
            height: 22,
            borderRadius: '50%',
            background: token.colorPrimary,
            color: '#ffffff',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: 12,
            flex: 'none',
          }}
        >
          <CheckOutlined />
        </span>
      )}
    </button>
  );
}

/** Заголовок шага. */
export function StepTitle({ title, subtitle }: { title: string; subtitle?: ReactNode }) {
  return (
    <div style={{ marginBottom: 16 }}>
      <Typography.Title level={5} style={{ margin: 0, fontSize: 18 }}>
        {title}
      </Typography.Title>
      {subtitle && (
        <Typography.Text type="secondary" style={{ display: 'block', marginTop: 2 }}>
          {subtitle}
        </Typography.Text>
      )}
    </div>
  );
}
