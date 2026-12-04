import {
  CheckCircleFilled,
  CheckCircleOutlined,
  ClockCircleOutlined,
  CloseCircleOutlined,
  DollarCircleFilled,
  FieldTimeOutlined,
  LoginOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { theme, Tooltip, Typography } from 'antd';
import type { CSSProperties, ReactNode } from 'react';

import type { Schema } from '@/shared/api';
import { formatPhone, inSalonTz, recordStatusLabels } from '@/shared/lib';

type RecordItem = Schema<'RecordOut'>;
type Status = Schema<'RecordStatus'>;

export function StatusIcon({ status }: { status: Status }) {
  const { token } = theme.useToken();
  // Успех, ошибка и предупреждение — из палитры темы; синий и бирюзовый в ней не заданы.
  const icons: Record<Status, ReactNode> = {
    scheduled: <ClockCircleOutlined />,
    confirmed: <CheckCircleOutlined style={{ color: token.blue6 }} />,
    arrived: <LoginOutlined style={{ color: token.cyan6 }} />,
    completed: <CheckCircleFilled style={{ color: token.colorSuccess }} />,
    cancelled: <StopOutlined style={{ color: token.colorError }} />,
    no_show: <CloseCircleOutlined style={{ color: token.colorWarning }} />,
  };
  return <Tooltip title={recordStatusLabels[status].text}>{icons[status]}</Tooltip>;
}

/** Цвет карточки — по уровню записи: стандартний / важливий / особливий. */
function useImportanceColors(importance: Schema<'RecordImportance'>) {
  const { token } = theme.useToken();
  if (importance === 'important') return { bg: token.colorWarningBg, accent: token.colorWarning };
  if (importance === 'special') return { bg: token.magenta1, accent: token.magenta6 };
  return { bg: token.colorPrimaryBg, accent: token.colorPrimary };
}

const timeRange = (r: RecordItem) =>
  `${inSalonTz(r.startAt).format('HH:mm')}–${inSalonTz(r.endAt).format('HH:mm')}`;

const serviceNames = (r: RecordItem) => r.services.map((s) => s.name).join(', ');

interface RecordCardProps {
  record: RecordItem;
  /** Сколько строк помещается: на коротких карточках — только время и услуга. */
  size?: 'small' | 'medium' | 'large';
  style?: CSSProperties;
  onClick?: () => void;
}

/** Карточка записи в сетке: время, статус, услуги, клиент, телефон, комментарий. */
export function RecordCard({ record, size = 'large', style, onClick }: RecordCardProps) {
  const { token } = theme.useToken();
  const colors = useImportanceColors(record.importance);
  const guest = record.visitorName;

  return (
    <div
      role="button"
      tabIndex={0}
      aria-label={`${timeRange(record)} ${serviceNames(record)} ${record.client?.name ?? ''}`}
      onClick={onClick}
      onKeyDown={(e) => {
        if (e.key === 'Enter') onClick?.();
      }}
      style={{
        background: colors.bg,
        borderLeft: `3px solid ${record.master?.color ?? colors.accent}`,
        borderRadius: token.borderRadiusSM,
        padding: '2px 6px',
        overflow: 'hidden',
        cursor: 'pointer',
        fontSize: token.fontSizeSM,
        lineHeight: 1.35,
        boxShadow: token.boxShadowTertiary,
        opacity: record.status === 'no_show' ? 0.6 : 1,
        // Запись вне смены мастера — пунктирная рамка (сама запись допустима).
        outline: record.outsideShift ? `1px dashed ${token.colorWarning}` : undefined,
        ...style,
      }}
    >
      <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
        <Typography.Text strong style={{ fontSize: 'inherit' }}>
          {timeRange(record)}
        </Typography.Text>
        <StatusIcon status={record.status} />
        {record.outsideShift && (
          <Tooltip title="Поза зміною майстра">
            <FieldTimeOutlined style={{ color: token.colorWarning }} />
          </Tooltip>
        )}
        {record.paymentStatus === 'paid' && (
          <Tooltip title="Оплачено">
            <DollarCircleFilled style={{ color: token.colorSuccess }} />
          </Tooltip>
        )}
      </div>
      <div
        style={{
          fontWeight: 500,
          whiteSpace: 'nowrap',
          textOverflow: 'ellipsis',
          overflow: 'hidden',
        }}
      >
        {serviceNames(record)}
      </div>
      {/* Запись без клиента — только услуга */}
      {size !== 'small' && (guest ?? record.client) && (
        <div style={{ whiteSpace: 'nowrap', textOverflow: 'ellipsis', overflow: 'hidden' }}>
          {guest ? `${guest} (Гість)` : record.client?.name}
        </div>
      )}
      {size === 'large' && (record.visitorPhone ?? record.client?.phone) && (
        <Typography.Text type="secondary" style={{ fontSize: 'inherit', display: 'block' }}>
          {formatPhone(record.visitorPhone ?? record.client?.phone)}
        </Typography.Text>
      )}
      {size === 'large' && record.comment && (
        <Typography.Text
          type="secondary"
          italic
          style={{ fontSize: 'inherit', display: 'block' }}
          ellipsis
        >
          {record.comment}
        </Typography.Text>
      )}
    </div>
  );
}
