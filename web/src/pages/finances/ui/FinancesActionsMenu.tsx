import {
  DownloadOutlined,
  DownOutlined,
  FileExcelOutlined,
  HistoryOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import { Button, Dropdown, type MenuProps } from 'antd';

export type FinancesAction = 'report' | 'journal' | 'import' | 'history';

interface FinancesActionsMenuProps {
  /** Вкладка с периодом: есть экспорты за период. На «Методи оплат і каси» — только импорт. */
  periodic: boolean;
  exporting?: boolean;
  onSelect: (action: FinancesAction) => void;
}

/** Кнопка-дропдаун в шапке «Фінансів»: экспорты за период, импорт журнала Altegio, история. */
export function FinancesActionsMenu({ periodic, exporting, onSelect }: FinancesActionsMenuProps) {
  const items: MenuProps['items'] = [
    ...(periodic
      ? [
          { key: 'report', icon: <DownloadOutlined />, label: 'Звіт по операціях' },
          { key: 'journal', icon: <FileExcelOutlined />, label: 'Журнал у форматі Altegio' },
          { type: 'divider' as const },
        ]
      : []),
    { key: 'import', icon: <UploadOutlined />, label: 'Імпорт журналу з Altegio' },
    { key: 'history', icon: <HistoryOutlined />, label: 'Історія імпортів' },
  ];
  return (
    <Dropdown
      trigger={['click']}
      menu={{
        items,
        onClick: ({ key }) => {
          onSelect(key as FinancesAction);
        },
      }}
    >
      {periodic ? (
        <Button icon={<DownloadOutlined />} loading={exporting}>
          Експорт <DownOutlined />
        </Button>
      ) : (
        <Button icon={<UploadOutlined />}>
          Імпорт <DownOutlined />
        </Button>
      )}
    </Dropdown>
  );
}
