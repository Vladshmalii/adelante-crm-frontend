import {
  ExclamationCircleOutlined,
  InboxOutlined,
  InfoCircleOutlined,
  TagOutlined,
  TeamOutlined,
} from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import {
  Alert,
  App,
  Button,
  Checkbox,
  Collapse,
  Flex,
  Modal,
  Radio,
  Result,
  Segmented,
  Select,
  Space,
  Spin,
  Steps,
  Table,
  Tag,
  Tooltip,
  Typography,
  Upload,
} from 'antd';
import { useMemo, useState } from 'react';

import { errorMessage } from '@/shared/api';
import { formatMoney, pluralUk } from '@/shared/lib';
import { personName, staffRefQueryOptions } from '@/shared/refs';

import {
  useAfterAltegioImport,
  useCommitAltegioImport,
  usePreviewAltegioImport,
} from '../api/altegio';
import {
  type AltegioImportOptions,
  type AltegioImportResult,
  type AltegioMaster,
  type AltegioPreview,
  type AltegioService,
  filterServices,
  groupServices,
  initialOptions,
  isArchived,
  mappedCount,
  type ServiceFilter,
  serviceFilterLabels,
  serviceMasters,
  summarize,
  warningLabels,
} from '../model/altegio-import';

const SERVICES_FORMS = ['послуга', 'послуги', 'послуг'] as const;
/** «Імпортувати 1 послугу» — знахідний відмінок. */
const SERVICES_ACCUSATIVE = ['послугу', 'послуги', 'послуг'] as const;
const NOT_LINKED = '__none__';

interface AltegioImportModalProps {
  onClose: () => void;
}

/**
 * Импорт услуг из Altegio: файл → майстри → перевірка → результат
 * (backend/docs/altegio-services.md, §5). Монтируется только открытым: закрытие сбрасывает
 * состояние, а до шага 4 в базе ничего не меняется.
 */
export function AltegioImportModal({ onClose }: AltegioImportModalProps) {
  const { message } = App.useApp();
  const previewMutation = usePreviewAltegioImport();
  const commit = useCommitAltegioImport();
  const afterImport = useAfterAltegioImport();
  const [step, setStep] = useState(0);
  const [file, setFile] = useState<File | null>(null);
  const [options, setOptions] = useState<AltegioImportOptions | null>(null);
  const [result, setResult] = useState<AltegioImportResult | null>(null);
  const { data: staff = [], isPending: staffLoading } = useQuery(staffRefQueryOptions('master'));
  const names = useMemo(() => new Map(staff.map((s) => [s.id, personName(s)])), [staff]);

  const preview = previewMutation.data;
  const summary = preview && options ? summarize(preview, options.skipCategories) : null;

  const choose = (f: File) => {
    setFile(f);
    setOptions(null);
    previewMutation.mutate(f, {
      onSuccess: (data) => {
        setOptions(initialOptions(data));
      },
    });
  };

  const close = () => {
    if (result) void afterImport();
    onClose();
  };

  const runImport = () => {
    if (!file || !options) return;
    commit.mutate(
      { file, options },
      {
        onSuccess: (data) => {
          setResult(data);
          setStep(3);
        },
        onError: (e) => void message.error(errorMessage(e)),
      },
    );
  };

  const footer =
    step === 3 ? (
      <Button type="primary" onClick={close}>
        Готово
      </Button>
    ) : (
      <Space>
        {step === 0 ? (
          <Button onClick={close}>Скасувати</Button>
        ) : (
          <Button
            onClick={() => {
              setStep(step - 1);
            }}
          >
            Назад
          </Button>
        )}
        {step < 2 ? (
          <Button
            type="primary"
            disabled={!preview || !options}
            onClick={() => {
              setStep(step + 1);
            }}
          >
            Далі
          </Button>
        ) : (
          <Button
            type="primary"
            disabled={!summary?.total}
            loading={commit.isPending}
            onClick={runImport}
          >
            Імпортувати {summary?.total ?? 0} {pluralUk(summary?.total ?? 0, SERVICES_ACCUSATIVE)}
          </Button>
        )}
      </Space>
    );

  return (
    <Modal
      open
      width={960}
      title="Імпорт послуг з Altegio"
      onCancel={close}
      footer={footer}
      mask={{ closable: false }}
    >
      <Steps
        size="small"
        current={step}
        style={{ marginBottom: 24 }}
        items={[
          { title: 'Файл' },
          { title: 'Майстри' },
          { title: 'Перевірка' },
          { title: 'Результат' },
        ]}
      />
      {step === 0 && (
        <FileStep
          file={file}
          loading={previewMutation.isPending}
          error={previewMutation.error}
          preview={preview}
          onChoose={choose}
        />
      )}
      {step === 1 && preview && options && (
        <MastersStep
          preview={preview}
          masters={options.masters}
          staffOptions={staff.map((s) => ({ value: s.id, label: personName(s) }))}
          staffLoading={staffLoading}
          onChange={(masters) => {
            setOptions({ ...options, masters });
          }}
        />
      )}
      {step === 2 && preview && options && summary && (
        <ReviewStep
          preview={preview}
          options={options}
          summary={summary}
          names={names}
          onChange={setOptions}
        />
      )}
      {step === 3 && result && <ResultStep result={result} />}
    </Modal>
  );
}

