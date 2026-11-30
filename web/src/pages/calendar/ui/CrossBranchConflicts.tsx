import { Typography } from 'antd';

import type { CrossBranchConflict } from '@/shared/api';

import { formatClock, minutesOfDay } from '../model/time';

/** Список записей мастера в других филиалах, с которыми пересекается время. */
export function CrossBranchConflicts({ conflicts }: { conflicts: CrossBranchConflict[] }) {
  return (
    <>
      <Typography.Paragraph style={{ marginBottom: 8 }}>
        У цей час (з урахуванням дороги) у майстра є запис в іншій філії:
      </Typography.Paragraph>
      <ul style={{ paddingLeft: 20, margin: 0 }}>
        {conflicts.map((c) => (
          <li key={c.recordId}>
            <Typography.Text strong>{c.salonLabel}</Typography.Text>:{' '}
            {formatClock(minutesOfDay(c.startAt))}–{formatClock(minutesOfDay(c.endAt))}
            {c.travelMinutes > 0 && (
              <Typography.Text type="secondary"> · дорога {c.travelMinutes} хв</Typography.Text>
            )}
          </li>
        ))}
      </ul>
      <Typography.Paragraph type="secondary" style={{ marginTop: 8, marginBottom: 0 }}>
        Записати все одно? Це буде відмічено в журналі змін.
      </Typography.Paragraph>
    </>
  );
}
