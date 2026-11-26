import { useMutation, useQueryClient } from '@tanstack/react-query';

import { api, type Schema, unwrap } from '@/shared/api';
import { saveBlob } from '@/shared/lib';
import { importKeys } from '@/widgets/import-history';

import { financesKeys } from './finances.queries';

/**
 * Любое изменение в финансах двигает балансы касс и дашборд — сбрасываем весь раздел.
 * Чек с `recordId` меняет и статус оплаты записи, поэтому сбрасываем и записи.
 */
function useInvalidateFinances() {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: financesKeys.all }),
      queryClient.invalidateQueries({ queryKey: ['records'] }),
      // Чек со счёта / кешбэком и отмена чека меняют счета и карты клиента
      queryClient.invalidateQueries({ queryKey: ['loyalty'] }),
      queryClient.invalidateQueries({ queryKey: ['clients'] }),
      // Продажа и погашение сертификатов
      queryClient.invalidateQueries({ queryKey: ['certificates'] }),
    ]);
}

/** Чек и его отмена двигают склад: товары списываются при оплате и возвращаются при отмене. */
function useInvalidateReceipt() {
  const queryClient = useQueryClient();
  const invalidateFinances = useInvalidateFinances();
  return () =>
    Promise.all([
      invalidateFinances(),
      queryClient.invalidateQueries({ queryKey: ['inventory'] }),
      // Чек продаёт и гасит сертификаты и абонементы; отмена чека их аннулирует или сторнирует
      queryClient.invalidateQueries({ queryKey: ['certificates'] }),
      queryClient.invalidateQueries({ queryKey: ['subscriptions'] }),
    ]);
}

const idPath = <K extends string>(key: K, id: string) => ({
  path: { [key]: id } as Record<K, string>,
});

export function useCreateOperation() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async (body: Schema<'OperationCreateIn'>) =>
      unwrap(await api.POST('/api/admin/v1/finances/operations', { body })).data,
    onSuccess,
  });
}

export function useUpdateOperation() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async ({ id, body }: { id: string; body: Schema<'OperationPatchIn'> }) =>
      unwrap(
        await api.PATCH('/api/admin/v1/finances/operations/{operation_id}', {
          params: idPath('operation_id', id),
          body,
        }),
      ).data,
    onSuccess,
  });
}

/** Мягкое удаление: операция уходит из списков, балансов касс и дашборда. */
export function useDeleteOperation() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async (id: string) => {
      unwrap(
        await api.DELETE('/api/admin/v1/finances/operations/{operation_id}', {
          params: idPath('operation_id', id),
        }),
      );
    },
    onSuccess,
  });
}

export function useCreateDocument() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async (body: Schema<'DocumentCreateIn'>) =>
      unwrap(await api.POST('/api/admin/v1/finances/documents', { body })).data,
    onSuccess,
  });
}

export function useUpdateDocument() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async ({ id, body }: { id: string; body: Schema<'DocumentPatchIn'> }) =>
      unwrap(
        await api.PATCH('/api/admin/v1/finances/documents/{document_id}', {
          params: idPath('document_id', id),
          body,
        }),
      ).data,
    onSuccess,
  });
}

/** Чек: продажа или оплата визита. Ключ идемпотентности — на одно открытие формы. */
export function useCreateReceipt() {
  const onSuccess = useInvalidateReceipt();
  return useMutation({
    mutationFn: async ({ key, body }: { key: string; body: Schema<'ReceiptCreateIn'> }) =>
      unwrap(
        await api.POST('/api/admin/v1/finances/receipts', {
          headers: { 'Idempotency-Key': key },
          body,
        }),
      ).data,
    onSuccess,
  });
}

export function useCancelReceipt() {
  const onSuccess = useInvalidateReceipt();
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.POST('/api/admin/v1/finances/receipts/{receipt_id}/cancel', {
          params: idPath('receipt_id', id),
        }),
      ).data,
    onSuccess,
  });
}

export function useCreatePaymentMethod() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async (body: Schema<'PaymentMethodCreateIn'>) =>
      unwrap(await api.POST('/api/admin/v1/finances/payment-methods', { body })).data,
    onSuccess,
  });
}

export function useUpdatePaymentMethod() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async ({ id, body }: { id: string; body: Schema<'PaymentMethodPatchIn'> }) =>
      unwrap(
        await api.PATCH('/api/admin/v1/finances/payment-methods/{method_id}', {
          params: idPath('method_id', id),
          body,
        }),
      ).data,
    onSuccess,
  });
}

