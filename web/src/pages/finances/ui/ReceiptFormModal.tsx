import {
  ModalForm,
  ProForm,
  ProFormDateTimePicker,
  ProFormDependency,
  ProFormDigit,
  ProFormList,
  ProFormRadio,
  ProFormSelect,
  ProFormText,
  type ProFormInstance,
} from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { Alert, App, Select, Spin } from 'antd';
import type { Dayjs } from 'dayjs';
import { useEffect, useMemo, useRef, useState } from 'react';

import { api, errorMessage, type Schema, unwrap } from '@/shared/api';
import {
  formatDateTime,
  formatMoney,
  formatPhone,
  fromPickerDateTime,
  inSalonTz,
  toOptions,
  toPickerDateTime,
  useDebouncedValue,
} from '@/shared/lib';
import { QueryErrorAlert } from '@/shared/ui';
import {
  CertificateCodeField,
  CertificateSalePicker,
  type CertificateSaleItem,
  SoldCertificatesModal,
  templateIdsOf,
} from '@/widgets/certificates';
import {
  CheckoutSummary,
  checkPayments,
  methodAvailable,
  methodOptionLabel,
  newOperationKey,
  type PaymentPart,
  PaymentWarnings,
  recordCheckoutQueryOptions,
  saleCheckoutQueryOptions,
} from '@/widgets/loyalty';
import {
  type SubscriptionSaleItem,
  SubscriptionSalePicker,
  subscriptionsBody,
  subscriptionTypeIdsOf,
} from '@/widgets/subscriptions';
import {
  ProductSalePicker,
  type ProductSaleItem,
  productsBody,
  useDebouncedProductParams,
} from '@/widgets/product-sale';

import { useCreateReceipt } from '../api/finances.mutations';
import { paymentMethodsQueryOptions, unpaidRecordsQueryOptions } from '../api/finances.queries';
import { receiptSourceLabels } from '../model/labels';

type RecordItem = Schema<'RecordOut'>;

interface FormValues {
  kind: 'sale' | 'visit';
  recordId?: string;
  clientId?: string;
  clientName?: string;
  date: Dayjs;
  source: Schema<'ReceiptSource'>;
  payments: PaymentPart[];
}

interface ReceiptFormModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

const recordLabel = (r: RecordItem) =>
  [r.client?.name, r.services.map((s) => s.name).join(', '), formatDateTime(r.startAt)]
    .filter(Boolean)
    .join(' · ');

/**
 * Чек: продажа товаров без записи или оплата завершённого визита (`recordId`). Итог считает
 * сервер (предпросмотр): у продажи — от выбранных товаров со скидкой клиента или карты, у визита —
 * с бонусными услугами и скидкой. Сумма оплат = итог; способы — как у оплаты визита, включая
 * «Особовий рахунок» (для продажи нужен клиент) и «Кешбек». «+ Товар» — продажа со склада; ручной
 * суммы «Продано» в форме нет (product-sales.md, раздел 9): продажа мимо склада разводит деньги и
 * остатки. «+ Сертифікат» — подарочные сертификаты; продажа может состоять из одних них; после — коды.
 * «+ Абонемент» — только клиенту: без клиента кнопка «Створити» неактивна с подсказкой.
 */
