import {
  DownloadOutlined,
  DownOutlined,
  FileExcelOutlined,
  HistoryOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import { PageContainer } from '@ant-design/pro-components';
import { getRouteApi } from '@tanstack/react-router';
import { App, Button, Dropdown, Space } from 'antd';
import { useState } from 'react';

import { errorMessage } from '@/shared/api';
import { DateRangeFilter } from '@/shared/ui';
import { ImportHistoryDrawer } from '@/widgets/import-history';

import {
  useExportFinances,
  useExportJournal,
  useRollbackJournalImport,
} from '../api/finances.mutations';
import { type FinancesSearch, type FinanceTab, period, periodToApi } from '../model/search';
import { DashboardTab } from './DashboardTab';
import { DocumentsTab } from './DocumentsTab';
import { JournalImportModal } from './JournalImportModal';
import { MethodsTab } from './MethodsTab';
import { OperationsTab } from './OperationsTab';
import { ReceiptsTab } from './ReceiptsTab';

const route = getRouteApi('/_app/finances');

const TABS: { key: FinanceTab; tab: string }[] = [
  { key: 'overview', tab: 'Огляд' },
  { key: 'operations', tab: 'Операції' },
  { key: 'documents', tab: 'Документи' },
  { key: 'receipts', tab: 'Чеки' },
  { key: 'methods', tab: 'Методи оплат і каси' },
];

/** Подписи счётчиков пакета импорта журнала (stats в истории импортов). */
const JOURNAL_STAT_LABELS = {
  operations: 'Операцій',
  transfers: 'Переказів',
  duplicates: 'Дублів',
  createdRegisters: 'Нових кас',
  createdCategories: 'Нових категорій',
  adjustments: 'Вирівнювань',
};

export function FinancesPage() {
  const search = route.useSearch();
  const navigate = route.useNavigate();
  const { message } = App.useApp();
  const exportFinances = useExportFinances();
  const exportJournal = useExportJournal();
  const rollbackJournal = useRollbackJournalImport();
  const [importOpen, setImportOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);

  const setSearch = (patch: Partial<FinancesSearch>) => {
    void navigate({ search: (prev) => ({ ...prev, ...patch }) });
  };
  const [from, to] = period(search);
  const props = { search, setSearch };
  const onError = (e: unknown) => void message.error(errorMessage(e));

  const onMenu = (key: string) => {
    if (key === 'report')
      void exportFinances
        .mutateAsync({ ...periodToApi(search), label: `${from}_${to}` })
        .catch(onError);
    if (key === 'journal')
      void exportJournal.mutateAsync({ ...periodToApi(search), from, to }).catch(onError);
    if (key === 'import') setImportOpen(true);
    if (key === 'history') setHistoryOpen(true);
  };

  return (
    <PageContainer
      title="Фінанси"
      tabList={TABS}
      tabActiveKey={search.tab}
      // Период общий для вкладок, остальные фильтры у каждой свои.
      onTabChange={(tab) =>
        void navigate({ search: { tab: tab as FinanceTab, from: search.from, to: search.to } })
      }
      extra={
        // Методи оплат — справочник, без периода
        search.tab !== 'methods' && (
          <Space>
            <DateRangeFilter
              from={from}
              to={to}
              allowClear={false}
              onChange={(f, t) => {
                setSearch({ from: f, to: t, page: 1 });
              }}
            />
            <Dropdown
              trigger={['click']}
              menu={{
                items: [
                  { key: 'report', icon: <DownloadOutlined />, label: 'Звіт по операціях' },
                  {
                    key: 'journal',
                    icon: <FileExcelOutlined />,
                    label: 'Журнал у форматі Altegio',
                  },
                  { type: 'divider' },
                  { key: 'import', icon: <UploadOutlined />, label: 'Імпорт журналу з Altegio' },
                  { key: 'history', icon: <HistoryOutlined />, label: 'Історія імпортів' },
                ],
                onClick: ({ key }) => {
                  onMenu(key);
                },
              }}
            >
              <Button
                icon={<DownloadOutlined />}
                loading={exportFinances.isPending || exportJournal.isPending}
              >
                Експорт <DownOutlined />
              </Button>
            </Dropdown>
          </Space>
        )
      }
    >
      {search.tab === 'overview' && <DashboardTab search={search} />}
      {search.tab === 'operations' && <OperationsTab {...props} />}
      {search.tab === 'documents' && <DocumentsTab {...props} />}
      {search.tab === 'receipts' && <ReceiptsTab {...props} />}
      {search.tab === 'methods' && <MethodsTab />}
      <JournalImportModal
        open={importOpen}
        onClose={() => {
          setImportOpen(false);
        }}
      />
      <ImportHistoryDrawer
        kind="finances"
        open={historyOpen}
        onClose={() => {
          setHistoryOpen(false);
        }}
        onRollback={(batchId) => rollbackJournal.mutateAsync(batchId)}
        statLabels={JOURNAL_STAT_LABELS}
      />
    </PageContainer>
  );
}
