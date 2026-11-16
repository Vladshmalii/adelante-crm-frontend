import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { screen, waitFor, within } from '@testing-library/react';
import { render } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App as AntApp } from 'antd';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { api } from '@/shared/api';

import type { AltegioImportResult, AltegioPreview } from '../model/altegio-import';
import { AltegioImportModal } from './AltegioImportModal';

const PREVIEW: AltegioPreview = {
  categories: [
    { name: 'Перукарські', servicesCount: 1, existingCategoryId: null, looksLikeMaterials: false },
    { name: 'Фарби', servicesCount: 1, existingCategoryId: null, looksLikeMaterials: true },
  ],
  services: [
    {
      externalId: '10',
      name: 'Стрижка складна',
      category: 'Перукарські',
      priceFrom: '400.00',
      priceTo: '600.00',
      durationMinutes: 60,
      description: null,
      masterExternalIds: ['111', '222'],
      masterOverrides: [],
      match: null,
      warnings: ['price_range'],
    },
    {
      externalId: '30',
      name: 'Стрижка архівна',
      category: 'Перукарські',
      priceFrom: '300.00',
      priceTo: '300.00',
      durationMinutes: 30,
      description: null,
      masterExternalIds: ['111'],
      masterOverrides: [],
      match: { serviceId: 's30', name: 'Стрижка архівна', by: 'ref', archived: true },
      warnings: [],
    },
    {
      externalId: '20',
      name: 'Фарба',
      category: 'Фарби',
      priceFrom: '6.50',
      priceTo: '6.50',
      durationMinutes: 0,
      description: null,
      masterExternalIds: ['111'],
      masterOverrides: [],
      match: null,
      warnings: ['zero_duration'],
    },
  ],
  masters: [
    {
      externalId: '111',
      servicesCount: 2,
      categories: ['Перукарські', 'Фарби'],
      sampleServices: ['Стрижка складна', 'Фарба'],
      mappedMasterId: null,
    },
    {
      externalId: '222',
      servicesCount: 1,
      categories: ['Перукарські'],
      sampleServices: ['Стрижка складна'],
      mappedMasterId: null,
    },
  ],
  errors: [],
};

const RESULT: AltegioImportResult = {
  batchId: 'b1',
  createdServices: 1,
  updatedServices: 0,
  createdCategories: 1,
  skippedServices: 2,
  archivedServices: 1,
  linkedMasters: 1,
  errors: [],
};

const STAFF = [{ id: 'u1', firstName: 'Ольга', lastName: 'Петренко' }];

/** Ответ openapi-fetch с конвертом { data }; never — подходит под тип любого эндпоинта. */
const ok = (data: unknown) => ({ data: { data }, response: new Response() }) as never;

function setup() {
  let resolvePreview: (value: unknown) => void = () => undefined;
  const post = vi.spyOn(api, 'POST').mockImplementation(((path: string) => {
    if (path.endsWith('/preview'))
      return new Promise((resolve) => {
        resolvePreview = () => {
          resolve(ok(PREVIEW));
        };
      });
    return Promise.resolve(ok(RESULT));
  }) as never);
  vi.spyOn(api, 'GET').mockResolvedValue(ok(STAFF));

  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={queryClient}>
      <AntApp>
        <AltegioImportModal onClose={onClose} />
      </AntApp>
    </QueryClientProvider>,
  );
  return {
    post,
    invalidate,
    onClose,
    resolvePreview: () => {
      resolvePreview(null);
    },
  };
}

// Таблицы antd со scroll.y следят за размером — в jsdom ResizeObserver нет.
class ResizeObserverStub {
  observe = () => undefined;
  unobserve = () => undefined;
  disconnect = () => undefined;
}
vi.stubGlobal('ResizeObserver', ResizeObserverStub);

afterEach(() => {
  vi.restoreAllMocks();
});

const nextButton = () => screen.getByRole('button', { name: 'Далі' });

describe('AltegioImportModal', () => {
  it('проходит шаги: файл → майстри → перевірка → результат', async () => {
    const user = userEvent.setup();
    const { post, invalidate, onClose, resolvePreview } = setup();

    // «Далі» заблокирована до ответа preview
    expect(nextButton()).toBeDisabled();
    const input = document.querySelector<HTMLInputElement>('input[type=file]');
    if (!input) throw new Error('нет input[type=file]');
    await user.upload(input, new File(['x'], 'services.xls'));
    expect(post).toHaveBeenCalledTimes(1);
    expect(nextButton()).toBeDisabled();
    resolvePreview();
    await waitFor(() => {
      expect(nextButton()).toBeEnabled();
    });

    // Шаг 2: сопоставляем 111 → Петренко Ольга
    await user.click(nextButton());
    expect(await screen.findByText('Зіставлено 0 з 2')).toBeInTheDocument();
    await user.click(screen.getByRole('combobox', { name: 'Майстер для ID 111' }));
    await user.click(await screen.findByTitle('Петренко Ольга'));
    expect(await screen.findByText('Зіставлено 1 з 2')).toBeInTheDocument();

    // Шаг 3: тег нашего мастера, «Фарби» сняты как материалы
    await user.click(nextButton());
    const haircut = (await screen.findByText('Стрижка складна')).closest('tr');
    if (!haircut) throw new Error('нет строки услуги');
    expect(within(haircut).getByText('Петренко Ольга')).toBeInTheDocument();
    expect(within(haircut).getByText("+1 без прив'язки")).toBeInTheDocument();
    // Архивная услуга — тег пропуска, в итоге среди пропущенных
    const archivedRow = screen.getByText('Стрижка архівна').closest('tr');
    if (!archivedRow) throw new Error('нет строки архивной услуги');
    expect(within(archivedRow).getByText('В архіві — пропуск')).toBeInTheDocument();
    expect(archivedRow).toHaveStyle({ opacity: '0.45' });
    expect(
      screen.getByText('Буде створено 1 · оновлено 0 · пропущено 2 · нових категорій 1'),
    ).toBeInTheDocument();

    // Включение категории меняет итог
    await user.click(screen.getByRole('checkbox', { name: /Фарби/ }));
    expect(
      screen.getByText('Буде створено 2 · оновлено 0 · пропущено 1 · нових категорій 2'),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('checkbox', { name: /Фарби/ }));

    // Импорт: опции уходят в запрос
    await user.click(screen.getByRole('button', { name: /Імпортувати 1 послугу/ }));
    expect(await screen.findByText('Імпорт завершено')).toBeInTheDocument();
    const calls = post.mock.calls as unknown as unknown[][];
    const form = (calls[1]?.[1] as { body: FormData }).body;
    expect(JSON.parse(form.get('options') as string)).toEqual({
      priceSource: 'from',
      skipCategories: ['Фарби'],
      masters: { '111': 'u1', '222': null },
      zeroDurationMinutes: 15,
    });

    // «Готово» перечитывает услуги и категории
    expect(invalidate).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Готово' }));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['services'] });
    expect(onClose).toHaveBeenCalled();
  });
});
