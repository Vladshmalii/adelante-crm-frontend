import { describe, expect, it } from 'vitest';

import { env } from '@/shared/config';

import { mediaUrl } from './uploads';

describe('адрес загруженного файла', () => {
  it('относительный /uploads — на домен API', () => {
    expect(mediaUrl('/uploads/s/1.jpg')).toBe(`${env.apiUrl.replace(/\/$/, '')}/uploads/s/1.jpg`);
  });

  it('полный адрес и пустое значение не трогает', () => {
    expect(mediaUrl('https://cdn.example/a.png')).toBe('https://cdn.example/a.png');
    expect(mediaUrl(null)).toBeUndefined();
  });
});
