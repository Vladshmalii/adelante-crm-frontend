import { useMutation, useQueryClient } from '@tanstack/react-query';

import { api, type Schema, unwrap } from '@/shared/api';
import { saveBlob } from '@/shared/lib';
import { importKeys } from '@/widgets/import-history';

import type { AltegioImportOptions } from '../model/altegio-import';
import { servicesKeys } from './services.queries';

/** Разбор файла Altegio — ничего не пишет, поэтому ничего и не инвалидирует. */
export function usePreviewAltegioImport() {
  return useMutation({
    mutationFn: async (file: File) => {
      const form = new FormData();
      form.append('file', file);
      return unwrap(
        await api.POST('/api/admin/v1/services/import/altegio/preview', {
          // multipart: openapi-fetch отдаёт FormData как есть, браузер сам ставит boundary.
          body: form as unknown as Schema<'Body_preview_altegio_import_api_admin_v1_services_import_altegio_preview_post'>,
        }),
      ).data;
    },
  });
}

/**
 * Импорт каталога. Запросы перечитываются не сразу, а по «Готово» (useAfterAltegioImport):
 * таблица под окном не перерисовывается, пока администратор читает результат.
 */
export function useCommitAltegioImport() {
  return useMutation({
    mutationFn: async ({ file, options }: { file: File; options: AltegioImportOptions }) => {
      const form = new FormData();
      form.append('file', file);
      form.append('options', JSON.stringify(options));
      return unwrap(
        await api.POST('/api/admin/v1/services/import/altegio', {
          body: form as unknown as Schema<'Body_commit_altegio_import_api_admin_v1_services_import_altegio_post'>,
        }),
      ).data;
    },
  });
}

/** После импорта: услуги, категории (servicesKeys.all), история импортов и записи (названия). */
export function useAfterAltegioImport() {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: servicesKeys.all }),
      queryClient.invalidateQueries({ queryKey: importKeys.all }),
      queryClient.invalidateQueries({ queryKey: ['records'] }),
    ]);
}

export function useExportAltegio() {
  return useMutation({
    mutationFn: async () => {
      const blob = unwrap(
        await api.GET('/api/admin/v1/services/export/altegio', { parseAs: 'blob' }),
      );
      saveBlob(blob, 'services.xlsx');
    },
  });
}
