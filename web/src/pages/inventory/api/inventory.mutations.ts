import { useMutation, useQueryClient } from '@tanstack/react-query';

import { api, type Schema, unwrap } from '@/shared/api';
import { dayRangeToApi, saveBlob } from '@/shared/lib';
import { importKeys } from '@/widgets/import-history';

import { inventoryKeys } from './inventory.queries';

/** Любое изменение склада меняет остатки, KPI и счётчики категорий — обновляем всё разом. */
function useInvalidateInventory() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: inventoryKeys.all });
}

export function useCreateProduct() {
  const invalidate = useInvalidateInventory();
  return useMutation({
    mutationFn: async (body: Schema<'ProductCreateIn'>) =>
      unwrap(await api.POST('/api/admin/v1/inventory/products', { body })).data,
    onSuccess: invalidate,
  });
}

export function useUpdateProduct() {
  const invalidate = useInvalidateInventory();
  return useMutation({
    mutationFn: async ({ id, body }: { id: string; body: Schema<'ProductPatchIn'> }) =>
      unwrap(
        await api.PATCH('/api/admin/v1/inventory/products/{product_id}', {
          params: { path: { product_id: id } },
          body,
        }),
      ).data,
    onSuccess: invalidate,
  });
}

/** Мягкое удаление: товар пропадает из списка, история движений остаётся. */
export function useDeleteProduct() {
  const invalidate = useInvalidateInventory();
  return useMutation({
    mutationFn: async (id: string) => {
      unwrap(
        await api.DELETE('/api/admin/v1/inventory/products/{product_id}', {
          params: { path: { product_id: id } },
        }),
      );
    },
    onSuccess: invalidate,
  });
}

export function useRestoreProduct() {
  const invalidate = useInvalidateInventory();
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.PATCH('/api/admin/v1/inventory/products/{product_id}', {
          params: { path: { product_id: id } },
          body: { isActive: true },
        }),
      ).data,
    onSuccess: invalidate,
  });
}

export function useCreateMovement() {
  const invalidate = useInvalidateInventory();
  return useMutation({
    mutationFn: async ({ productId, body }: { productId: string; body: Schema<'MovementIn'> }) =>
      unwrap(
        await api.POST('/api/admin/v1/inventory/products/{product_id}/movements', {
          params: { path: { product_id: productId } },
          body,
        }),
      ).data,
    onSuccess: invalidate,
  });
}

export function useCreateCategory() {
  const invalidate = useInvalidateInventory();
  return useMutation({
    mutationFn: async (name: string) =>
      unwrap(await api.POST('/api/admin/v1/inventory/categories', { body: { name } })).data,
    onSuccess: invalidate,
  });
}

export function useRenameCategory() {
  const invalidate = useInvalidateInventory();
  return useMutation({
    mutationFn: async ({ id, name }: { id: string; name: string }) =>
      unwrap(
        await api.PATCH('/api/admin/v1/inventory/categories/{category_id}', {
          params: { path: { category_id: id } },
          body: { name },
        }),
      ).data,
    onSuccess: invalidate,
  });
}

export function useDeleteCategory() {
  const invalidate = useInvalidateInventory();
  return useMutation({
    mutationFn: async ({ id, mode }: { id: string; mode: Schema<'CategoryDeleteMode'> }) => {
      unwrap(
        await api.DELETE('/api/admin/v1/inventory/categories/{category_id}', {
          params: { path: { category_id: id }, query: { mode } },
        }),
      );
    },
    onSuccess: invalidate,
  });
}

export function useImportInventory() {
  const invalidate = useInvalidateInventory();
  return useMutation({
    mutationFn: async (file: File) => {
      const form = new FormData();
      form.append('file', file);
      return unwrap(
        await api.POST('/api/admin/v1/inventory/import', {
          // multipart: openapi-fetch отдаёт FormData как есть, браузер сам ставит boundary.
          body: form as unknown as Schema<'Body_import_products_api_admin_v1_inventory_import_post'>,
        }),
      ).data;
    },
    onSuccess: invalidate,
  });
}

export type ExportBlock = 'main' | 'stock' | 'finance' | 'description';

export function useExportInventory() {
  return useMutation({
    mutationFn: async ({ blocks, categoryId }: { blocks: ExportBlock[]; categoryId?: string }) => {
      const blob = unwrap(
        await api.GET('/api/admin/v1/inventory/export', {
          params: { query: { blocks: blocks.join(','), categoryId } },
          parseAs: 'blob',
        }),
      );
      saveBlob(blob, 'inventory.xlsx');
    },
  });
}

// --- Журнал складских операций Altegio (backend/docs/altegio-inventory.md) ---------------

export type JournalPreview = Schema<'InventoryJournalPreviewOut'>;
export type JournalImportResult = Schema<'InventoryJournalImportOut'>;

/** Проверка файла журнала: ничего не пишет; warehouse — склад файла (по умолчанию — самый большой). */
export function useJournalPreview() {
  return useMutation({
    mutationFn: async ({ file, warehouse }: { file: File; warehouse?: string | null }) => {
      const form = new FormData();
      form.append('file', file);
      if (warehouse) form.append('warehouse', warehouse);
      return unwrap(
        await api.POST('/api/admin/v1/inventory/journal/import/preview', {
          body: form as unknown as Schema<'Body_preview_journal_import_api_admin_v1_inventory_journal_import_preview_post'>,
        }),
      ).data;
    },
  });
}

export function useJournalImport() {
  const invalidate = useInvalidateInventory();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      file,
      warehouse,
      updateBalances,
    }: {
      file: File;
      warehouse?: string | null;
      updateBalances: boolean;
    }) => {
      const form = new FormData();
      form.append('file', file);
      form.append('options', JSON.stringify({ warehouse: warehouse ?? null, updateBalances }));
      return unwrap(
        await api.POST('/api/admin/v1/inventory/journal/import', {
          body: form as unknown as Schema<'Body_import_journal_api_admin_v1_inventory_journal_import_post'>,
        }),
      ).data;
    },
    onSuccess: () =>
      Promise.all([invalidate(), queryClient.invalidateQueries({ queryKey: importKeys.all })]),
  });
}

/** Откат импорта журнала; историю импортов виджет инвалидирует сам. */
export function useRollbackJournalImport() {
  const invalidate = useInvalidateInventory();
  return useMutation({
    mutationFn: async (batchId: string) =>
      unwrap(
        await api.POST('/api/admin/v1/inventory/imports/{batch_id}/rollback', {
          params: { path: { batch_id: batchId } },
        }),
      ).data,
    onSuccess: invalidate,
  });
}

/** Имя файла как у Altegio: `Складські_операції_з_05_10_2026_по_06_11_2026.xlsx`. */
export const journalFileName = (from: string, to: string) => {
  const day = (d: string) => d.split('-').reverse().join('_');
  return `Складські_операції_з_${day(from)}_по_${day(to)}.xlsx`;
};

export function useExportJournal() {
  return useMutation({
    /** from, to — дни `YYYY-MM-DD` включительно, в поясе салона. */
    mutationFn: async ({ from, to }: { from: string; to: string }) => {
      const { dateFrom, dateTo } = dayRangeToApi(from, to);
      const blob = unwrap(
        await api.GET('/api/admin/v1/inventory/journal/export', {
          params: { query: { dateFrom: dateFrom ?? '', dateTo: dateTo ?? '' } },
          parseAs: 'blob',
        }),
      );
      saveBlob(blob, journalFileName(from, to));
    },
  });
}
