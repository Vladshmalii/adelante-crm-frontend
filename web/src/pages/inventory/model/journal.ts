import type { Schema } from '@/shared/api';

/** Импорт журнала складских операций из Altegio (backend/docs/altegio-inventory.md). */
export type JournalProduct = Schema<'InventoryJournalProductOut'>;
export type JournalWarning = JournalProduct['warnings'][number];
export type JournalFilter = 'all' | 'new' | 'changed' | 'warnings';

export const journalFilterLabels: Record<JournalFilter, string> = {
  all: 'Усі',
  new: 'Нові',
  changed: 'Зі змінами залишку',
  warnings: 'З попередженнями',
};

export const journalWarningLabels: Record<JournalWarning, string> = {
  negative_balance: 'Відʼємний залишок у файлі — після вирівнювання буде 0',
  unit_conflict: 'Одиниця у файлі не збігається з одиницею товару — рядки товару пропускаються',
  changed_after_period: 'Залишок змінювався після періоду файлу — вирівнювання пропускається',
  sale_units_differ: 'Кількість або одиниця продажу відрізняється від списання',
};

/** Остаток после импорта: без «Оновити залишки за файлом» операции — только история. */
export const quantityAfter = (p: JournalProduct, updateBalances: boolean) =>
  updateBalances ? p.newQuantity : p.currentQuantity;

export const balanceChanges = (p: JournalProduct, updateBalances: boolean) =>
  Number(quantityAfter(p, updateBalances)) !== Number(p.currentQuantity);

export function filterJournalProducts(
  products: JournalProduct[],
  filter: JournalFilter,
  updateBalances: boolean,
): JournalProduct[] {
  switch (filter) {
    case 'new':
      return products.filter((p) => !p.match);
    case 'changed':
      return products.filter((p) => balanceChanges(p, updateBalances));
    case 'warnings':
      return products.filter((p) => p.warnings.length > 0);
    default:
      return products;
  }
}