export function ReceiptFormModal({ open, onOpenChange }: ReceiptFormModalProps) {
  const { message } = App.useApp();
  const create = useCreateReceipt();
  const formRef = useRef<ProFormInstance<FormValues>>(undefined);
  const [key, setKey] = useState(newOperationKey);
  const [kind, setKind] = useState<FormValues['kind']>('sale');
  const [recordQuery, setRecordQuery] = useState('');
  const [clientQuery, setClientQuery] = useState('');
  const debouncedRecordQuery = useDebouncedValue(recordQuery);
  const debouncedClientQuery = useDebouncedValue(clientQuery);
  const [recordId, setRecordId] = useState<string>();
  const [clientId, setClientId] = useState<string>();
  const [bonusIds, setBonusIds] = useState<string[]>([]);
  const [debtConfirmed, setDebtConfirmed] = useState(false);
  const [certificates, setCertificates] = useState<CertificateSaleItem[]>([]);
  const certificateIds = templateIdsOf(certificates);
  const [products, setProducts] = useState<ProductSaleItem[]>([]);
  const [subscriptions, setSubscriptions] = useState<SubscriptionSaleItem[]>([]);
  // Абонемент именной: в продаже без записи без клиента его не продать (422)
  const needsClient = kind === 'sale' && subscriptions.length > 0 && !clientId;
  const subscriptionTypeIds = needsClient ? [] : subscriptionTypeIdsOf(subscriptions);
  const productParams = useDebouncedProductParams(products);
  const [sold, setSold] = useState<{
    receiptId: string;
    client: { id: string; name: string } | null;
  }>();

  const { data: methods = [] } = useQuery({ ...paymentMethodsQueryOptions(), enabled: open });
  const { data: unpaid, isFetching: recordsLoading } = useQuery({
    ...unpaidRecordsQueryOptions(debouncedRecordQuery),
    enabled: open && kind === 'visit',
  });
  const clients = useQuery({
    queryKey: ['clients', 'picker', debouncedClientQuery],
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/admin/v1/clients', {
          params: { query: { query: debouncedClientQuery || undefined, perPage: 20 } },
          signal,
        }),
      ).data,
    enabled: open && kind === 'sale',
    staleTime: 30_000,
  });
  const visitCheckout = useQuery({
    ...recordCheckoutQueryOptions(
      recordId ?? '',
      bonusIds,
      certificateIds,
      productParams,
      subscriptionTypeIds,
    ),
    enabled: open && kind === 'visit' && !!recordId,
  });
  const saleCheckout = useQuery({
    ...saleCheckoutQueryOptions(clientId, certificateIds, productParams, subscriptionTypeIds),
    enabled:
      open &&
      kind === 'sale' &&
      productParams.length + certificateIds.length + subscriptionTypeIds.length > 0,
  });
  const checkout = kind === 'visit' ? visitCheckout : saleCheckout;
  // Запрос продажи выключен, пока ничего не выбрано; его кеш не должен оставаться итогом
  const hasSelection =
    kind === 'visit'
      ? !!recordId
      : products.length + certificates.length + subscriptionTypeIds.length > 0;
  const preview = hasSelection ? checkout.data : undefined;
  const total = preview ? Number(preview.total) : undefined;

  // Итог изменился — одна строка оплаты подстраивается под него
  useEffect(() => {
    if (total === undefined) return;
    const parts = formRef.current?.getFieldValue('payments') as PaymentPart[] | undefined;
    if (!parts || parts.length <= 1) {
      formRef.current?.setFieldsValue({
        payments: total > 0 ? [{ ...parts?.[0], amount: total }] : [],
      });
    }
  }, [total]);

  const methodType = (id: string | undefined) => methods.find((m) => m.id === id)?.type;
  const methodOptions = methods
    .filter((m) => m.isActive)
    .filter((m) => !['account', 'certificate'].includes(m.type) || kind === 'visit' || !!clientId)
    .filter((m) => methodAvailable(m, preview))
    .map((m) => ({ value: m.id, label: methodOptionLabel(m, preview) }));

  // «Сейчас» фиксируем на момент открытия: ProForm не принимает смену initialValues.
  const initialValues = useMemo(
    () => ({
      kind: 'sale' as const,
      source: 'web' as const,
      date: toPickerDateTime(inSalonTz(new Date()).toISOString()),
      payments: [{}],
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- пересчёт только при открытии
    [open],
  );

  const reset = () => {
    setKind('sale');
    setRecordId(undefined);
    setClientId(undefined);
    setBonusIds([]);
    setDebtConfirmed(false);
    setCertificates([]);
    setProducts([]);
    setSubscriptions([]);
    setRecordQuery('');
    setClientQuery('');
  };

  return (
    <>
      <ModalForm<FormValues>
        title="Новий чек"
        open={open}
        onOpenChange={(value) => {
          if (value) setKey(newOperationKey());
          else reset();
          onOpenChange(value);
        }}
        formRef={formRef}
        width={640}
        // Даты нужны как Dayjs: в API уходят через пояс салона (fromPickerDateTime).
        dateFormatter={false}
        modalProps={{ destroyOnHidden: true }}
        initialValues={initialValues}
        submitter={{
          searchConfig: { submitText: 'Створити', resetText: 'Скасувати' },
          submitButtonProps: { disabled: !preview || needsClient },
        }}
        onFinish={async (v) => {
          if (!preview || needsClient) return false;
          if (checkPayments(v.payments, methodType, preview).debt > 0 && !debtConfirmed) {
            message.warning('Підтвердіть запис у борг');
            return false;
          }
          const payments = v.payments.map((p) => ({
            paymentMethodId: p.paymentMethodId ?? '',
            amount: p.amount ?? 0,
            certificateCode:
              methodType(p.paymentMethodId) === 'certificate' ? p.certificateCode : null,
          }));
          try {
            const isVisit = v.kind === 'visit';
            const receipt = await create.mutateAsync({
              key,
              body: {
                ...(isVisit
                  ? { recordId: v.recordId, bonusRecordServiceIds: bonusIds }
                  : {
                      clientId: v.clientId ?? null,
                      clientName: !v.clientId && v.clientName?.trim() ? v.clientName : null,
                    }),
                expectedTotal: preview.total,
                date: fromPickerDateTime(v.date),
                source: v.source,
                payments,
                certificates,
                products: productsBody(products),
                subscriptions: subscriptionsBody(subscriptions),
              },
            });
            message.success(isVisit ? 'Візит оплачено' : 'Чек створено');
            if (certificates.length) {
              setSold({
                receiptId: receipt.id,
                client:
                  receipt.client?.id && receipt.client.name
                    ? { id: receipt.client.id, name: receipt.client.name }
                    : null,
              });
            }
            return true;
          } catch (error) {
            message.error(errorMessage(error));
            void checkout.refetch();
            return false;
          }
        }}
      >
        <ProFormRadio.Group
          name="kind"
          radioType="button"
          options={[
            { value: 'sale', label: 'Продаж' },
            { value: 'visit', label: 'Оплата візиту' },
          ]}
          fieldProps={{
            onChange: (e) => {
              setKind(e.target.value as FormValues['kind']);
              setRecordId(undefined);
              setBonusIds([]);
              setDebtConfirmed(false);
              formRef.current?.setFieldsValue({ recordId: undefined, payments: [{}] });
            },
          }}
        />
        {kind === 'visit' ? (
          <ProForm.Item
            name="recordId"
            label="Візит"
            tooltip="Завершені й неоплачені візити"
            rules={[{ required: true, message: 'Оберіть візит' }]}
          >
            <Select
              showSearch={{ filterOption: false, onSearch: setRecordQuery }}
              placeholder="Клієнт: ім’я або телефон"
              loading={recordsLoading}
              notFoundContent={recordsLoading ? 'Шукаємо…' : 'Неоплачених візитів немає'}
              options={(unpaid ?? []).map((r) => ({ value: r.id, label: recordLabel(r) }))}
              onChange={(id: string) => {
                setRecordId(id);
                setBonusIds([]);
              }}
            />
          </ProForm.Item>
        ) : (
          <>
            <ProForm.Item
              name="clientId"
              label="Клієнт"
              tooltip="Для знижки, кешбеку й оплати з рахунку"
            >
              <Select
                allowClear
                showSearch={{ filterOption: false, onSearch: setClientQuery }}
                placeholder="Ім’я, телефон або номер картки"
                loading={clients.isFetching}
                options={(clients.data ?? []).map((c) => ({
                  value: c.id,
                  label: `${[c.firstName, c.lastName].filter(Boolean).join(' ')} · ${formatPhone(c.phone)}`,
                }))}
                onChange={(id?: string) => {
                  setClientId(id);
                }}
              />
            </ProForm.Item>
            <ProFormDependency name={['clientId']}>
              {({ clientId: selected }: { clientId?: string }) =>
                !selected && (
                  <ProFormText name="clientName" label="Ім’я покупця" placeholder="Необов'язково" />
                )
              }
            </ProFormDependency>
          </>
        )}
        <ProductSalePicker value={products} onChange={setProducts} />
        <CertificateSalePicker value={certificates} onChange={setCertificates} />
        <SubscriptionSalePicker value={subscriptions} onChange={setSubscriptions} />
        {needsClient && (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            title="Абонемент продається лише клієнту — оберіть клієнта, щоб створити чек"
          />
        )}
        <QueryErrorAlert error={checkout.error} onRetry={() => void checkout.refetch()} />
        {preview ? (
          <CheckoutSummary
            checkout={preview}
            bonusIds={bonusIds}
            onBonusChange={kind === 'visit' ? setBonusIds : undefined}
          />
        ) : (
          checkout.isFetching && <Spin style={{ display: 'block', marginBottom: 16 }} />
        )}
        <ProFormDateTimePicker
          name="date"
          label="Дата і час"
          fieldProps={{ format: 'DD.MM.YYYY HH:mm', style: { width: '100%' } }}
        />
        <ProFormSelect
          name="source"
          label="Джерело"
          allowClear={false}
          options={toOptions(receiptSourceLabels)}
        />
        <ProFormList
          name="payments"
          label="Оплати"
          min={total === 0 ? 0 : 1}
          creatorButtonProps={{ creatorButtonText: 'Додати оплату' }}
          rules={[
            {
              validator: (_, value?: PaymentPart[]) => {
                if (!preview) return Promise.reject(new Error('Дочекайтеся розрахунку суми'));
                const check = checkPayments(value, methodType, preview);
                if (check.difference !== 0) {
                  return Promise.reject(
                    new Error(`Сума оплат має дорівнювати ${formatMoney(preview.total)}`),
                  );
                }
                if (check.bonusOverLimit) {
                  return Promise.reject(
                    new Error(
                      `Кешбеком — не більше ${formatMoney(preview.cashback?.maxPayment ?? 0)}`,
                    ),
                  );
                }
                if (check.certificatesNotByRegister) {
                  return Promise.reject(new Error('Сертифікати — лише касовими способами'));
                }
                return Promise.resolve();
              },
            },
          ]}
        >
          <ProFormSelect
            name="paymentMethodId"
            placeholder="Метод оплати"
            width="md"
            options={methodOptions}
            rules={[{ required: true, message: 'Оберіть метод' }]}
          />
          <ProFormDigit
            name="amount"
            placeholder="Сума"
            width="xs"
            min={0.01}
            fieldProps={{ suffix: '₴', precision: 2 }}
            rules={[{ required: true, message: 'Сума' }]}
          />
          <ProFormDependency name={['paymentMethodId']}>
            {({ paymentMethodId }: { paymentMethodId?: string }) =>
              methodType(paymentMethodId) === 'certificate' && (
                <ProForm.Item
                  name="certificateCode"
                  rules={[{ required: true, message: 'Код сертифіката' }]}
                >
                  <CertificateCodeField
                    context={
                      kind === 'visit'
                        ? {
                            recordId,
                            bonusRecordServiceIds: bonusIds,
                            clientId: preview?.clientId ?? undefined,
                            products: productsBody(products),
                          }
                        : { clientId, products: productsBody(products) }
                    }
                  />
                </ProForm.Item>
              )
            }
          </ProFormDependency>
        </ProFormList>
        <ProFormDependency name={['payments']}>
          {({ payments }: { payments?: PaymentPart[] }) =>
            preview && (
              <PaymentWarnings
                check={checkPayments(payments, methodType, preview)}
                debtConfirmed={debtConfirmed}
                onDebtConfirm={setDebtConfirmed}
              />
            )
          }
        </ProFormDependency>
      </ModalForm>
      <SoldCertificatesModal
        receiptId={sold?.receiptId ?? null}
        client={sold?.client}
        onClose={() => {
          setSold(undefined);
        }}
      />
    </>
  );
}
