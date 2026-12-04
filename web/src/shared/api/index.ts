export { api, publicApi, refreshTokens } from './client';
export { mediaUrl, uploadImage } from './uploads';
export {
  ApiError,
  type ConflictRecord,
  conflictRecords,
  type CrossBranchConflict,
  crossBranchConflicts,
  errorMessage,
  unwrap,
} from './errors';
export type { components, paths } from './schema.gen';

import type { components } from './schema.gen';

/** Короткий доступ к схемам бекенда: `Schema<'ClientOut'>`. */
export type Schema<K extends keyof components['schemas']> = components['schemas'][K];
