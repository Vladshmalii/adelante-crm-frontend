import {
  ModalForm,
  ProForm,
  ProFormDateTimePicker,
  ProFormDependency,
  ProFormDigit,
  ProFormSelect,
  ProFormText,
  ProFormTextArea,
} from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { Alert, App, Col, Row } from 'antd';
import type { Dayjs } from 'dayjs';
import { useMemo } from 'react';

import { errorMessage, type Schema } from '@/shared/api';
import { fromPickerDateTime, inSalonTz, toPickerDateTime } from '@/shared/lib';

import { useCreateOperation, useUpdateOperation } from '../api/finances.mutations';
import { cashRegistersQueryOptions, paymentMethodsQueryOptions } from '../api/finances.queries';
import { operationStatusLabels, operationTypeLabels, tagOptions } from '../model/labels';
import { ExpenseCategorySelect } from './ExpenseCategorySelect';
import { OperationHistory } from './OperationHistory';

type Operation = Schema<'OperationOut'>;

interface FormValues {
  type: Schema<'OperationType'>;
  amount: number;
  date: Dayjs;
  category?: string;
  description?: string;
  paymentMethodId?: string;
  cashRegisterId?: string;
  targetCashRegisterId?: string;
  status?: Schema<'OperationStatus'>;
}

interface OperationFormModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Редактирование: тип операции не меняется, остальное — да; справа история операции. */
  operation?: Operation;
}

const blankToNull = (v?: string) => (v?.trim() ? v : null);

/** Поле формы в половину строки (форма без grid: справа колонка истории). */
const Half = ({ children }: { children: React.ReactNode }) => <Col span={12}>{children}</Col>;

