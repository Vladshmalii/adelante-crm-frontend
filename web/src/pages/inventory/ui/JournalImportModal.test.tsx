import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test/render';

const preview = {
  periodFrom: '2026-10-05T08:00:00Z',
  periodTo: '2026-11-05T09:25:00Z',
  warehouses: [{ name: 'Склад центр', rows: 3 }],
  warehouse: 'Склад центр',
  purposes: [
    { name: 'Продаж товару', type: 'sale', rows: 2 },
    { name: 'Прихід товару', type: 'receipt', rows: 1 },
  ],
  products: [
    {
      name: 'Шампунь',
      unit: 'pcs',
      rows: 2,
      match: { productId: 'p1', name: 'Шампунь', by: 'name', isActive: true, restore: false },
      currentQuantity: '3',
      fileQuantity: '5',
      newQuantity: '5',
      warnings: [],
    },
    {
      name: 'Шапочка',
      unit: 'pcs',
      rows: 1,
      match: null,
      currentQuantity: '0',
      fileQuantity: '-2',
      newQuantity: '0',
      warnings: ['negative_balance'],
    },
    {
      name: 'Сіль',
      unit: 'g',
      rows: 1,
      match: { productId: 'p2', name: 'Сіль', by: 'name', isActive: false, restore: true },
      currentQuantity: '0',
      fileQuantity: '4',
      newQuantity: '4',
      warnings: [],
    },
  ],
  movements: 3,
  duplicates: 1,
  errors: [],
  warnings: [],
};

const result = {
  batchId: 'b1',
  movements: 3,
  duplicates: 1,
  createdProducts: 1,
  adjustedProducts: 1,
  errors: [],
};

const commitMock = vi.fn((_args: unknown) => Promise.resolve(result));

// FormData с File в jsdom не проходит через Request — подменяем хуки мутаций.
vi.mock('../api/inventory.mutations', async () => {
  const { useMutation } = await import('@tanstack/react-query');
  return {
    useJournalPreview: () => useMutation({ mutationFn: () => Promise.resolve(preview) }),
    useJournalImport: () => useMutation({ mutationFn: commitMock }),
  };
});

const { JournalImportModal } = await import('./JournalImportModal');

describe('JournalImportModal', () => {
  it('файл → проверка → результат; выравнивание меняет колонку «після»', async () => {
    await renderWithProviders(<JournalImportModal open onClose={() => undefined} />);

    const input = document.querySelector<HTMLInputElement>('input[type="file"]');
    if (!input) throw new Error('no file input');
    await userEvent.upload(input, new File(['x'], 'journal.xls'));

    const after = await screen.findByTestId('after-Шампунь');
    expect(after).toHaveTextContent('5');
    expect(screen.getByText('Новий')).toBeInTheDocument();
    expect(screen.getByText('Знайдено')).toBeInTheDocument();
    expect(screen.getByText('Буде відновлено')).toBeInTheDocument();
    expect(screen.getByText(/вже імпортовано/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole('switch', { name: 'Оновити залишки за файлом' }));
    expect(screen.getByTestId('after-Шампунь').textContent.match(/3 шт/g)).toHaveLength(2);
    expect(screen.getByTestId('after-Шампунь')).not.toHaveTextContent('5');

    await userEvent.click(screen.getByRole('button', { name: /Імпортувати 3 операції/ }));
    expect(await screen.findByText('Імпортовано 3 операції')).toBeInTheDocument();
    expect(screen.getByText(/Нових товарів: 1/)).toBeInTheDocument();

    expect(commitMock.mock.calls[0]?.[0]).toMatchObject({
      warehouse: 'Склад центр',
      updateBalances: false,
    });
  });
});
