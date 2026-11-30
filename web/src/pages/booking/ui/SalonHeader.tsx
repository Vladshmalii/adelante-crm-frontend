import {
  ClockCircleOutlined,
  EnvironmentOutlined,
  FacebookOutlined,
  GlobalOutlined,
  InstagramOutlined,
  PhoneOutlined,
} from '@ant-design/icons';
import { Flex, Popover, Tag, theme, Typography } from 'antd';

import type { Schema } from '@/shared/api';
import { formatPhone } from '@/shared/lib';

import { todayHours } from '../model/booking';

type Salon = Schema<'app__api__booking__router__SalonOut'>;

const DAYS: [string, string][] = [
  ['monday', 'Понеділок'],
  ['tuesday', 'Вівторок'],
  ['wednesday', 'Середа'],
  ['thursday', 'Четвер'],
  ['friday', "П'ятниця"],
  ['saturday', 'Субота'],
  ['sunday', 'Неділя'],
];

/** Instagram: «@salon» или полная ссылка → ссылка. */
const instagramUrl = (value: string) =>
  /^https?:\/\//.test(value) ? value : `https://instagram.com/${value.replace(/^@/, '')}`;
const webUrl = (value: string) => (/^https?:\/\//.test(value) ? value : `https://${value}`);

/** Шапка салона на странице записи: название, адрес, телефон, часы сегодня и соцсети. */
export function SalonHeader({ salon }: { salon: Salon }) {
  const { token } = theme.useToken();
  const address = [salon.city, salon.address].filter(Boolean).join(', ');
  const hours = todayHours(salon.schedule);
  const small = { fontSize: token.fontSizeSM };
  return (
    <div style={{ marginBottom: 12 }}>
      <Flex align="center" gap={8} wrap>
        <Typography.Title level={4} style={{ margin: 0 }}>
          {salon.name}
        </Typography.Title>
        {salon.short_label && <Tag style={{ marginInlineEnd: 0 }}>{salon.short_label}</Tag>}
      </Flex>
      <Flex wrap gap="2px 16px" style={{ marginTop: 6 }}>
        {address && (
          <Typography.Text type="secondary" style={small}>
            <EnvironmentOutlined /> {address}
          </Typography.Text>
        )}
        {salon.phone && (
          <Typography.Link href={`tel:${salon.phone}`} style={small}>
            <PhoneOutlined /> {formatPhone(salon.phone)}
          </Typography.Link>
        )}
        {salon.instagram && (
          <Typography.Link href={instagramUrl(salon.instagram)} target="_blank" style={small}>
            <InstagramOutlined /> Instagram
          </Typography.Link>
        )}
        {salon.facebook && (
          <Typography.Link href={webUrl(salon.facebook)} target="_blank" style={small}>
            <FacebookOutlined /> Facebook
          </Typography.Link>
        )}
        {salon.website && (
          <Typography.Link href={webUrl(salon.website)} target="_blank" style={small}>
            <GlobalOutlined /> Сайт
          </Typography.Link>
        )}
        {salon.schedule && (
          <Popover
            trigger="click"
            placement="bottomLeft"
            title="Графік роботи"
            content={
              <div style={{ minWidth: 200 }}>
                {DAYS.map(([key, label]) => {
                  const day = salon.schedule?.[key];
                  return (
                    <Flex key={key} justify="space-between" gap={16}>
                      <Typography.Text type="secondary">{label}</Typography.Text>
                      <Typography.Text>
                        {day?.is_work_day && day.start && day.end
                          ? `${day.start.slice(0, 5)}–${day.end.slice(0, 5)}`
                          : 'Вихідний'}
                      </Typography.Text>
                    </Flex>
                  );
                })}
              </div>
            }
          >
            <Typography.Link style={small}>
              <ClockCircleOutlined /> {hours ?? 'Графік роботи'}
            </Typography.Link>
          </Popover>
        )}
      </Flex>
    </div>
  );
}
