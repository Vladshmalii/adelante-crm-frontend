/**
 * Подпись записи: имя клиента, а у записи без клиента — её услуги (без «без імені»).
 */
export function recordTitle(record: {
  client: { name: string } | null;
  services: { name: string }[];
}): string {
  return record.client?.name ?? (record.services.map((s) => s.name).join(', ') || 'Запис');
}