// --- Шаг 1: файл -----------------------------------------------------------------------

function FileStep(props: {
  file: File | null;
  loading: boolean;
  error: unknown;
  preview: AltegioPreview | undefined;
  onChoose: (file: File) => void;
}) {
  const { file, loading, error, preview } = props;
  return (
    <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
      <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
        В Altegio: «Послуги» → «Експорт в Excel». Послуги шукаються за ID з попереднього імпорту,
        потім за назвою: знайдені оновлюються, решта створюються. Ціни та тривалість беруться з
        рядка «За замовчуванням». До кроку «Результат» нічого не змінюється.
      </Typography.Paragraph>
      <Upload.Dragger
        accept=".xls,.xlsx"
        maxCount={1}
        showUploadList={false}
        beforeUpload={(f) => {
          props.onChoose(f);
          return false;
        }}
      >
        <p className="ant-upload-drag-icon">
          <InboxOutlined />
        </p>
        <p className="ant-upload-text">
          {file ? file.name : 'Перетягніть файл сюди або натисніть, щоб обрати'}
        </p>
        <p className="ant-upload-hint">Формат .xls або .xlsx</p>
      </Upload.Dragger>
      {loading && (
        <Flex justify="center">
          <Spin description="Читаємо файл…" />
        </Flex>
      )}
      {!loading && error != null && <Alert type="error" showIcon title={errorMessage(error)} />}
      {!loading && preview && (
        <Alert
          type={preview.errors.length ? 'warning' : 'success'}
          showIcon
          title={`У файлі ${preview.services.length} ${pluralUk(preview.services.length, SERVICES_FORMS)}, ${preview.categories.length} категорій, ${preview.masters.length} ID майстрів`}
          description={
            preview.errors.length
              ? `Рядків з помилками: ${preview.errors.length} — їх видно на кроці «Перевірка»`
              : undefined
          }
        />
      )}
    </Space>
  );
}

// --- Шаг 2: мастера --------------------------------------------------------------------

function MastersStep(props: {
  preview: AltegioPreview;
  masters: AltegioImportOptions['masters'];
  staffOptions: { value: string; label: string }[];
  staffLoading: boolean;
  onChange: (masters: AltegioImportOptions['masters']) => void;
}) {
  const { preview, masters } = props;
  const selectOptions = [{ value: NOT_LINKED, label: "Не прив'язувати" }, ...props.staffOptions];
  return (
    <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
      <Flex justify="space-between" align="baseline" gap={16}>
        <Typography.Text type="secondary">
          У файлі майстри — лише числові ID. Оберіть, хто це у нас, за послугами та категоріями.
          Один наш майстер може відповідати кільком ID. Зіставлення запам&apos;ятовується для
          наступних імпортів.
        </Typography.Text>
        <Typography.Text strong style={{ whiteSpace: 'nowrap' }}>
          Зіставлено {mappedCount(masters)} з {preview.masters.length}
        </Typography.Text>
      </Flex>
      <Table<AltegioMaster>
        rowKey="externalId"
        size="small"
        pagination={false}
        scroll={{ y: 420 }}
        dataSource={preview.masters}
        columns={[
          { title: 'ID в Altegio', dataIndex: 'externalId', width: 130 },
          {
            title: 'Послуги',
            key: 'services',
            render: (_, m) => (
              <Space orientation="vertical" size={0}>
                <span>
                  {m.servicesCount} {pluralUk(m.servicesCount, SERVICES_FORMS)}
                </span>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {m.sampleServices.join(', ')}
                </Typography.Text>
              </Space>
            ),
          },
          {
            title: 'Категорії',
            key: 'categories',
            render: (_, m) => (
              <Space size={[0, 4]} wrap>
                {m.categories.map((c) => (
                  <Tag key={c}>{c}</Tag>
                ))}
              </Space>
            ),
          },
          {
            title: 'Наш майстер',
            key: 'master',
            width: 240,
            render: (_, m) => (
              <Select
                aria-label={`Майстер для ID ${m.externalId}`}
                showSearch={{ optionFilterProp: 'label' }}
                style={{ width: '100%' }}
                loading={props.staffLoading}
                value={masters[m.externalId] ?? NOT_LINKED}
                options={selectOptions}
                onChange={(value: string) => {
                  props.onChange({
                    ...masters,
                    [m.externalId]: value === NOT_LINKED ? null : value,
                  });
                }}
              />
            ),
          },
        ]}
      />
    </Space>
  );
}

