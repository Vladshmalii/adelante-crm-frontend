import { describe, expect, it } from 'vitest';

import {
  type AltegioPreview,
  type AltegioService,
  filterServices,
  groupServices,
  initialOptions,
  isArchived,
  mappedCount,
  serviceMasters,
  summarize,
} from './altegio-import';

const service = (patch: Partial<AltegioService>): AltegioService => ({
  externalId: '1',
  name: 'Стрижка',
  category: 'Перукарські',
  priceFrom: '400.00',
  priceTo: '400.00',
  durationMinutes: 60,
  description: null,
  masterExternalIds: [],
  masterOverrides: [],
  match: null,
  warnings: [],
  ...patch,
});

const preview: AltegioPreview = {
  categories: [
    { name: 'Перукарські', servicesCount: 2, existingCategoryId: 'c1', looksLikeMaterials: false },
    { name: 'Манікюр', servicesCount: 1, existingCategoryId: null, looksLikeMaterials: false },
    { name: 'Фарби', servicesCount: 1, existingCategoryId: null, looksLikeMaterials: true },
    { name: 'Візаж', servicesCount: 1, existingCategoryId: null, looksLikeMaterials: false },
  ],
  services: [
    service({
      externalId: '1',
      match: { serviceId: 's1', name: 'Стрижка', by: 'ref', archived: false },
      masterExternalIds: ['m1', 'm2', 'm3'],
    }),
    service({ externalId: '2', name: 'Укладка', warnings: ['price_range'] }),
    service({ externalId: '3', name: 'Манікюр', category: 'Манікюр' }),
    service({ externalId: '4', name: 'Фарба', category: 'Фарби', durationMinutes: 0 }),
    // Архивная: пропускается, её новая категория не создаётся
    service({
      externalId: '5',
      name: 'Макіяж',
      category: 'Візаж',
      match: { serviceId: 's5', name: 'Макіяж', by: 'ref', archived: true },
    }),
  ],
  masters: [
    {
      externalId: 'm1',
      servicesCount: 1,
      categories: [],
      sampleServices: [],
      mappedMasterId: 'u1',
    },
    {
      externalId: 'm2',
      servicesCount: 1,
      categories: [],
      sampleServices: [],
      mappedMasterId: null,
    },
  ],
  errors: [],
};

describe('altegio import model', () => {
  it('начальные решения: сохранённые мастера, материалы сняты', () => {
    const options = initialOptions(preview);
    expect(options.skipCategories).toEqual(['Фарби']);
    expect(options.masters).toEqual({ m1: 'u1', m2: null });
    expect(options.priceSource).toBe('from');
    expect(mappedCount(options.masters)).toBe(1);
  });

  it('итог зависит от снятых категорий, архивные — в пропущенных', () => {
    expect(preview.services.filter(isArchived).map((s) => s.externalId)).toEqual(['5']);
    expect(summarize(preview, ['Фарби'])).toEqual({
      created: 2,
      updated: 1,
      skipped: 2,
      newCategories: 1,
      total: 3,
    });
    expect(summarize(preview, ['Фарби', 'Манікюр'])).toEqual({
      created: 1,
      updated: 1,
      skipped: 3,
      newCategories: 0,
      total: 2,
    });
  });

  it('мастера услуги: наши без повторов и число без привязки', () => {
    const [s] = preview.services;
    if (!s) throw new Error('нет услуги');
    expect(serviceMasters(s, { m1: 'u1', m2: 'u1' })).toEqual({ ids: ['u1'], unmapped: 1 });
    expect(serviceMasters(s, {})).toEqual({ ids: [], unmapped: 3 });
  });

  it('фильтр и группировка по категориям', () => {
    expect(filterServices(preview.services, 'new').map((s) => s.externalId)).toEqual([
      '2',
      '3',
      '4',
    ]);
    expect(filterServices(preview.services, 'update').map((s) => s.externalId)).toEqual(['1']);
    expect(filterServices(preview.services, 'warnings').map((s) => s.externalId)).toEqual(['2']);
    const groups = groupServices(preview.services, ['Фарби']);
    expect(groups.map((g) => [g.name, g.services.length, g.skipped])).toEqual([
      ['Перукарські', 2, false],
      ['Манікюр', 1, false],
      ['Фарби', 1, true],
      ['Візаж', 1, false],
    ]);
  });
});