export function useCreateCashRegister() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async (body: Schema<'CashRegisterCreateIn'>) =>
      unwrap(await api.POST('/api/admin/v1/finances/cash-registers', { body })).data,
    onSuccess,
  });
}

export function useCreateExpenseCategory() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async (name: string) =>
      unwrap(await api.POST('/api/admin/v1/finances/expense-categories', { body: { name } })).data,
    onSuccess,
  });
}

export function useRenameExpenseCategory() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async ({ id, name }: { id: string; name: string }) =>
      unwrap(
        await api.PATCH('/api/admin/v1/finances/expense-categories/{category_id}', {
          params: idPath('category_id', id),
          body: { name },
        }),
      ).data,
    onSuccess,
  });
}

export function useDeleteExpenseCategory() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async (id: string) => {
      unwrap(
        await api.DELETE('/api/admin/v1/finances/expense-categories/{category_id}', {
          params: idPath('category_id', id),
        }),
      );
    },
    onSuccess,
  });
}

export function useExportFinances() {
  return useMutation({
    mutationFn: async ({
      dateFrom,
      dateTo,
      label,
    }: {
      dateFrom: string;
      dateTo: string;
      /** Период для имени файла (`YYYY-MM-DD_YYYY-MM-DD`), в поясе салона. */
      label: string;
    }) => {
      const blob = unwrap(
        await api.GET('/api/admin/v1/finances/export', {
          params: { query: { dateFrom, dateTo } },
          parseAs: 'blob',
        }),
      );
      saveBlob(blob, `finances_${label}.xlsx`);
    },
  });
}

// --- Журнал Altegio (backend/docs/altegio-finances.md) ---------------------------------

export type JournalPreview = Schema<'FinanceJournalPreviewOut'>;
/** Поле `options` формы импорта (JSON-строка, в OpenAPI не описана). */
export interface JournalImportOptions {
  /** Касса файла → наша касса; null — создать кассу с этим названием. */
  registers: Record<string, string | null>;
  alignBalances: boolean;
}

const fileForm = (file: File, extra: Record<string, string> = {}) => {
  const form = new FormData();
  form.append('file', file);
  for (const [key, value] of Object.entries(extra)) form.append(key, value);
  return form;
};

/** Разбор файла журнала без записи: кассы, назначения, дубли, ошибки. */
export function usePreviewJournalImport() {
  return useMutation({
    mutationFn: async (file: File) =>
      unwrap(
        await api.POST('/api/admin/v1/finances/journal/import/preview', {
          // multipart: openapi-fetch отдаёт FormData как есть, браузер сам ставит boundary.
          body: fileForm(
            file,
          ) as unknown as Schema<'Body_preview_journal_import_api_admin_v1_finances_journal_import_preview_post'>,
        }),
      ).data,
  });
}

export function useImportJournal() {
  const queryClient = useQueryClient();
  const invalidateFinances = useInvalidateFinances();
  return useMutation({
    mutationFn: async ({ file, options }: { file: File; options: JournalImportOptions }) =>
      unwrap(
        await api.POST('/api/admin/v1/finances/journal/import', {
          body: fileForm(file, {
            options: JSON.stringify(options),
          }) as unknown as Schema<'Body_import_journal_api_admin_v1_finances_journal_import_post'>,
        }),
      ).data,
    onSuccess: () =>
      Promise.all([
        invalidateFinances(),
        queryClient.invalidateQueries({ queryKey: importKeys.all }),
      ]),
  });
}

export function useRollbackJournalImport() {
  const onSuccess = useInvalidateFinances();
  return useMutation({
    mutationFn: async (batchId: string) =>
      unwrap(
        await api.POST('/api/admin/v1/finances/imports/{batch_id}/rollback', {
          params: idPath('batch_id', batchId),
        }),
      ).data,
    onSuccess,
  });
}

export function useExportJournal() {
  return useMutation({
    mutationFn: async ({
      dateFrom,
      dateTo,
      from,
      to,
    }: {
      dateFrom: string;
      dateTo: string;
      /** Дни периода `YYYY-MM-DD` для имени файла, как в Altegio: `DD_MM_YYYY`. */
      from: string;
      to: string;
    }) => {
      const blob = unwrap(
        await api.GET('/api/admin/v1/finances/journal/export', {
          params: { query: { dateFrom, dateTo } },
          parseAs: 'blob',
        }),
      );
      const day = (d: string) => d.split('-').reverse().join('_');
      saveBlob(blob, `Фінансові_операції_${day(from)}_${day(to)}.xlsx`);
    },
  });
}