// --- Шаг 3: проверка -------------------------------------------------------------------

interface GroupRow {
  key: string;
  name: string;
  skipped: boolean;
  count: number;
  children: ServiceRow[];
}
interface ServiceRow {
  key: string;
  service: AltegioService;
  skipped: boolean;
}
type ReviewRow = GroupRow | ServiceRow;
const isGroup = (row: ReviewRow): row is GroupRow => 'children' in row;

function ReviewStep(props: {
  preview: AltegioPreview;
  options: AltegioImportOptions;
  summary: ReturnType<typeof summarize>;
  names: Map<string, string>;
  onChange: (options: AltegioImportOptions) => void;
}) {
  const { preview, options, summary, names } = props;
  const [filter, setFilter] = useState<ServiceFilter>('all');
  const skipped = new Set(options.skipCategories);

  const rows: GroupRow[] = groupServices(
    filterServices(preview.services, filter),
    options.skipCategories,
  ).map((block) => ({
    key: `category:${block.name}`,
    name: block.name,
    skipped: block.skipped,
    count: block.services.length,
    children: block.services.map((s) => ({
      key: s.externalId,
      service: s,
      skipped: block.skipped || isArchived(s),
    })),
  }));
  const withOverrides = preview.services.filter((s) => s.masterOverrides.length > 0);
  const masterName = (externalId: string) => {
    const id = options.masters[externalId];
    return (id && names.get(id)) ?? `ID ${externalId}`;
  };

  return (
    <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
      {preview.errors.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`Рядки з помилками пропускаються (${preview.errors.length})`}
          description={
            <ul style={{ margin: 0, paddingLeft: 20, maxHeight: 120, overflow: 'auto' }}>
              {preview.errors.map((e, i) => (
                <li key={i}>{e}</li>
              ))}
            </ul>
          }
        />
      )}
      <Flex gap={24} wrap align="center">
        <Space>
          <Typography.Text>Ціна:</Typography.Text>
          <Radio.Group
            value={options.priceSource}
            onChange={(e) => {
              props.onChange({ ...options, priceSource: e.target.value as 'from' | 'to' });
            }}
            options={[
              { value: 'from', label: 'від' },
              { value: 'to', label: 'до' },
            ]}
          />
        </Space>
        <Typography.Text strong>
          Буде створено {summary.created} · оновлено {summary.updated} · пропущено {summary.skipped}{' '}
          · нових категорій {summary.newCategories}
        </Typography.Text>
      </Flex>
      <Flex gap={8} wrap>
        {preview.categories.map((c) => (
          <Checkbox
            key={c.name}
            checked={!skipped.has(c.name)}
            onChange={(e) => {
              const next = e.target.checked
                ? options.skipCategories.filter((n) => n !== c.name)
                : [...options.skipCategories, c.name];
              props.onChange({ ...options, skipCategories: next });
            }}
          >
            {c.name} <Typography.Text type="secondary">{c.servicesCount}</Typography.Text>
            {c.looksLikeMaterials && (
              <Tooltip title="Майже всі позиції з нульовою тривалістю — схоже на матеріали, а не послуги">
                <Tag color="orange" style={{ marginLeft: 6 }}>
                  схоже на матеріали
                </Tag>
              </Tooltip>
            )}
          </Checkbox>
        ))}
      </Flex>
      <Segmented<ServiceFilter>
        value={filter}
        onChange={setFilter}
        options={Object.entries(serviceFilterLabels).map(([value, label]) => ({
          value: value as ServiceFilter,
          label,
        }))}
      />
      <Table<ReviewRow>
        size="small"
        pagination={false}
        scroll={{ y: 360 }}
        dataSource={rows}
        expandable={{ expandedRowKeys: rows.map((r) => r.key), showExpandColumn: false }}
        onRow={(row) => ({ style: row.skipped ? { opacity: 0.45 } : undefined })}
        columns={[
          {
            title: 'Послуга',
            key: 'name',
            render: (_, row) =>
              isGroup(row) ? (
                <Space>
                  <Typography.Text strong>{row.name}</Typography.Text>
                  <Typography.Text type="secondary">{row.count}</Typography.Text>
                </Space>
              ) : (
                <ServiceName service={row.service} />
              ),
          },
          {
            title: 'Тривалість',
            key: 'duration',
            width: 100,
            align: 'right',
            render: (_, row) =>
              isGroup(row)
                ? null
                : `${row.service.durationMinutes || options.zeroDurationMinutes} хв`,
          },
          {
            title: 'Ціна',
            key: 'price',
            width: 150,
            align: 'right',
            render: (_, row) =>
              isGroup(row) ? null : <Price service={row.service} options={options} />,
          },
          {
            title: 'Майстри',
            key: 'masters',
            render: (_, row) => {
              if (isGroup(row)) return null;
              const { ids, unmapped } = serviceMasters(row.service, options.masters);
              return (
                <Space size={[0, 4]} wrap>
                  {ids.map((id) => (
                    <Tag key={id}>{names.get(id) ?? id}</Tag>
                  ))}
                  {unmapped > 0 && (
                    <Typography.Text type="secondary">
                      +{unmapped} без прив&apos;язки
                    </Typography.Text>
                  )}
                </Space>
              );
            },
          },
          {
            title: '',
            key: 'warnings',
            width: 72,
            render: (_, row) =>
              isGroup(row) ? null : (
                <Space size={4}>
                  {row.service.warnings.map((w) => (
                    <Tooltip key={w} title={warningLabels[w]}>
                      <span aria-label={warningLabels[w]}>{warningIcon[w]}</span>
                    </Tooltip>
                  ))}
                </Space>
              ),
          },
        ]}
      />
      {withOverrides.length > 0 && (
        <Collapse
          size="small"
          items={[
            {
              key: 'overrides',
              label: `Індивідуальні ціни майстрів не переносяться (${withOverrides.length} ${pluralUk(withOverrides.length, SERVICES_FORMS)})`,
              children: (
                <ul style={{ margin: 0, paddingLeft: 20, maxHeight: 240, overflow: 'auto' }}>
                  {withOverrides.map((s) => (
                    <li key={s.externalId}>
                      <Typography.Text strong>{s.name}</Typography.Text>
                      <ul style={{ paddingLeft: 20 }}>
                        {s.masterOverrides.map((o, i) => (
                          <li key={i}>
                            {o.masterExternalIds.map(masterName).join(', ')} —{' '}
                            {priceText(o.priceFrom, o.priceTo)}, {o.durationMinutes} хв
                          </li>
                        ))}
                      </ul>
                    </li>
                  ))}
                </ul>
              ),
            },
          ]}
        />
      )}
    </Space>
  );
}

