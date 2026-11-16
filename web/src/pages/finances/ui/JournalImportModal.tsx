import { InboxOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import {
  Alert,
  App,
  Button,
  Descriptions,
  Modal,
  Result,
  Select,
  Space,
  Spin,
  Steps,
  Switch,
  Table,
  Tag,
  Typography,
  Upload,
} from 'antd';
import { useState } from 'react';

import { errorMessage, type Schema } from '@/shared/api';
import { formatDate, formatMoney, pluralUk } from '@/shared/lib';

import {
  type JournalPreview,
  useImportJournal,
  usePreviewJournalImport,
} from '../api/finances.mutations';
import { cashRegistersQueryOptions } from '../api/finances.queries';
import { incomeCategoryLabels, operationTypeLabels } from '../model/labels';

/** «Створити нову» в выборе кассы. */
const NEW = '__new__';

type FileRegister = Schema<'FinanceJournalRegisterOut'>;
type Purpose = Schema<'FinanceJournalPurposeOut'>;

interface JournalImportModalProps {
  open: boolean;
  onClose: () => void;
}

const initialMapping = (preview: JournalPreview) =>
  Object.fromEntries(preview.registers.map((r) => [r.name, r.match?.registerId ?? NEW]));

/** Импорт журнала финансовых операций из Altegio (backend/docs/altegio-finances.md, раздел 4). */
export function JournalImportModal({ open, onClose }: JournalImportModalProps) {
  const { message } = App.useApp();
  const previewJournal = usePreviewJournalImport();
  const importJournal = useImportJournal();
  const { data: registers } = useQuery({ ...cashRegistersQueryOptions(), enabled: open });
  const [step, setStep] = useState(0);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<JournalPreview | null>(null);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [align, setAlign] = useState(true);
  const result = importJournal.data;

  const close = () => {
    setStep(0);
    setFile(null);
    setPreview(null);
    setMapping({});
    setAlign(true);
    previewJournal.reset();
    importJournal.reset();
    onClose();
  };

  const upload = (f: File) => {
    setFile(f);
    previewJournal.mutate(f, {
      onSuccess: (data) => {
        setPreview(data);
        setMapping(initialMapping(data));
        setStep(1);
      },
      onError: (e) => void message.error(errorMessage(e)),
    });
  };

  const submit = () => {
    if (!file || !preview) return;
    importJournal.mutate(
      {
        file,
        options: {
          registers: Object.fromEntries(
            preview.registers.map((r) => [
              r.name,
              mapping[r.name] === NEW ? null : (mapping[r.name] ?? null),
            ]),
          ),
          alignBalances: align,
        },
      },
      {
        onSuccess: () => {
          setStep(3);
        },
        onError: (e) => void message.error(errorMessage(e)),
      },
    );
  };

  const footer = () => {
    if (step === 1)
      return [
        <Button
          key="back"
          onClick={() => {
            setStep(0);
          }}
        >
          Назад
        </Button>,
        <Button
          key="next"
          type="primary"
          onClick={() => {
            setStep(2);
          }}
        >
          Далі
        </Button>,
      ];
    if (step === 2 && preview)
      return [
        <Button
          key="back"
          onClick={() => {
            setStep(1);
          }}
        >
          Назад
        </Button>,
        <Button key="import" type="primary" loading={importJournal.isPending} onClick={submit}>
          Імпортувати {preview.operations}{' '}
          {pluralUk(preview.operations, ['операцію', 'операції', 'операцій'])}
        </Button>,
      ];
    if (step === 3)
      return [
        <Button key="done" type="primary" onClick={close}>
          Готово
        </Button>,
      ];
    return [
      <Button key="cancel" onClick={close}>
        Скасувати
      </Button>,
    ];
  };

  return (
    <Modal
      title="Імпорт журналу з Altegio"
      open={open}
      width={960}
      onCancel={close}
      destroyOnHidden
      mask={{ closable: false }}
      footer={footer()}
    >
      <Steps
        size="small"
        current={step}
        style={{ marginBottom: 24 }}
        items={[
          { title: 'Файл' },
          { title: 'Каси' },
          { title: 'Перевірка' },
          { title: 'Результат' },
        ]}
      />
      {step === 0 && (
        <Spin spinning={previewJournal.isPending}>
          <Typography.Paragraph type="secondary">
            Вивантаження «Фінансові операції» з Altegio (.xls або .xlsx). Спочатку файл буде
            перевірено — нічого не запишеться, доки ви не підтвердите імпорт.
          </Typography.Paragraph>
          <Upload.Dragger
            accept=".xls,.xlsx"
            maxCount={1}
            showUploadList={false}
            beforeUpload={(f) => {
              upload(f);
              return false;
            }}
          >
            <p className="ant-upload-drag-icon">
              <InboxOutlined />
            </p>
            <p className="ant-upload-text">Перетягніть файл сюди або натисніть, щоб обрати</p>
            <p className="ant-upload-hint">{file?.name ?? 'Формат .xls або .xlsx'}</p>
          </Upload.Dragger>
        </Spin>
      )}
      {step === 1 && preview && (
        <RegistersStep
          preview={preview}
          registers={registers ?? []}
          mapping={mapping}
          onMappingChange={(name, value) => {
            setMapping((m) => ({ ...m, [name]: value }));
          }}
          align={align}
          onAlignChange={setAlign}
        />
      )}
      {step === 2 && preview && <ReviewStep preview={preview} />}
      {step === 3 && result && (
        <Result
          status={result.errors.length ? 'warning' : 'success'}
          title={`Імпортовано операцій: ${result.operations}`}
          subTitle={[
            `переказів: ${result.transfers}`,
            `дублів пропущено: ${result.duplicates}`,
            `нових кас: ${result.createdRegisters}`,
            `нових категорій: ${result.createdCategories}`,
            `вирівнювань залишку: ${result.adjustments}`,
          ].join(' · ')}
          extra={result.errors.length > 0 && <ErrorList errors={result.errors} />}
        />
      )}
    </Modal>
  );
}

interface RegistersStepProps {
  preview: JournalPreview;
  registers: Schema<'CashRegisterOut'>[];
  mapping: Record<string, string>;
  onMappingChange: (name: string, value: string) => void;
  align: boolean;
  onAlignChange: (value: boolean) => void;
}

function RegistersStep({
  preview,
  registers,
  mapping,
  onMappingChange,
  align,
  onAlignChange,
}: RegistersStepProps) {
  const options = [
    ...registers.map((r) => ({ value: r.id, label: r.name })),
    { value: NEW, label: 'Створити нову' },
  ];
  const currentOpening = (r: FileRegister) => {
    const id = mapping[r.name];
    return !id || id === NEW ? '0' : (preview.openingBalances[id] ?? '0');
  };
  const chainBroken = preview.registers.filter((r) => r.chainErrors > 0);
  const negative = preview.registers.filter((r) => r.negativeOpening);
  // Предупреждение считано для кассы из автосопоставления; для другой кассы его нет
  const withOwn = preview.registers.filter(
    (r) => r.hasOwnOperationsInPeriod && mapping[r.name] === r.match?.registerId,
  );

  return (
    <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
      <Table<FileRegister>
        rowKey="name"
        size="small"
        pagination={false}
        dataSource={preview.registers}
        columns={[
          { title: 'Каса у файлі', dataIndex: 'name' },
          { title: 'Операцій', dataIndex: 'rows', align: 'right' },
          {
            title: 'На початок',
            key: 'opening',
            align: 'right',
            render: (_, r) => formatMoney(r.fileOpening),
          },
          {
            title: 'На кінець',
            key: 'closing',
            align: 'right',
            render: (_, r) => formatMoney(r.fileClosing),
          },
          {
            title: 'Наша каса',
            key: 'match',
            width: 260,
            render: (_, r) => (
              <Select
                aria-label={`Каса для «${r.name}»`}
                style={{ width: '100%' }}
                value={mapping[r.name]}
                options={options}
                onChange={(value: string) => {
                  onMappingChange(r.name, value);
                }}
              />
            ),
          },
        ]}
      />
      <Space>
        <Switch checked={align} onChange={onAlignChange} aria-label="Вирівняти залишки кас" />
        <span>Вирівняти залишки кас</span>
      </Space>
      {align && (
        <ul style={{ margin: 0 }}>
          {preview.registers.map((r) => (
            <li key={r.name}>
              {r.name}:{' '}
              {r.fileOpening === null
                ? 'залишку у файлі немає — вирівнювання не буде'
                : `зараз ${formatMoney(currentOpening(r))} → буде ${formatMoney(r.fileOpening)} на початок періоду`}
            </li>
          ))}
        </ul>
      )}
      {negative.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title="Відʼємний залишок на початок періоду"
          description={`${negative.map((r) => `${r.name}: ${formatMoney(r.fileOpening)}`).join(', ')}. Залишок буде вирівняно як є — баланс каси збігатиметься з Altegio.`}
        />
      )}
      {chainBroken.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title="Залишки у файлі не сходяться"
          description={chainBroken.map((r) => (
            <div key={r.name}>
              {r.name}: рядки {r.chainErrorRows.slice(0, 20).join(', ')}
              {r.chainErrorRows.length > 20 ? '…' : ''}
            </div>
          ))}
        />
      )}
      {withOwn.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`У касі вже є операції за цей період, можливе подвоєння: ${withOwn.map((r) => r.name).join(', ')}`}
        />
      )}
    </Space>
  );
}

