import {
  LogoutOutlined,
  MoonOutlined,
  SettingOutlined,
  SunOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { ProLayout } from '@ant-design/pro-components';
import { useSuspenseQuery } from '@tanstack/react-query';
import { Link, type LinkProps, useLocation, useNavigate } from '@tanstack/react-router';
import { Button, ConfigProvider, Dropdown, Flex } from 'antd';
import { type ReactNode, useEffect } from 'react';

import { mediaUrl } from '@/shared/api';
import { canAccess, meQueryOptions, useViewer } from '@/shared/auth';
import { usePreferencesStore } from '@/shared/preferences';
import { useSessionStore } from '@/shared/session';
import { logoFor, siderContentTheme, siderToken } from '@/shared/theme';
import { MiniCalendar } from '@/widgets/mini-calendar';
import { NotificationsBell } from '@/widgets/notifications';

import { GlobalSearch } from './GlobalSearch';
import { SalonSwitcher } from './SalonSwitcher';
import { TodayButton } from './TodayButton';

import { menuItems } from './menu';

export function AppLayout({ children }: { children: ReactNode }) {
  const { data: me } = useSuspenseQuery(meQueryOptions);
  const { viewer } = useViewer();
  const routes = menuItems
    .filter((item) => canAccess(viewer, item.section))
    .map(({ path, name, icon }) => ({ path, name, icon }));
  const pathname = useLocation({ select: (l) => l.pathname });
  const navigate = useNavigate();

  const { themeMode, toggleTheme, siderCollapsed, setSiderCollapsed } = usePreferencesStore();
  const logout = useSessionStore((s) => s.clear);

  // Alt+N — новая запись из любого раздела.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.altKey && e.code === 'KeyN') {
        e.preventDefault();
        void navigate({ to: '/calendar', search: { create: true } });
      }
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
    };
  }, [navigate]);

  return (
    <ProLayout
      title="Adelante CRM"
      logo={logoFor(themeMode)}
      layout="mix"
      fixSiderbar
      route={{ path: '/', routes }}
      location={{ pathname }}
      // Слева в шапке вместо логотипа и названия — текущий салон (выбор или название).
      // На мобильном ProLayout эту часть не рисует — там салон уходит в действия справа.
      headerTitleRender={() => (
        <Flex align="center" gap={8}>
          <SalonSwitcher />
          <TodayButton />
        </Flex>
      )}
      collapsed={siderCollapsed}
      onCollapse={setSiderCollapsed}
      // Мини-календарь с загрузкой дней и «Додати запис» — над меню; в свёрнутом меню не помещается.
      // Сайдбар: в светлой теме светлый, в тёмной — тёмный; календарь внутри — в теме сайдбара.
      menuExtraRender={({ collapsed }) =>
        collapsed ? null : (
          <ConfigProvider theme={siderContentTheme(themeMode)}>
            <MiniCalendar />
          </ConfigProvider>
        )
      }
      token={{ sider: siderToken(themeMode) }}
      siderWidth={264}
      menuItemRender={(item, dom) =>
        // ProLayout отдаёт path как string; все пути берутся из типизированного menuItems.
        item.path ? <Link to={item.path as LinkProps['to']}>{dom}</Link> : dom
      }
      actionsRender={({ isMobile }) => [
        isMobile && <SalonSwitcher key="salon" />,
        isMobile && <TodayButton key="today" compact />,
        <GlobalSearch key="search" />,
        <NotificationsBell key="bell" />,
        <Button
          key="theme"
          type="text"
          aria-label="Змінити тему"
          icon={themeMode === 'dark' ? <SunOutlined /> : <MoonOutlined />}
          onClick={toggleTheme}
        />,
      ]}
      avatarProps={{
        src: mediaUrl(me.avatarUrl),
        title: me.name,
        size: 'small',
        render: (_, avatar) => (
          <Dropdown
            menu={{
              items: [
                {
                  key: 'profile',
                  icon: <UserOutlined />,
                  label: 'Мій профіль',
                  onClick: () => void navigate({ to: '/profile' }),
                },
                ...(canAccess(viewer, 'settings')
                  ? [
                      {
                        key: 'settings',
                        icon: <SettingOutlined />,
                        label: 'Налаштування',
                        onClick: () => void navigate({ to: '/settings' }),
                      },
                    ]
                  : []),
                { type: 'divider' },
                { key: 'logout', icon: <LogoutOutlined />, label: 'Вийти', onClick: logout },
              ],
            }}
          >
            {avatar}
          </Dropdown>
        ),
      }}
    >
      {children}
    </ProLayout>
  );
}