const warningIcon: Record<AltegioService['warnings'][number], React.ReactNode> = {
  zero_duration: <ExclamationCircleOutlined style={{ color: '#faad14' }} />,
  price_range: <TagOutlined style={{ color: '#8c8c8c' }} />,
  online_name_differs: <InfoCircleOutlined style={{ color: '#8c8c8c' }} />,
  master_overrides: <TeamOutlined style={{ color: '#8c8c8c' }} />,
};

const priceText = (from: string, to: string) =>
  from === to ? formatMoney(from) : `${formatMoney(from)} – ${formatMoney(to)}`;

function ServiceName({ service }: { service: AltegioService }) {
  const { match } = service;
  return (
    <Space size={6}>
      <span>{service.name}</span>
      {match?.archived ? (
        <Tooltip
          title={`Послуга «${match.name}» в архіві — імпорт її не змінить і не створить нову`}
        >
          <Tag>В архіві — пропуск</Tag>
        </Tooltip>
      ) : match ? (
        <Tooltip title={`Оновить послугу «${match.name}»`}>
          <Tag color="blue">Оновлення</Tag>
        </Tooltip>
      ) : (
        <Tag color="green">Нова</Tag>
      )}
    </Space>
  );
}

/** Цена, которая перенесётся; диапазон из файла — серым рядом. */
function Price({ service, options }: { service: AltegioService; options: AltegioImportOptions }) {
  const price = options.priceSource === 'to' ? service.priceTo : service.priceFrom;
  return (
    <Space orientation="vertical" size={0} style={{ alignItems: 'flex-end' }}>
      <span>{formatMoney(price)}</span>
      {service.priceFrom !== service.priceTo && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {priceText(service.priceFrom, service.priceTo)}
        </Typography.Text>
      )}
    </Space>
  );
}

// --- Шаг 4: результат ------------------------------------------------------------------

function ResultStep({ result }: { result: AltegioImportResult }) {
  return (
    <Result
      status={result.errors.length ? 'warning' : 'success'}
      title="Імпорт завершено"
      subTitle={`Створено ${result.createdServices} · оновлено ${result.updatedServices} · пропущено ${result.skippedServices}${result.archivedServices ? ` (з них в архіві ${result.archivedServices})` : ''} · нових категорій ${result.createdCategories} · прив'язок майстрів ${result.linkedMasters}`}
    >
      {result.errors.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`Помилки (${result.errors.length})`}
          description={
            <ul style={{ margin: 0, paddingLeft: 20, maxHeight: 200, overflow: 'auto' }}>
              {result.errors.map((e, i) => (
                <li key={i}>{e}</li>
              ))}
            </ul>
          }
        />
      )}
    </Result>
  );
}
