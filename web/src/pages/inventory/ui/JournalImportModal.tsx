import { ArrowRightOutlined, InboxOutlined, WarningOutlined } from '@ant-design/icons';
import {
  Alert,
  App,
  Button,
  Flex,
  Modal,
  Result,
  Segmented,
  Select,
  Space,
  Spin,
  Steps,
  Switch,
  Table,
  Tag,
  theme,
  Tooltip,
  Typography,
  Upload,
} from 'antd';
import { useState } from 'react';

import { errorMessage } from '@/shared/api';
import { formatDate, formatQuantity, pluralUk, productUnitLabels } from '@/shared/lib';

import {
  type JournalImportResult,
  type JournalPreview,
  useJournalImport,
  useJournalPreview,
} from '../api/inventory.mutations';
import {
  balanceChanges,
  filterJournalProducts,
  type JournalFilter,
  journalFilterLabels,
  type JournalProduct,
  journalWarningLabels,
  quantityAfter,
} from '../model/journal';
import { movementTypeLabels } from '../model/labels';

interface JournalImportModalProps {
  open: boolean;
  onClose: () => void;
}

const operations = (n: number) => `${n} ${pluralUk(n, ['операцію', 'операції', 'операцій'])}`;

function ErrorList({ errors }: { errors: string[] }) {
  return (
    <ul style={{ margin: 0, paddingLeft: 20, maxHeight: 160, overflow: 'auto' }}>
      {errors.map((e, i) => (
        <li key={i}>{e}</li>
      ))}
    </ul>
  );
}

/** Импорт журнала складских операций из Altegio: файл → проверка → результат. */
export function JournalImportModal({ open, onClose }: JournalImportModalProps) {
  const { message } = App.useApp();
  const preview = useJournalPreview();
  const commit = useJournalImport();
  const [file, setFile] = useState<File | null>(null);
  const [data, setData] = useState<JournalPreview | null>(null);
  const [result, setResult] = useState<JournalImportResult | null>(null);
  const [updateBalances, setUpdateBalances] = useState(true);
  const [filter, setFilter] = useState<JournalFilter>('all');

  const step = result ? 2 : data ? 1 : 0;

  const close = () => {
    setFile(null);
    setData(null);
    setResult(null);
    setUpdateBalances(true);
    setFilter('all');
    preview.reset();
    commit.reset();
    onClose();
  };

  const check = (f: File, warehouse?: string | null) => {
    preview.mutate(
      { file: f, warehouse },
      {
        onSuccess: setData,
        onError: (e) => void message.error(errorMessage(e)),
      },
    );
  };

  const changes = data?.products.filter((p) => balanceChanges(p, updateBalances)).length ?? 0;
  const canImport = !!data && (data.movements > 0 || changes > 0);

  const footer =
    step === 0 ? (
      <Button onClick={close}>Скасувати</Button>
    ) : step === 1 ? (
      <Space>
        <Button
          onClick={() => {
            setData(null);
            setFile(null);
          }}
        >
          Назад
        </Button>
        <Button
          type="primary"
          disabled={!canImport}
          loading={commit.isPending}
          onClick={() => {
            if (!file || !data) return;
            commit.mutate(
              { file, warehouse: data.warehouse, updateBalances },
              {
                onSuccess: setResult,
                onError: (e) => void message.error(errorMessage(e)),
              },
            );
          }}
        >
          Імпортувати {operations(data?.movements ?? 0)}
        </Button>
      </Space>
    ) : (
      <Button type="primary" onClick={close}>
        Готово
      </Button>
    );

  return (
    <Modal
      title="Імпорт журналу складських операцій з Altegio"
      open={open}
      width={960}
      onCancel={close}
      destroyOnHidden
      footer={footer}
    >
      <Steps
        size="small"
        current={step}
        style={{ marginBottom: 24 }}
        items={[{ title: 'Файл' }, { title: 'Перевірка' }, { title: 'Результат' }]}
      />
      {step === 0 && (
        <Spin spinning={preview.isPending}>
          <Typography.Paragraph type="secondary">
            Файл «Складські операції» з Altegio (.xls або .xlsx). Операції збережуться як історія
            руху товарів; відсутні товари буде створено в категорії «Без категорії».
          </Typography.Paragraph>
          <Upload.Dragger
            accept=".xls,.xlsx"
            maxCount={1}
            showUploadList={false}
            beforeUpload={(f) => {
              setFile(f);
              check(f);
              return false;
            }}
          >
            <p className="ant-upload-drag-icon">
              <InboxOutlined />
            </p>
            <p className="ant-upload-text">Перетягніть файл сюди або натисніть, щоб обрати</p>
            <p className="ant-upload-hint">Формат .xls або .xlsx</p>
          </Upload.Dragger>
        </Spin>
      )}
      {step === 1 && data && (
        <JournalReview
          data={data}
          loading={preview.isPending}
          updateBalances={updateBalances}
          onUpdateBalances={setUpdateBalances}
          filter={filter}
          onFilter={setFilter}
          onWarehouse={(warehouse) => {
            if (file) check(file, warehouse);
          }}
        />
      )}
      {step === 2 && result && (
        <Result
          status={result.errors.length ? 'warning' : 'success'}
          title={`Імпортовано ${operations(result.movements)}`}
          subTitle={[
            `Нових товарів: ${result.createdProducts}`,
            `Вирівняно залишків: ${result.adjustedProducts}`,
            ...(result.restoredProducts ? [`Відновлено товарів: ${result.restoredProducts}`] : []),
            `Пропущено як уже імпортовані: ${result.duplicates}`,
          ].join(' · ')}
        >
          {result.errors.length > 0 && <ErrorList errors={result.errors} />}
        </Result>
      )}
    </Modal>
  );
}

