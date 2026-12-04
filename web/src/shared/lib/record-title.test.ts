import { describe, expect, it } from 'vitest';

import { recordTitle } from './record-title';

describe('подпись записи', () => {
  it('имя клиента', () => {
    expect(recordTitle({ client: { name: 'Оксана' }, services: [{ name: 'Стрижка' }] })).toBe(
      'Оксана',
    );
  });

  it('без клиента — услуги, а не «без імені»', () => {
    expect(
      recordTitle({ client: null, services: [{ name: 'Стрижка' }, { name: 'Укладка' }] }),
    ).toBe('Стрижка, Укладка');
  });
});
