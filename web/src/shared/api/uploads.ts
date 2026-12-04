import { env } from '@/shared/config';

import { api } from './client';
import { unwrap } from './errors';
import type { components } from './schema.gen';

/** Загрузить изображение (JPEG, PNG, WebP до 10 МБ) → адрес `/uploads/...` для полей `*Url(s)`. */
export async function uploadImage(file: File): Promise<string> {
  const form = new FormData();
  form.append('file', file);
  return unwrap(
    await api.POST('/api/admin/v1/uploads', {
      body: form as unknown as components['schemas']['Body_upload_file_api_admin_v1_uploads_post'],
    }),
  ).data.url;
}

/**
 * Адрес загруженного файла для `<img>`. Бекенд отдаёт `/uploads/...` относительно своего домена,
 * а приложение открыто на другом — добавляем адрес API. Полные адреса не трогаем.
 */
export function mediaUrl(url: string): string;
export function mediaUrl(url: string | null | undefined): string | undefined;
export function mediaUrl(url: string | null | undefined): string | undefined {
  if (!url) return undefined;
  if (/^(https?:|data:|blob:)/.test(url)) return url;
  return `${env.apiUrl.replace(/\/$/, '')}${url.startsWith('/') ? '' : '/'}${url}`;
}
