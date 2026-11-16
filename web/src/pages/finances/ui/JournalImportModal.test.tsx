import { queryOptions, useMutation } from '@tanstack/react-query';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test/render';

import type * as Mutations from '../api/finances.mutations';
import type * as Queries from '../api/finances.queries';
import { JournalImportModal } from './JournalImportModal';

const { PREVIEW, importJournal } = vi.hoisted(() => ({
  PREVIEW: {
    periodFrom: '2026-10-04T04:35:00Z',
    periodTo: '2026-11-04T11:54:31Z',
    registers: [
      {
        name: 'Терминал Моно',
        rows: 1181,
        match: { registerId: 'r-mono', name: 'Термінал Моно' },
        fileOpening: '31391.43',
        fileClosing: '30666.24',
        currentOpening: '0.00',
        adjustment: '31391.43',
        chainErrors: 0,
        chainErrorRows: [],
        hasOwnOperationsInPeriod: false,
        negativeOpening: false,
      },
      {
        name: 'Основная касса',
        rows: 493,
        match: null,
        fileOpening: '100.00',
        fileClosing: '200.00',
        currentOpening: '0',
        adjustment: '100.00',
        chainErrors: 2,
        chainErrorRows: [14, 15],
        hasOwnOperationsInPeriod: false,
        negativeOpening: false,
      },
      {
        name: 'Карта *9910',
        rows: 9,
        match: null,
        fileOpening: '-21564.19',
        fileClosing: '-18487.24',
        currentOpening: '0',
        adjustment: '-21564.19',
        chainErrors: 0,
        chainErrorRows: [],
        hasOwnOperationsInPeriod: false,
        negativeOpening: true,
      },
    ],
    purposes: [
      {
        name: 'Надання послуг',
        type: 'income' as const,
        category: 'services',
        rows: 873,
        amount: '352100.00',
        newCategory: false,
      },
      {
        name: 'Комісія за еквайринг',
        type: 'expense' as const,
        category: 'Комісія за еквайринг',
        rows: 537,
        amount: '-2790.12',
        newCategory: true,
      },
    ],
    transfers: 7,
    operations: 1676,
    duplicates: 0,
    errors: ['Рядок 14: переказ без пари'],
    openingBalances: { 'r-mono': '500.00', 'r-cash': '250.00' },
  },
  importJournal: vi.fn(),
}));

vi.mock('../api/finances.mutations', async (importOriginal) => ({
  ...(await importOriginal<typeof Mutations>()),
  usePreviewJournalImport: () => useMutation({ mutationFn: () => Promise.resolve(PREVIEW) }),
  useImportJournal: () => useMutation({ mutationFn: importJournal }),
}));

vi.mock('../api/finances.queries', async (importOriginal) => ({
  ...(await importOriginal<typeof Queries>()),
  cashRegistersQueryOptions: () =>
    queryOptions({
      queryKey: ['finances', 'registers'],
      queryFn: () =>
        Promise.resolve([
          { id: 'r-mono', name: 'Термінал Моно', location: null, balance: '0', isActive: true },
          { id: 'r-cash', name: 'Готівка', location: null, balance: '0', isActive: true },
        ]),
    }),
}));

const money = (text: string) => new RegExp(text.replace(/ /g, '\\s'));

describe('JournalImportModal', () => {
  it('проводит по шагам: файл, каси, перевірка, результат', { timeout: 15000 }, async () => {
    importJournal.mockResolvedValue({
      batchId: 'b1',
      operations: 1676,
      transfers: 7,
      duplicates: 0,
      createdRegisters: 0,
      createdCategories: 1,
      adjustments: 0,
      errors: [],
    });
    const user = userEvent.setup();
    await renderWithProviders(<JournalImportModal open onClose={() => undefined} />);

    const input = document.querySelector<HTMLInputElement>('input[type="file"]');
    if (!input) throw new Error('Немає поля вибору файлу');
    await user.upload(input, new File(['x'], 'journal.xls'));

    // Шаг «Каси»: автосопоставление и выравнивание
    expect(await screen.findByText('Терминал Моно')).toBeInTheDocument();
    expect(screen.getByText(money('зараз 500 ₴ → буде 31 391,43 ₴'))).toBeInTheDocument();
    expect(screen.getByText(money('зараз 0 ₴ → буде 100 ₴'))).toBeInTheDocument();
    expect(screen.getAllByText('Створити нову')).toHaveLength(2);
    expect(screen.getByText(/рядки 14, 15/)).toBeInTheDocument();
    expect(screen.getByText('Відʼємний залишок на початок періоду')).toBeInTheDocument();
    expect(screen.getByText(/^Карта \*9910: [^з]*21\s564,19.*вирівняно як є/)).toBeInTheDocument();

    // Выбор кассы пересчитывает «зараз»
    await user.click(screen.getByRole('combobox', { name: 'Каса для «Основная касса»' }));
    await user.click(await screen.findByTitle('Готівка'));
    expect(screen.getByText(money('зараз 250 ₴ → буде 100 ₴'))).toBeInTheDocument();

    // Без выравнивания строки «зараз → буде» пропадают
    await user.click(screen.getByRole('switch', { name: 'Вирівняти залишки кас' }));
    expect(screen.queryByText(/→ буде/)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Далі' }));
    expect(await screen.findByText('Нова категорія')).toBeInTheDocument();
    expect(screen.getByText('Послуги')).toBeInTheDocument();
    expect(screen.getByText('Рядок 14: переказ без пари')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Імпортувати 1676 операцій/ }));
    await waitFor(() => {
      expect(importJournal).toHaveBeenCalled();
    });
    const [args] = importJournal.mock.calls[0] as [{ options: unknown }];
    expect(args.options).toEqual({
      registers: { 'Терминал Моно': 'r-mono', 'Основная касса': 'r-cash', 'Карта *9910': null },
      alignBalances: false,
    });
    expect(await screen.findByText('Імпортовано операцій: 1676')).toBeInTheDocument();
    expect(screen.getByText(/нових категорій: 1/)).toBeInTheDocument();
  });
});