export function OperationFormModal({ open, onOpenChange, operation }: OperationFormModalProps) {
  const { message } = App.useApp();
  const create = useCreateOperation();
  const update = useUpdateOperation();
  const { data: methods } = useQuery({ ...paymentMethodsQueryOptions(), enabled: open });
  const { data: registers } = useQuery({ ...cashRegistersQueryOptions(), enabled: open });
  const isEdit = !!operation;

  // Значения по умолчанию (например, «сейчас») фиксируем на момент открытия формы:
  // ProForm не принимает изменение initialValues после инициализации.
  const initialValues = useMemo(
    () =>
      operation
        ? {
            ...operation,
            amount: Number(operation.amount),
            date: toPickerDateTime(operation.date),
            category: operation.category ?? undefined,
            description: operation.description ?? undefined,
            paymentMethodId: operation.paymentMethod?.id ?? undefined,
            cashRegisterId: operation.cashRegister?.id ?? undefined,
            targetCashRegisterId: operation.targetCashRegister?.id ?? undefined,
          }
        : { type: 'income', date: toPickerDateTime(inSalonTz(new Date()).toISOString()) },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- пересчёт только при открытии
    [open, operation],
  );

  // Выключенные кассы и методы не предлагаем, но текущие у операции оставляем в списке.
  const current = new Set(
    [
      operation?.cashRegister?.id,
      operation?.targetCashRegister?.id,
      operation?.paymentMethod?.id,
    ].filter(Boolean),
  );
  const registerOptions = (registers ?? [])
    .filter((r) => r.isActive || current.has(r.id))
    .map((r) => ({ value: r.id, label: r.name }));
  const methodOptions = (methods ?? [])
    .filter((m) => m.isActive || current.has(m.id))
    .map((m) => ({ value: m.id, label: m.name }));

  return (
    <ModalForm<FormValues>
      title={isEdit ? 'Редагувати операцію' : 'Нова операція'}
      open={open}
      onOpenChange={onOpenChange}
      width={isEdit ? 1180 : 640}
      // Даты нужны как Dayjs: в API уходят через пояс салона (fromPickerDateTime).
      dateFormatter={false}
      modalProps={{ destroyOnHidden: true }}
      initialValues={initialValues}
      submitter={{ searchConfig: { submitText: 'Зберегти', resetText: 'Скасувати' } }}
      onFinish={async (v) => {
        try {
          const isTransfer = v.type === 'transfer';
          const common = {
            amount: v.amount,
            date: fromPickerDateTime(v.date),
            category: isTransfer ? null : blankToNull(v.category),
            description: blankToNull(v.description),
          };
          const refs = isTransfer
            ? {
                cashRegisterId: v.cashRegisterId ?? null,
                targetCashRegisterId: v.targetCashRegisterId ?? null,
              }
            : {
                cashRegisterId: v.cashRegisterId ?? null,
                paymentMethodId: v.paymentMethodId ?? null,
              };
          if (operation) {
            await update.mutateAsync({
              id: operation.id,
              body: { ...common, ...refs, status: v.status },
            });
          } else {
            await create.mutateAsync({
              ...common,
              paymentMethodId: null,
              targetCashRegisterId: null,
              ...refs,
              type: v.type,
            });
          }
          message.success(isEdit ? 'Операцію оновлено' : 'Операцію створено');
          return true;
        } catch (error) {
          message.error(errorMessage(error));
          return false;
        }
      }}
    >
      <Row gutter={24}>
        <Col xs={24} lg={isEdit ? 11 : 24}>
          {operation?.receiptId && (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 16 }}
              title="Операцію створено чеком"
              description="Зміни не торкнуться чека: його сума і статус залишаться як були."
            />
          )}
          <Row gutter={16}>
            <Half>
              <ProFormSelect
                name="type"
                label="Тип"
                allowClear={false}
                disabled={isEdit}
                options={tagOptions(operationTypeLabels)}
              />
            </Half>
            <Half>
              <ProFormDigit
                name="amount"
                label="Сума"
                min={0.01}
                fieldProps={{ suffix: '₴', precision: 2 }}
                rules={[{ required: true, message: 'Вкажіть суму' }]}
              />
            </Half>
            <Half>
              <ProFormDateTimePicker
                name="date"
                label="Дата і час"
                fieldProps={{ format: 'DD.MM.YYYY HH:mm', style: { width: '100%' } }}
                rules={[{ required: true, message: 'Вкажіть дату' }]}
              />
            </Half>
            <ProFormDependency name={['type']}>
              {({ type }: { type?: FormValues['type'] }) =>
                type === 'transfer' ? (
                  <>
                    <Half>
                      <ProFormSelect
                        name="cashRegisterId"
                        label="З каси"
                        options={registerOptions}
                        rules={[{ required: true, message: 'Оберіть касу-відправника' }]}
                      />
                    </Half>
                    <Half>
                      <ProFormSelect
                        name="targetCashRegisterId"
                        label="До каси"
                        options={registerOptions}
                        rules={[{ required: true, message: 'Оберіть касу-отримувача' }]}
                      />
                    </Half>
                  </>
                ) : (
                  <>
                    <Half>
                      {type === 'expense' ? (
                        <ProForm.Item name="category" label="Категорія">
                          <ExpenseCategorySelect />
                        </ProForm.Item>
                      ) : (
                        <ProFormText name="category" label="Категорія" />
                      )}
                    </Half>
                    <Half>
                      <ProFormSelect name="cashRegisterId" label="Каса" options={registerOptions} />
                    </Half>
                    <Half>
                      <ProFormSelect
                        name="paymentMethodId"
                        label="Метод оплати"
                        options={methodOptions}
                      />
                    </Half>
                  </>
                )
              }
            </ProFormDependency>
            {isEdit && (
              <Half>
                <ProFormSelect
                  name="status"
                  label="Статус"
                  allowClear={false}
                  options={tagOptions(operationStatusLabels)}
                />
              </Half>
            )}
            <Col span={24}>
              <ProFormTextArea name="description" label="Опис" />
            </Col>
          </Row>
        </Col>
        {operation && (
          <Col xs={24} lg={13}>
            <OperationHistory operationId={operation.id} />
          </Col>
        )}
      </Row>
    </ModalForm>
  );
}
