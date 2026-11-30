import { LeftOutlined, RightOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Button, Calendar, Col, Empty, Flex, Row, Spin, theme, Typography } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import { useState } from 'react';

import type { Schema } from '@/shared/api';
import { inSalonTz } from '@/shared/lib';
import { QueryErrorAlert } from '@/shared/ui';

import {
  availabilityQueryOptions,
  networkAvailabilityQueryOptions,
  networkSlotsQueryOptions,
  slotsQueryOptions,
} from '../api/booking.api';
import { DAY_PART_LABELS, formatDuration, monthOf, slotsByPart, visitTime } from '../model/booking';
import { ANY_MASTER } from '../model/search';
import { StepTitle } from './BookingShell';

type Service = Schema<'app__api__booking__router__ServiceOut'>;
type Slot = Schema<'app__api__booking__router__SlotOut'>;

/** Запись открыта на 30 дней вперёд (как на бекенде). */
const HORIZON_DAYS = 30;

interface DateTimeStepProps {
  slug: string;
  service: Service;
  master: string;
  date?: string;
  slot?: string;
  onDate: (date: string) => void;
  onSlot: (slot: string) => void;
}

/** Шаг 3: день из доступных (подсветка) и свободное время кнопками по частям дня. */
export function DateTimeStep({
  slug,
  service,
  master,
  date,
  slot,
  onDate,
  onSlot,
}: DateTimeStepProps) {
  const { token } = theme.useToken();
  const masterId = master === ANY_MASTER ? null : master;
  const today = inSalonTz(new Date()).format('YYYY-MM-DD');
  const lastDay = dayjs(today).add(HORIZON_DAYS, 'day');
  const [panel, setPanel] = useState<Dayjs>(dayjs(date ?? today).startOf('month'));

  const month = monthOf(panel.format('YYYY-MM-DD'));
  // Конкретный мастер может работать и в других филиалах — дни подсвечиваются по всем.
  const availability = useQuery({
    ...availabilityQueryOptions(slug, service.id, masterId, month),
    enabled: masterId === null,
  });
  const network = useQuery({
    ...networkAvailabilityQueryOptions(slug, service.id, masterId ?? '', month),
    enabled: masterId !== null,
  });
  const available = new Set(
    masterId === null
      ? (availability.data ?? [])
      : (network.data ?? []).flatMap((branch) => branch.dates),
  );
  const loadingDays = masterId === null ? availability.isFetching : network.isFetching;
  const daysError = masterId === null ? availability.error : network.error;
  const canPrev = panel.isAfter(dayjs(today), 'month');
  const canNext = panel.isBefore(lastDay, 'month');

  return (
    <>
      <StepTitle title="Оберіть дату і час" subtitle="Виберіть зручний час для візиту" />
      <QueryErrorAlert
        error={daysError}
        onRetry={() => void (masterId === null ? availability.refetch() : network.refetch())}
      />
      <Row gutter={[24, 16]}>
        <Col xs={24} md={12}>
          <div
            style={{
              background: token.colorFillQuaternary,
              borderRadius: token.borderRadiusLG,
              padding: 12,
            }}
          >
            <Calendar
              fullscreen={false}
              value={date ? dayjs(date) : panel}
              onPanelChange={(d) => {
                setPanel(d.startOf('month'));
              }}
              disabledDate={(d) => !available.has(d.format('YYYY-MM-DD'))}
              onSelect={(d, { source }) => {
                if (source === 'date' && available.has(d.format('YYYY-MM-DD')))
                  onDate(d.format('YYYY-MM-DD'));
              }}
              headerRender={() => (
                <Flex justify="space-between" align="center" style={{ padding: '4px 4px 8px' }}>
                  <Button
                    type="text"
                    aria-label="Попередній місяць"
                    icon={<LeftOutlined />}
                    disabled={!canPrev}
                    onClick={() => {
                      setPanel(panel.subtract(1, 'month'));
                    }}
                  />
                  <Typography.Text strong style={{ textTransform: 'capitalize' }}>
                    {panel.format('MMMM YYYY')}
                  </Typography.Text>
                  <Button
                    type="text"
                    aria-label="Наступний місяць"
                    icon={<RightOutlined />}
                    disabled={!canNext}
                    onClick={() => {
                      setPanel(panel.add(1, 'month'));
                    }}
                  />
                </Flex>
              )}
            />
            {loadingDays && <Spin size="small" style={{ display: 'block' }} />}
            {!loadingDays && available.size === 0 && (
              <Typography.Text type="secondary" style={{ display: 'block', textAlign: 'center' }}>
                У цьому місяці вільного часу немає
                {canNext ? ' — перегляньте наступний' : ''}
              </Typography.Text>
            )}
          </div>
        </Col>
        <Col xs={24} md={12}>
          {date && masterId !== null ? (
            <NetworkSlots
              slug={slug}
              serviceId={service.id}
              masterId={masterId}
              date={date}
              selected={slot}
              onSelect={onSlot}
            />
          ) : date ? (
            <Slots
              slug={slug}
              serviceId={service.id}
              masterId={masterId}
              date={date}
              selected={slot}
              onSelect={onSlot}
            />
          ) : (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description="Оберіть день, щоб побачити вільний час"
            />
          )}
        </Col>
      </Row>
    </>
  );
}

