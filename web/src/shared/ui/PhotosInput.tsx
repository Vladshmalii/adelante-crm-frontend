import { PlusOutlined } from '@ant-design/icons';
import { App, Upload, type UploadFile } from 'antd';
import { useState } from 'react';

import { errorMessage, mediaUrl, uploadImage } from '@/shared/api';

const ACCEPT = 'image/jpeg,image/png,image/webp';

interface PhotosInputProps {
  value?: string[] | null;
  onChange?: (value: string[]) => void;
  /** Сколько фото можно добавить. */
  max?: number;
}

/**
 * Поле фотографий для Form: значение — адреса `/uploads/...`, по порядку (первое — обложка).
 * Файл загружается сразу при выборе.
 */
export function PhotosInput({ value, onChange, max = 10 }: PhotosInputProps) {
  const { message } = App.useApp();
  const urls = value ?? [];
  const [uploading, setUploading] = useState(0);

  const files: UploadFile[] = urls.map((url, i) => ({
    uid: url,
    name: `Фото ${i + 1}`,
    status: 'done',
    url: mediaUrl(url),
  }));
  if (uploading > 0)
    files.push({ uid: 'uploading', name: 'Завантаження…', status: 'uploading', percent: 50 });

  return (
    <Upload
      listType="picture-card"
      accept={ACCEPT}
      multiple
      fileList={files}
      showUploadList={{ showPreviewIcon: false }}
      onRemove={(file) => {
        onChange?.(urls.filter((url) => url !== file.uid));
        return false;
      }}
      beforeUpload={(file, batch) => {
        // Выбранные разом файлы грузим одной пачкой и добавляем вместе.
        if (file !== batch[0]) return false;
        setUploading(batch.length);
        void Promise.allSettled(batch.map((f) => uploadImage(f)))
          .then((results) => {
            const added: string[] = [];
            for (const r of results) {
              if (r.status === 'fulfilled') added.push(r.value);
              else void message.error(errorMessage(r.reason));
            }
            if (added.length) onChange?.([...urls, ...added].slice(0, max));
          })
          .finally(() => {
            setUploading(0);
          });
        return false;
      }}
    >
      {urls.length + uploading < max && (
        <div>
          <PlusOutlined />
          <div style={{ marginTop: 8 }}>Фото</div>
        </div>
      )}
    </Upload>
  );
}
