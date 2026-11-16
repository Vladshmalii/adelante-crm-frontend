import type { Schema } from '@/shared/api';

export type AltegioPreview = Schema<'ServicesImportPreviewOut'>;
export type AltegioService = Schema<'ServicesImportServiceOut'>;
export type AltegioMaster = Schema<'ServicesImportMasterOut'>;
export type AltegioWarning = Schema<'ServicesImportWarning'>;
export type AltegioImportResult = Schema<'ServicesImportResultOut'>;

/** Решения администратора — поле `options` запроса commit (backend/docs/altegio-services.md, §3). */
export interface AltegioImportOptions {
  priceSource: 'from' | 'to';
  skipCategories: string[];
  /** ID мастера в Altegio → наш мастер; null — не привязывать. */
  masters: Record<string, string | null>;
  zeroDurationMinutes: number;
}

/** Длительность вместо нулевой — так бекенд делает по умолчанию. */
export const ZERO_DURATION_MINUTES = 15;

export const warningLabels: Record<AltegioWarning, string> = {
  zero_duration: `Тривалість 0 — буде ${ZERO_DURATION_MINUTES} хв`,
  price_range: 'Ціна «від–до»: переноситься одне значення',
  online_name_differs: 'Назва для онлайн-запису відрізняється — не переноситься',
  master_overrides: 'Індивідуальні ціни майстрів не переносяться',
};

/** Начальные решения: сохранённые сопоставления мастеров, «схоже на матеріали» — сняты. */
export function initialOptions(preview: AltegioPreview): AltegioImportOptions {
  return {
    priceSource: 'from',
    skipCategories: preview.categories.filter((c) => c.looksLikeMaterials).map((c) => c.name),
    masters: Object.fromEntries(preview.masters.map((m) => [m.externalId, m.mappedMasterId])),
    zeroDurationMinutes: ZERO_DURATION_MINUTES,
  };
}

export const mappedCount = (masters: AltegioImportOptions['masters']) =>
  Object.values(masters).filter(Boolean).length;

export interface ImportSummary {
  created: number;
  updated: number;
  skipped: number;
  newCategories: number;
  /** Услуг к импорту: созданные + обновлённые. */
  total: number;
}

/** Найдена по ссылке или UUID, но в архиве: импорт её пропускает (архивировали намеренно). */
export const isArchived = (service: AltegioService) => service.match?.archived === true;

/** Пропущенные — услуги снятых категорий и архивные. */
export function summarize(preview: AltegioPreview, skipCategories: string[]): ImportSummary {
  const skip = new Set(skipCategories);
  let created = 0;
  let updated = 0;
  let skipped = 0;
  const importing = new Set<string>();
  for (const s of preview.services) {
    if (skip.has(s.category) || isArchived(s)) {
      skipped += 1;
      continue;
    }
    importing.add(s.category);
    if (s.match) updated += 1;
    else created += 1;
  }
  // Категория создаётся, только если в неё попадёт хотя бы одна услуга
  const newCategories = preview.categories.filter(
    (c) => importing.has(c.name) && !c.existingCategoryId,
  ).length;
  return { created, updated, skipped, newCategories, total: created + updated };
}

/** Наши мастера услуги (без повторов) и сколько ID из файла остались без привязки. */
export function serviceMasters(
  service: AltegioService,
  masters: AltegioImportOptions['masters'],
): { ids: string[]; unmapped: number } {
  const ids = new Set<string>();
  let unmapped = 0;
  for (const externalId of service.masterExternalIds) {
    const id = masters[externalId];
    if (id) ids.add(id);
    else unmapped += 1;
  }
  return { ids: [...ids], unmapped };
}

export type ServiceFilter = 'all' | 'new' | 'update' | 'warnings';

export const serviceFilterLabels: Record<ServiceFilter, string> = {
  all: 'Усі',
  new: 'Нові',
  update: 'Оновлення',
  warnings: 'З попередженнями',
};

export function filterServices(
  services: readonly AltegioService[],
  filter: ServiceFilter,
): AltegioService[] {
  switch (filter) {
    case 'new':
      return services.filter((s) => !s.match);
    case 'update':
      return services.filter((s) => s.match && !isArchived(s));
    case 'warnings':
      return services.filter((s) => s.warnings.length > 0);
    default:
      return [...services];
  }
}

export interface CategoryBlock {
  name: string;
  skipped: boolean;
  services: AltegioService[];
}

/** Услуги по категориям в порядке файла; пустые после фильтра категории не показываем. */
export function groupServices(
  services: readonly AltegioService[],
  skipCategories: string[],
): CategoryBlock[] {
  const skip = new Set(skipCategories);
  const blocks = new Map<string, CategoryBlock>();
  for (const s of services) {
    const block = blocks.get(s.category) ?? {
      name: s.category,
      skipped: skip.has(s.category),
      services: [],
    };
    block.services.push(s);
    blocks.set(s.category, block);
  }
  return [...blocks.values()];
}
