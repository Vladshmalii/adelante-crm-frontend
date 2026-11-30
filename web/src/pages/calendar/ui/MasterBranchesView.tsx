import { useQuery } from '@tanstack/react-query';
import { Empty, Flex, Spin, Tag, theme, Typography } from 'antd';

import { recordStatusLabels } from '@/shared/lib';
import { QueryErrorAlert } from '@/shared/ui';

import { masterDayQueryOptions } from '../api/calendar.queries';
import { visibleHours } from '../model/layout';
import { durationMinutes, formatClock, minutesOfDay } from '../model/time';
import { useOpenInBranch } from './use-open-in-branch';

const PPM = 1.6; // пикселей на минуту
const BRANCH_COLORS = ['blue', 'magenta', 'green', 'orange', 'purple', 'cyan'] as const;

interface MasterBranchesViewProps {
  masterId: string | undefined;
  date: string;
  /** Открыть запись текущего салона (карточка справа). */
  onOpen: (recordId: string) => void;
}

/**
 * Режим Розкладу «Майстер у філіях»: все записи мастера за день одной лентой по всем филиалам,
 * цвет — филиал. Запись текущего салона открывается здесь, другого — переходом в тот филиал.
 */
export function MasterBranchesView({ masterId, date, onOpen }: MasterBranchesViewProps) {
  const { token } = theme.useToken();
  const openInBranch = useOpenInBranch();
  const day = useQuery({
    ...masterDayQueryOptions(masterId ?? '', date),
    enabled: !!masterId,
  });

  if (!masterId) return <Empty description="Оберіть майстра" style={{ marginTop: 48 }} />;
  if (day.isPending) return <Spin style={{ display: 'block', margin: '80px auto' }} />;
  if (day.error) return <QueryErrorAlert error={day.error} onRetry={() => void day.refetch()} />;

  const { branches, records } = day.data;
  const colorOf = new Map(
    branches.map((b, i) => [b.id, BRANCH_COLORS[i % BRANCH_COLORS.length] ?? 'blue']),
  );
  const items = records.map((r) => {
    const start = minutesOfDay(r.startAt);
    return { ...r, start, end: start + durationMinutes(r.startAt, r.endAt) };
  });
  const hours = visibleHours(items);
  const height = (hours.end - hours.start) * PPM;
  const marks: number[] = [];
  for (let m = Math.ceil(hours.start / 60) * 60; m < hours.end; m += 60) marks.push(m);

  return (
    <div>
      <Flex gap={8} wrap align="center" style={{ marginBottom: 12 }}>
        <Typography.Text type="secondary">Філії:</Typography.Text>
        {branches.map((b) => (
          <Tag key={b.id} color={colorOf.get(b.id)}>
            {b.label === b.name ? b.name : `${b.label} · ${b.name}`}
          </Tag>
        ))}
      </Flex>
      {items.length === 0 && (
        <Typography.Paragraph type="secondary">Записів на цей день немає</Typography.Paragraph>
      )}
      <div
        style={{
          position: 'relative',
          height,
          maxWidth: 640,
          marginLeft: 56,
          border: `1px solid ${token.colorBorderSecondary}`,
          borderRadius: token.borderRadiusLG,
          background: token.colorBgContainer,
        }}
      >
        {marks.map((m) => (
          <div
            key={m}
            style={{
              position: 'absolute',
              top: (m - hours.start) * PPM,
              left: -52,
              right: 0,
              borderTop: `1px solid ${token.colorBorderSecondary}`,
              fontSize: token.fontSizeSM,
              color: token.colorTextSecondary,
            }}
          >
            <span style={{ position: 'relative', top: -9 }}>{formatClock(m)}</span>
          </div>
        ))}
        {items.map((r) => {
          const color = colorOf.get(r.salonId) ?? 'blue';
          const open = () => {
            if (r.isCurrentSalon) onOpen(r.recordId);
            else if (r.canOpen) openInBranch(r.salonId, r.recordId, r.startAt);
          };
          return (
            <div
              key={r.recordId}
              role="button"
              tabIndex={0}
              onClick={open}
              onKeyDown={(e) => {
                if (e.key === 'Enter') open();
              }}
              style={{
                position: 'absolute',
                top: (r.start - hours.start) * PPM,
                height: Math.max((r.end - r.start) * PPM, 22),
                left: 8,
                right: 8,
                overflow: 'hidden',
                padding: '2px 8px',
                borderRadius: token.borderRadius,
                borderLeft: `4px solid ${token[`${color}6`]}`,
                background: token[`${color}1`],
                cursor: r.isCurrentSalon || r.canOpen ? 'pointer' : 'default',
                opacity: r.status === 'no_show' ? 0.6 : 1,
              }}
            >
              <Flex gap={6} align="center" wrap>
                <Typography.Text strong>
                  {formatClock(r.start)}–{formatClock(r.end)}
                </Typography.Text>
                <Tag color={color} style={{ marginInlineEnd: 0 }}>
                  {r.salonLabel}
                </Tag>
                <Typography.Text type="secondary" style={{ fontSize: token.fontSizeSM }}>
                  {recordStatusLabels[r.status].text}
                </Typography.Text>
                {r.travelWaived && <Tag>без дороги</Tag>}
              </Flex>
              {r.clientName && (
                <Typography.Text ellipsis style={{ display: 'block', fontSize: token.fontSizeSM }}>
                  {r.clientName}
                  {r.services?.length ? ` · ${r.services.join(', ')}` : ''}
                </Typography.Text>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