function Slots({
  slug,
  serviceId,
  masterId,
  date,
  selected,
  onSelect,
}: {
  slug: string;
  serviceId: string;
  masterId: string | null;
  date: string;
  selected?: string;
  onSelect: (slot: string) => void;
}) {
  const {
    data = [],
    isPending,
    error,
    refetch,
  } = useQuery(slotsQueryOptions(slug, serviceId, masterId, date));
  if (isPending) return <Spin style={{ display: 'block', margin: '40px auto' }} />;
  return (
    <>
      <QueryErrorAlert error={error} onRetry={() => void refetch()} />
      <Typography.Text
        strong
        style={{ display: 'block', marginBottom: 12, textTransform: 'capitalize' }}
      >
        {/* Календарный день без времени — без пересчёта пояса. */}
        {dayjs(date).format('dddd, D MMMM')}
      </Typography.Text>
      {data.length === 0 ? (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="На цей день вільного часу немає" />
      ) : (
        <SlotGrid slots={data} selected={selected} onSelect={onSelect} />
      )}
    </>
  );
}

/** Свободное время кнопками по частям дня. */
function SlotGrid({
  slots: all,
  selected,
  onSelect,
}: {
  slots: Slot[];
  selected?: string;
  onSelect: (slot: string) => void;
}) {
  const { token } = theme.useToken();
  return (
    <>
      {slotsByPart(all).map(([part, slots]) => (
        <div key={part} style={{ marginBottom: 12 }}>
          <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 6 }}>
            {DAY_PART_LABELS[part]}
          </Typography.Text>
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fill, minmax(76px, 1fr))',
              gap: 8,
            }}
          >
            {slots.map((s) => {
              const active = s.start_at === selected;
              return (
                <Button
                  key={s.start_at}
                  type={active ? 'primary' : 'default'}
                  style={active ? undefined : { borderColor: token.colorBorder }}
                  onClick={() => {
                    onSelect(s.start_at);
                  }}
                >
                  {visitTime(s.start_at)}
                </Button>
              );
            })}
          </div>
        </div>
      ))}
    </>
  );
}

/**
 * Свободное время мастера в этом и других его филиалах. Время другого филиала ведёт на запись
 * в том филиале (его адрес, услуга и цена) — сразу к шагу «Ваші дані».
 */
function NetworkSlots({
  slug,
  serviceId,
  masterId,
  date,
  selected,
  onSelect,
}: {
  slug: string;
  serviceId: string;
  masterId: string;
  date: string;
  selected?: string;
  onSelect: (slot: string) => void;
}) {
  const navigate = useNavigate();
  const {
    data = [],
    isPending,
    error,
    refetch,
  } = useQuery(networkSlotsQueryOptions(slug, serviceId, masterId, date));
  if (isPending) return <Spin style={{ display: 'block', margin: '40px auto' }} />;
  const withSlots = data.filter((branch) => branch.slots.length > 0);
  const others = data.length > 1;
  return (
    <>
      <QueryErrorAlert error={error} onRetry={() => void refetch()} />
      <Typography.Text
        strong
        style={{ display: 'block', marginBottom: 12, textTransform: 'capitalize' }}
      >
        {dayjs(date).format('dddd, D MMMM')}
      </Typography.Text>
      {withSlots.length === 0 && (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="На цей день вільного часу немає" />
      )}
      {withSlots.map((branch) => (
        <div key={branch.salon.slug} style={{ marginBottom: 16 }}>
          {others && (
            <div style={{ marginBottom: 8 }}>
              <Typography.Text strong>
                {branch.current ? 'У цій філії' : `Філія: ${branch.salon.name}`}
              </Typography.Text>
              {!branch.current && (
                <Typography.Text type="secondary" style={{ display: 'block' }}>
                  {[
                    branch.salon.address,
                    `${branch.service_name} · ${Number(branch.price)} ₴ · ${formatDuration(branch.duration_minutes)}`,
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </Typography.Text>
              )}
            </div>
          )}
          <SlotGrid
            slots={branch.slots}
            selected={branch.current ? selected : undefined}
            onSelect={(slot) => {
              if (branch.current) {
                onSelect(slot);
                return;
              }
              void navigate({
                to: '/booking/$slug',
                params: { slug: branch.salon.slug },
                search: {
                  step: 'details',
                  service: branch.service_id,
                  master: masterId,
                  date,
                  slot,
                },
              });
            }}
          />
        </div>
      ))}
    </>
  );
}
