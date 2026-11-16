import { screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test/render';

const movement = (patch: Record<string, unknown>) => ({
  id: crypto.randomUUID(),
  productId: 'p1',
  type: 'sale',
  delta: '-1',
  quantityAfter: '4',
  reason: null,
  recordId: null,
  author: { id: null, name: 'Адмін' },
  createdAt: '2026-10-05T09:00:00Z',
  affectsStock: true,
  importBatchId: null,
  counterparty: null,
  costAmount: null,
  externalPurpose: null,
  ...patch,
});

const movements = [
  movement({ id: 'own', reason: 'Продаж: чек 1' }),
  movement({
    id: 'hist',
    type: 'receipt',
    delta: '10',
    quantityAfter: '-32.11',
    affectsStock: false,
    importBatchId: 'b1',
    counterparty: 'Постачальник',
    costAmount: '1620.00',
    externalPurpose: 'Прихід товару',
  }),
];

vi.stubGlobal(
  'fetch',
  vi.fn(() =>
    Promise.resolve(
      new Response(JSON.stringify({ data: movements, meta: { page: 1, perPage: 20, total: 2 } }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  ),
);
const { MovementsDrawer } = await import('./MovementsDrawer');

describe('MovementsDrawer', () => {
  it('исторические операции — с тегом «Altegio», контрагентом и себестоимостью', async () => {
    await renderWithProviders(
      <MovementsDrawer
        product={{
          id: 'p1',
          name: 'Шампунь',
          unit: 'pcs',
          quantity: '4',
          stockStatus: 'in_stock',
          isActive: true,
        }}
        onClose={() => undefined}
      />,
    );
    expect(await screen.findByText('Altegio')).toBeInTheDocument();
    expect(screen.getAllByText('Altegio')).toHaveLength(1);
    expect(screen.getByText('Постачальник')).toBeInTheDocument();
    expect(screen.getByText(/1\s?620/)).toBeInTheDocument();
  });
});
