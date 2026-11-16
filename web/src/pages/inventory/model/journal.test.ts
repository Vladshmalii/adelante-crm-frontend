import { describe, expect, it } from 'vitest';

import {
  balanceChanges,
  filterJournalProducts,
  type JournalProduct,
  quantityAfter,
} from './journal';

const product = (patch: Partial<JournalProduct>): JournalProduct => ({
  name: 'Шапочка',
  unit: 'pcs',
  rows: 1,
  match: null,
  currentQuantity: '0',
  fileQuantity: '0',
  newQuantity: '0',
  warnings: [],
  ...patch,
});

describe('journal model', () => {
  const found = product({
    name: 'Шампунь',
    match: { productId: 'p1', name: 'Шампунь', by: 'name', isActive: true, restore: false },
    currentQuantity: '3',
    fileQuantity: '5',
    newQuantity: '5.000',
  });
  const created = product({ fileQuantity: '-2', warnings: ['negative_balance'] });

  it('остаток после импорта зависит от выравнивания', () => {
    expect(quantityAfter(found, true)).toBe('5.000');
    expect(quantityAfter(found, false)).toBe('3');
    expect(balanceChanges(found, true)).toBe(true);
    expect(balanceChanges(found, false)).toBe(false);
    // 0 и 0.000 — без изменения
    expect(balanceChanges(product({ newQuantity: '0.000' }), true)).toBe(false);
  });

  it('фильтры', () => {
    const all = [found, created];
    expect(filterJournalProducts(all, 'all', true)).toEqual(all);
    expect(filterJournalProducts(all, 'new', true)).toEqual([created]);
    expect(filterJournalProducts(all, 'changed', true)).toEqual([found]);
    expect(filterJournalProducts(all, 'changed', false)).toEqual([]);
    expect(filterJournalProducts(all, 'warnings', true)).toEqual([created]);
  });
});
