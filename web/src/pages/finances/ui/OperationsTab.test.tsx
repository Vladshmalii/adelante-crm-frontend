import { queryOptions } from '@tanstack/react-query';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test/render';

import type * as Mutations from '../api/finances.mutations';
import type * as Queries from '../api/finances.queries';
import { financesSearchSchema } from '../model/search';
import { OperationsTab } from './OperationsTab';

const { OPERATIONS, HISTORY, deleteOperation } = vi.hoisted(() => {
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
        receiptId: 'rc1',
      },
    ],
    HISTORY: [
      {
        id: 'h2',
        at: '2026-11-05T09:30:00Z',
        action: 'updated' as const,
        author: { id: null, name: 'Оксана' },
        type: 'income' as const,
        amount: '400.00',
        cashRegister: 'Сейф',
        targetCashRegister: null,
        changes: { cashRegister: ['Каса', 'Сейф'] },
      },
      {
        id: 'h1',
        at: '2026-11-04T12:00:00Z',
        action: 'created' as const,
        author: { id: null, name: 'Адмін' },
        type: 'income' as const,
        amount: '400.00',
        cashRegister: 'Каса',
        targetCashRegister: null,
        changes: null,
      },
    ],
    deleteOperation: vi.fn(() => Promise.resolve()),
  };
});

vi.mock('../api/finances.mutations', async (importOriginal) => {
  const original = await importOriginal<typeof Mutations>();
  return {
    ...original,
    useDeleteOperation: () => ({ mutateAsync: deleteOperation }),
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
    operationHistoryQueryOptions: () =>
      queryOptions({
        queryKey: ['finances', 'operation-history'],
        queryFn: () => Promise.resolve(HISTORY),
      }),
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

  it('удаляет операцию после подтверждения', async () => {
    const user = userEvent.setup();
    await renderWithProviders(
      <OperationsTab search={financesSearchSchema.parse({})} setSearch={() => undefined} />,
    );
    const row = (await screen.findByText('Стрижка')).closest('tr');
    if (!row) throw new Error('нет строки операции');
    await user.click(within(row).getByRole('button', { name: 'Видалити' }));
    expect(
      await screen.findByText('Операція зникне зі списку, балансів кас і статистики.'),
    ).toBeInTheDocument();
    const popconfirm = document.querySelector<HTMLElement>('.ant-popconfirm');
    if (!popconfirm) throw new Error('нет подтверждения');
    await user.click(within(popconfirm).getByRole('button', { name: 'Видалити' }));
    expect(deleteOperation).toHaveBeenCalledWith('o1');
  });

  it('предупреждает, что операция из чека не меняет чек', async () => {
    const user = userEvent.setup();
    await renderWithProviders(
      <OperationsTab search={financesSearchSchema.parse({})} setSearch={() => undefined} />,
    );
    const row = (await screen.findByText('Кава')).closest('tr');
    if (!row) throw new Error('нет строки операции');
    await user.click(within(row).getByRole('button', { name: 'Видалити' }));
    expect(await screen.findByText(/Операцію створено чеком/)).toBeInTheDocument();
  });

  it('показывает историю операции справа в форме редактирования', async () => {
    const user = userEvent.setup();
    await renderWithProviders(
      <OperationsTab search={financesSearchSchema.parse({})} setSearch={() => undefined} />,
    );
    const row = (await screen.findByText('Стрижка')).closest('tr');
    if (!row) throw new Error('нет строки операции');
    await user.click(within(row).getByRole('button', { name: 'Редагувати' }));
    expect(await screen.findByText('Історія змін')).toBeInTheDocument();
    expect(await screen.findByText('Змінено')).toBeInTheDocument();
    expect(screen.getByText('Оксана')).toBeInTheDocument();
    expect(screen.getByText('Сейф')).toBeInTheDocument();
  });
});
