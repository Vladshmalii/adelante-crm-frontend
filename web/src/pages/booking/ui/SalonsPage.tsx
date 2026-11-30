import {
  ClockCircleOutlined,
  EnvironmentOutlined,
  PhoneOutlined,
  RightOutlined,
} from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Button, Empty, Flex, Skeleton, Tag, theme, Typography } from 'antd';

import { errorMessage, type Schema } from '@/shared/api';
import { formatPhone } from '@/shared/lib';

import { salonsQueryOptions } from '../api/booking.api';
import { todayHours } from '../model/booking';
import { BookingCard, BookingShell, StepTitle } from './BookingShell';

type SalonItem = Schema<'SalonListItemOut'>;

/** `/booking` — первый шаг: выбор салона сети. Дальше — запись в выбранном салоне. */
export function SalonsPage() {
  const salons = useQuery(salonsQueryOptions());

  return (
    <BookingShell>
      <BookingCard>
        <StepTitle title="Онлайн-запис" subtitle="Оберіть салон, у якому хочете записатися" />
        {salons.isPending ? (
          <Skeleton active paragraph={{ rows: 4 }} />
        ) : salons.isError ? (
          <Empty description={errorMessage(salons.error)}>
            <Button type="primary" onClick={() => void salons.refetch()}>
              Спробувати ще раз
            </Button>
          </Empty>
        ) : salons.data.length === 0 ? (
          <Empty description="Онлайн-запис поки недоступний" />
        ) : (
          <Flex vertical gap={12}>
            {salons.data.map((s) => (
              <SalonCard key={s.slug} salon={s} />
            ))}
          </Flex>
        )}
      </BookingCard>
    </BookingShell>
  );
}

function SalonCard({ salon }: { salon: SalonItem }) {
  const { token } = theme.useToken();
  const navigate = useNavigate();
  const address = [salon.city, salon.address].filter(Boolean).join(', ');
  const hours = todayHours(salon.schedule);
  const open = () => {
    void navigate({ to: '/booking/$slug', params: { slug: salon.slug }, search: {} });
  };

  return (
    <div
      role="link"
      tabIndex={0}
      onClick={open}
      onKeyDown={(e) => {
        if (e.key === 'Enter') open();
      }}
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 12,
        padding: '14px 16px',
        cursor: 'pointer',
        borderRadius: token.borderRadiusLG,
        border: `1px solid ${token.colorBorderSecondary}`,
        background: token.colorBgContainer,
      }}
    >
      <div style={{ flex: 1, minWidth: 0 }}>
        <Flex align="center" gap={8} wrap>
          <Typography.Text strong style={{ fontSize: 16 }}>
            {salon.name}
          </Typography.Text>
          {salon.short_label && <Tag style={{ marginInlineEnd: 0 }}>{salon.short_label}</Tag>}
        </Flex>
        <Flex vertical gap={2} style={{ marginTop: 6 }}>
          {address && (
            <Typography.Text type="secondary" style={{ fontSize: token.fontSizeSM }}>
              <EnvironmentOutlined /> {address}
            </Typography.Text>
          )}
          {hours && (
            <Typography.Text type="secondary" style={{ fontSize: token.fontSizeSM }}>
              <ClockCircleOutlined /> {hours}
            </Typography.Text>
          )}
          {salon.phone && (
            // Звонок — без перехода к записи
            <Typography.Link
              href={`tel:${salon.phone}`}
              style={{ fontSize: token.fontSizeSM, alignSelf: 'flex-start' }}
              onClick={(e) => {
                e.stopPropagation();
              }}
            >
              <PhoneOutlined /> {formatPhone(salon.phone)}
            </Typography.Link>
          )}
        </Flex>
      </div>
      <RightOutlined style={{ color: token.colorTextTertiary }} />
    </div>
  );
}
