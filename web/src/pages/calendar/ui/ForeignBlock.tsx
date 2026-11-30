import { ExportOutlined } from '@ant-design/icons';
import { Button, Popover, Space, theme, Typography } from 'antd';
import type { CSSProperties } from 'react';

import type { Schema } from '@/shared/api';

import { formatClock, minutesOfDay } from '../model/time';
import { useOpenInBranch } from './use-open-in-branch';

export type Block = Schema<'BlockOut'>;

const clock = (iso: string) => formatClock(minutesOfDay(iso));

function BlockDetails({ block }: { block: Block }) {
  const open = useOpenInBranch();
  return (
    <Space orientation="vertical" size={4}>
      <Typography.Text>
        Запис в іншій філії: <b>{block.salonName}</b>
      </Typography.Text>
      <Typography.Text>
        {clock(block.startAt)}–{clock(block.endAt)}
        {block.travelMinutes > 0 && (
          <Typography.Text type="secondary"> · дорога {block.travelMinutes} хв</Typography.Text>
        )}
      </Typography.Text>
      {block.canOpen && (
        <Button
          size="small"
          icon={<ExportOutlined />}
          onClick={() => {
            open(block.salonId, block.recordId, block.startAt);
          }}
        >
          Перейти до запису
        </Button>
      )}
    </Space>
  );
}

/**
 * Занятость мастера в другом филиале в его колонке: серый блок «місто 10:00–11:00» и
 * штриховка дороги до и после. Не двигается и не открывается как запись этого салона —
 * по клику подробности и переход в тот филиал.
 */
export function ForeignBlock({
  block,
  top,
  ppm,
  style,
}: {
  block: Block;
  /** Позиция начала записи (без дороги) в пикселях от начала сетки. */
  top: number;
  ppm: number;
  style?: CSSProperties;
}) {
  const { token } = theme.useToken();
  const start = minutesOfDay(block.startAt);
  const length = Math.max(minutesOfDay(block.endAt) - start, 0) || 24 * 60 - start;
  const travel = block.travelMinutes * ppm;
  const hatch = `repeating-linear-gradient(45deg, ${token.colorFillSecondary} 0 4px, transparent 4px 8px)`;
  return (
    <Popover content={<BlockDetails block={block} />} trigger="click">
      <div
        data-card
        role="button"
        tabIndex={0}
        aria-label={`Зайнятий у філії ${block.salonLabel}`}
        style={{
          position: 'absolute',
          top: top - travel,
          height: length * ppm + 2 * travel,
          left: 2,
          right: 2,
          zIndex: 1,
          cursor: 'pointer',
          ...style,
        }}
      >
        {travel > 0 && (
          <>
            <div style={{ height: travel, backgroundImage: hatch }} />
            <div
              style={{
                position: 'absolute',
                bottom: 0,
                left: 0,
                right: 0,
                height: travel,
                backgroundImage: hatch,
              }}
            />
          </>
        )}
        <div
          style={{
            position: 'absolute',
            top: travel,
            height: Math.max(length * ppm, 18),
            left: 0,
            right: 0,
            overflow: 'hidden',
            padding: '2px 6px',
            borderRadius: token.borderRadiusSM,
            border: `1px dashed ${token.colorBorder}`,
            background: token.colorFillTertiary,
            color: token.colorTextSecondary,
            fontSize: token.fontSizeSM,
            lineHeight: '16px',
          }}
        >
          <b>{block.salonLabel}</b> {clock(block.startAt)}–{clock(block.endAt)}
        </div>
      </div>
    </Popover>
  );
}

/** Компактная плашка для вида «Тиждень». */
export function ForeignChip({ block }: { block: Block }) {
  const { token } = theme.useToken();
  return (
    <Popover content={<BlockDetails block={block} />} trigger="click">
      <div
        data-card
        role="button"
        tabIndex={0}
        style={{
          padding: '2px 6px',
          borderRadius: token.borderRadiusSM,
          border: `1px dashed ${token.colorBorder}`,
          background: token.colorFillTertiary,
          color: token.colorTextSecondary,
          fontSize: token.fontSizeSM,
          cursor: 'pointer',
        }}
      >
        <b>{block.salonLabel}</b> {clock(block.startAt)}–{clock(block.endAt)}
      </div>
    </Popover>
  );
}
