import { keepPreviousData, queryOptions } from '@tanstack/react-query';

import { api, unwrap } from '@/shared/api';

import type { documentsParams, operationsParams, receiptsParams } from '../model/search';

export const financesKeys = {
  all: ['finances'] as const,
  dashboard: (dateFrom: string, dateTo: string) =>
    [...financesKeys.all, 'dashboard', dateFrom, dateTo] as const,
  operations: (p: object) => [...financesKeys.all, 'operations', p] as const,
  operationHistory: (id: string) => [...financesKeys.all, 'operation-history', id] as const,
  documents: (p: object) => [...financesKeys.all, 'documents', p] as const,
  receipts: (p: object) => [...financesKeys.all, 'receipts', p] as const,
  methods: () => [...financesKeys.all, 'methods'] as const,
  registers: () => [...financesKeys.all, 'registers'] as const,
  expenseCategories: () => [...financesKeys.all, 'expense-categories'] as const,
};

export const dashboardQueryOptions = (dateFrom: string, dateTo: string) =>
  queryOptions({
    queryKey: financesKeys.dashboard(dateFrom, dateTo),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/admin/v1/finances/dashboard', {
          params: { query: { dateFrom, dateTo } },
          signal,
        }),
      ).data,
    placeholderData: keepPreviousData,
  });

export const operationsQueryOptions = (params: ReturnType<typeof operationsParams>) =>
  queryOptions({
    queryKey: financesKeys.operations(params),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/admin/v1/finances/operations', { params: { query: params }, signal }),
      ),
    placeholderData: keepPreviousData,
  });

/** История операции: новые шаги сверху, у каждого — сумма и каса после шага. */
export const operationHistoryQueryOptions = (id: string) =>
  queryOptions({
    queryKey: financesKeys.operationHistory(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/admin/v1/finances/operations/{operation_id}/history', {
          params: { path: { operation_id: id } },
          signal,
        }),
      ).data,
  });

export const documentsQueryOptions = (params: ReturnType<typeof documentsParams>) =>
  queryOptions({
    queryKey: financesKeys.documents(params),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/admin/v1/finances/documents', { params: { query: params }, signal }),
      ),
    placeholderData: keepPreviousData,
  });

export const receiptsQueryOptions = (params: ReturnType<typeof receiptsParams>) =>
  queryOptions({
    queryKey: financesKeys.receipts(params),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/admin/v1/finances/receipts', { params: { query: params }, signal }),
      ),
    placeholderData: keepPreviousData,
  });

/** Завершённые, но не оплаченные визиты — для чека оплаты визита. */
export const unpaidRecordsQueryOptions = (clientQuery: string) =>
  queryOptions({
    queryKey: ['records', 'unpaid', clientQuery] as const,
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/admin/v1/records', {
          params: {
            query: {
              status: 'completed',
              paymentStatus: 'unpaid',
              clientQuery: clientQuery || undefined,
              perPage: 50,
            },
          },
          signal,
        }),
      ).data,
    placeholderData: keepPreviousData,
  });

export const paymentMethodsQueryOptions = () =>
  queryOptions({
    queryKey: financesKeys.methods(),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/finances/payment-methods', { signal })).data,
  });

export const cashRegistersQueryOptions = () =>
  queryOptions({
    queryKey: financesKeys.registers(),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/finances/cash-registers', { signal })).data,
  });

/** Справочник категорий расходов (по алфавиту — порядок задаёт бекенд). */
export const expenseCategoriesQueryOptions = () =>
  queryOptions({
    queryKey: financesKeys.expenseCategories(),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/finances/expense-categories', { signal })).data,
  });
