import { keepPreviousData, queryOptions } from '@tanstack/react-query';

import { api, type Schema, unwrap } from '@/shared/api';

export type ImportKind = Schema<'ImportKind'>;
export type ImportBatch = Schema<'ImportBatchOut'>;

export const importKeys = {
  all: ['imports'] as const,
  list: (kind: ImportKind, page: number) => [...importKeys.all, kind, page] as const,
};

export const importsQueryOptions = (kind: ImportKind, page: number) =>
  queryOptions({
    queryKey: importKeys.list(kind, page),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/admin/v1/imports', {
          params: { query: { kind, page, perPage: 20 } },
          signal,
        }),
      ),
    placeholderData: keepPreviousData,
  });
