import { queryOptions } from '@tanstack/react-query';
import { screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test/render';

import type * as Queries from '../api/finances.queries';
import { financesSearchSchema } from '../model/search';
import { OperationsTab } from './OperationsTab';

const { OPERATIONS } = vi.hoisted(() => {
  const base = {
    status: 'completed' as const,
    paymentMethod: null,
    targetCashRegister: null,
    clientId: null,
    recordId: null,
    receiptId: null,
    documentId: null,
    author: { id: null, name: 'Адмін' },
    createdAt: '2026-11-04T12:00:00Z',
    date: '2026-11-04T11:00:00Z',
    cashRegister: { id: 'r1', name: 'Каса' },
  };
  return {
    OPERATIONS: [
      {
        ...base,
        id: 'o1',
        type: 'income' as const,
        amount: '400.00',
        category: 'services',
        description: 'Стрижка',
        counterparty: 'Клієнт 1',
        documentNumber: '778073745',
        importBatchId: 'b1',
      },
      {
        ...base,
        id: 'o2',
        type: 'expense' as const,
        amount: '20.00',
        category: 'Кава',
        description: null,
        counterparty: null,
        documentNumber: null,
        importBatchId: null,
      },
    ],
  };
});

vi.mock('../api/finances.queries', async (importOriginal) => {
  const original = await importOriginal<typeof Queries>();
  const empty = (key: string) => () =>
    queryOptions({ queryKey: ['finances', key], queryFn: () => Promise.resolve([]) });
  return {
    ...original,
    operationsQueryOptions: () =>
      queryOptions({
        queryKey: ['finances', 'operations'],
        queryFn: () =>
          Promise.resolve({
            data: OPERATIONS,
            meta: { page: 1, perPage: 25, total: OPERATIONS.length },
          }),
      }),
    paymentMethodsQueryOptions: empty('methods'),
    cashRegistersQueryOptions: empty('registers'),
    expenseCategoriesQueryOptions: empty('expense-categories'),
  };
});

describe('OperationsTab', () => {
  it('помечает импортированные из Altegio операции и показывает контрагента и № документа', async () => {
    await renderWithProviders(
      <OperationsTab search={financesSearchSchema.parse({})} setSearch={() => undefined} />,
    );
    expect(await screen.findByText('Altegio')).toBeInTheDocument();
    expect(screen.getAllByText('Altegio')).toHaveLength(1);
    expect(screen.getByText('Клієнт 1 · № 778073745')).toBeInTheDocument();
    expect(screen.getByText('Стрижка')).toBeInTheDocument();
  });
});
