import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { api, type Schema, unwrap } from '@/shared/api';

import { staffKeys } from './staff.queries';

/** Мастер в нескольких филиалах (backend/docs/multi-branch-masters.md). */
export const networkKeys = {
  candidates: [...staffKeys.all, 'network', 'candidates'] as const,
  travel: (id: string) => [...staffKeys.all, 'network', 'travel', id] as const,
};

/** Мастера других филиалов, которых ещё нет в этом салоне. */
export const masterCandidatesQueryOptions = () =>
  queryOptions({
    queryKey: networkKeys.candidates,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/network/masters/candidates', { signal })).data,
  });

/** Дорога мастера от этого салона до других его филиалов (своё время и время пары). */
export const masterTravelQueryOptions = (id: string) =>
  queryOptions({
    queryKey: networkKeys.travel(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/admin/v1/network/masters/{master_id}/travel', {
          params: { path: { master_id: id } },
          signal,
        }),
      ).data,
  });

export function useAttachMaster() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, body }: { id: string; body: Schema<'AttachIn'> }) =>
      unwrap(
        await api.POST('/api/admin/v1/network/masters/{master_id}/attach', {
          params: { path: { master_id: id } },
          body,
        }),
      ).data,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: staffKeys.all });
      void queryClient.invalidateQueries({ queryKey: ['schedule'] });
    },
  });
}

/** Склеить два профиля одного человека: всё из `sourceId` переходит в `targetId`. */
export function useMergeMasters() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: Schema<'MergeIn'>) =>
      unwrap(await api.POST('/api/admin/v1/network/masters/merge', { body })).data,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: staffKeys.all });
      void queryClient.invalidateQueries({ queryKey: ['schedule'] });
      void queryClient.invalidateQueries({ queryKey: ['records'] });
    },
  });
}

export function useSaveMasterTravel(id: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (items: Schema<'TravelTimeIn'>[]) =>
      unwrap(
        await api.PUT('/api/admin/v1/network/masters/{master_id}/travel', {
          params: { path: { master_id: id } },
          body: { items },
        }),
      ).data,
    onSuccess: (rows) => {
      queryClient.setQueryData(networkKeys.travel(id), rows);
      void queryClient.invalidateQueries({ queryKey: ['records'] });
    },
  });
}