function ReviewStep({ preview }: { preview: JournalPreview }) {
  const total = (type: Purpose['type']) =>
    preview.purposes.filter((p) => p.type === type).reduce((sum, p) => sum + Number(p.amount), 0);

  return (
    <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
      <Descriptions size="small" column={4}>
        <Descriptions.Item label="Період">
          {formatDate(preview.periodFrom)} – {formatDate(preview.periodTo)}
        </Descriptions.Item>
        <Descriptions.Item label="Доходи">{formatMoney(total('income'))}</Descriptions.Item>
        <Descriptions.Item label="Витрати">{formatMoney(total('expense'))}</Descriptions.Item>
        <Descriptions.Item label="Переказів">{preview.transfers}</Descriptions.Item>
      </Descriptions>
      <Table<Purpose>
        rowKey={(p) => `${p.type}:${p.name}`}
        size="small"
        pagination={false}
        scroll={{ y: 320 }}
        dataSource={preview.purposes}
        columns={[
          { title: 'Призначення', dataIndex: 'name' },
          {
            title: 'Тип',
            key: 'type',
            render: (_, p) => (
              <Tag color={operationTypeLabels[p.type].color}>
                {operationTypeLabels[p.type].text}
              </Tag>
            ),
          },
          {
            title: 'Стане',
            key: 'category',
            render: (_, p) => (
              <Space size={4}>
                {incomeCategoryLabels[p.category] ?? p.category}
                {p.newCategory && <Tag color="blue">Нова категорія</Tag>}
              </Space>
            ),
          },
          { title: 'Операцій', dataIndex: 'rows', align: 'right' },
          {
            title: 'Сума',
            key: 'amount',
            align: 'right',
            render: (_, p) => formatMoney(p.amount),
          },
        ]}
      />
      <Alert
        type="info"
        showIcon
        title="Операції потраплять у баланси кас і дашборд, але не у звіти по майстрах і послугах"
      />
      {preview.duplicates > 0 && (
        <Alert
          type="info"
          showIcon
          title={`Уже є в системі — буде пропущено рядків: ${preview.duplicates}`}
        />
      )}
      {preview.errors.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title={`Рядків з помилками: ${preview.errors.length} — їх буде пропущено`}
          description={<ErrorList errors={preview.errors} />}
        />
      )}
    </Space>
  );
}

function ErrorList({ errors }: { errors: string[] }) {
  return (
    <ul style={{ margin: 0, maxHeight: 200, overflow: 'auto', textAlign: 'left' }}>
      {errors.map((e, i) => (
        <li key={i}>{e}</li>
      ))}
    </ul>
  );
}