interface JournalReviewProps {
  data: JournalPreview;
  loading: boolean;
  updateBalances: boolean;
  onUpdateBalances: (value: boolean) => void;
  filter: JournalFilter;
  onFilter: (value: JournalFilter) => void;
  onWarehouse: (warehouse: string) => void;
}

/** Шаг «Перевірка»: период, типы операций, склад, выравнивание и таблица товаров. */
export function JournalReview({
  data,
  loading,
  updateBalances,
  onUpdateBalances,
  filter,
  onFilter,
  onWarehouse,
}: JournalReviewProps) {
  const { token } = theme.useToken();
  const products = filterJournalProducts(data.products, filter, updateBalances);
  return (
    <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
      <Flex wrap gap="small" align="center" justify="space-between">
        <Space wrap size={[8, 4]}>
          {data.periodFrom && data.periodTo && (
            <Typography.Text strong>
              {formatDate(data.periodFrom)} – {formatDate(data.periodTo)}
            </Typography.Text>
          )}
          {data.purposes.map((p) => (
            <Tag key={p.name} color={movementTypeLabels[p.type].color}>
              {p.name}: {p.rows}
            </Tag>
          ))}
        </Space>
        <Space wrap>
          {data.warehouses.length > 1 && (
            <Select
              aria-label="Склад"
              style={{ minWidth: 200 }}
              value={data.warehouse}
              onChange={onWarehouse}
              options={data.warehouses.map((w) => ({
                value: w.name,
                label: `${w.name || 'Без складу'} (${w.rows})`,
              }))}
            />
          )}
          <Space size="small">
            <Switch
              aria-label="Оновити залишки за файлом"
              checked={updateBalances}
              onChange={onUpdateBalances}
            />
            Оновити залишки за файлом
          </Space>
        </Space>
      </Flex>
      <Alert
        type="info"
        showIcon
        title="Операції з файлу збережуться як історія і не змінять залишки — крім вирівнювання."
      />
      {data.duplicates > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`${operations(data.duplicates)} вже імпортовано, їх буде пропущено`}
        />
      )}
      {data.errors.length + data.warnings.length > 0 && (
        <Alert
          type="error"
          showIcon
          title={`Помилок і попереджень у файлі: ${data.errors.length + data.warnings.length}`}
          description={<ErrorList errors={[...data.errors, ...data.warnings]} />}
        />
      )}
      <Segmented<JournalFilter>
        value={filter}
        onChange={onFilter}
        options={Object.entries(journalFilterLabels).map(([value, label]) => ({
          value: value as JournalFilter,
          label,
        }))}
      />
      <Table<JournalProduct>
        rowKey="name"
        size="small"
        loading={loading}
        dataSource={products}
        pagination={{ pageSize: 50, hideOnSinglePage: true, showSizeChanger: false }}
        columns={[
          {
            title: 'Товар',
            key: 'name',
            render: (_, p) => (
              <Space size={4} wrap>
                {p.name}
                {!p.match ? (
                  <Tag color="blue">Новий</Tag>
                ) : p.match.isActive ? (
                  <Tag color="green" title={p.match.name}>
                    Знайдено
                  </Tag>
                ) : p.match.restore ? (
                  <Tag color="gold" title="Картку деактивував відкат імпорту — імпорт її відновить">
                    Буде відновлено
                  </Tag>
                ) : (
                  <Tag title={p.match.name}>Знайдено (видалений)</Tag>
                )}
              </Space>
            ),
          },
          { title: 'Од.', key: 'unit', render: (_, p) => productUnitLabels[p.unit] },
          { title: 'Операцій', key: 'rows', align: 'right', dataIndex: 'rows' },
          {
            title: 'Залишок: зараз → після',
            key: 'after',
            align: 'right',
            render: (_, p) => {
              const after = quantityAfter(p, updateBalances);
              const changed = balanceChanges(p, updateBalances);
              return (
                <span data-testid={`after-${p.name}`}>
                  {formatQuantity(p.currentQuantity, p.unit)} <ArrowRightOutlined />{' '}
                  <Typography.Text type={changed ? 'danger' : undefined} strong={changed}>
                    {formatQuantity(after, p.unit)}
                  </Typography.Text>
                </span>
              );
            },
          },
          {
            title: '',
            key: 'warnings',
            width: 60,
            render: (_, p) => (
              <Space size={4}>
                {p.warnings.map((w) => (
                  <Tooltip key={w} title={journalWarningLabels[w]}>
                    <WarningOutlined
                      aria-label={journalWarningLabels[w]}
                      style={{
                        color: w === 'unit_conflict' ? token.colorError : token.colorWarning,
                      }}
                    />
                  </Tooltip>
                ))}
              </Space>
            ),
          },
        ]}
      />
    </Space>
  );
}
