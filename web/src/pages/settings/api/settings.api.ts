import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { api, type Schema, unwrap } from '@/shared/api';
import { meQueryOptions } from '@/shared/auth';

export const settingsKeys = {
  salon: ['settings', 'salon'] as const,
  schedule: ['settings', 'schedule'] as const,
  notifications: ['settings', 'notifications'] as const,
  sms: ['settings', 'sms'] as const,
  telegramBot: ['settings', 'telegram-bot'] as const,
  travel: ['settings', 'travel-times'] as const,
};

/** Время на дорогу от этого салона до остальных доступных (мастер в нескольких филиалах). */
export const travelTimesQueryOptions = () =>
  queryOptions({
    queryKey: settingsKeys.travel,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/network/travel-times', { signal })).data,
  });

/** Сохранить время на дорогу; `minutes: null` — вернуть значение по умолчанию. */
export function useSaveTravelTimes() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (items: Schema<'TravelTimeIn'>[]) =>
      unwrap(await api.PUT('/api/admin/v1/network/travel-times', { body: { items } })).data,
    onSuccess: (rows) => {
      queryClient.setQueryData(settingsKeys.travel, rows);
      // Блоки «місто / район» и свободное время в Розкладі считаются с дорогой.
      void queryClient.invalidateQueries({ queryKey: ['records'] });
    },
  });
}

export const salonInfoQueryOptions = () =>
  queryOptions({
    queryKey: settingsKeys.salon,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/settings/salon', { signal })).data,
  });

export const salonScheduleQueryOptions = () =>
  queryOptions({
    queryKey: settingsKeys.schedule,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/settings/schedule', { signal })).data,
  });

export function useUpdateSalonInfo() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: Schema<'SalonInfoPatchIn'>) =>
      unwrap(await api.PATCH('/api/admin/v1/settings/salon', { body })).data,
    onSuccess: (salon) => {
      queryClient.setQueryData(settingsKeys.salon, salon);
      // Название салона в переключателе берётся из /auth/me.
      void queryClient.invalidateQueries({ queryKey: meQueryOptions.queryKey });
    },
  });
}

/**
 * Часы салона. Бекенд подгоняет под них будущие смены и возвращает отчёт `shifts`
 * (обрезано, удалено, конфликты с записями).
 */
export function useSaveSalonSchedule() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (week: Record<string, Schema<'SalonDay'>>) =>
      unwrap(await api.PUT('/api/admin/v1/settings/schedule', { body: { week } })).data,
    onSuccess: ({ configured, week }) => {
      queryClient.setQueryData(settingsKeys.schedule, { configured, week });
      // Смены и рабочее время мастеров могли измениться.
      void queryClient.invalidateQueries({ queryKey: ['shifts'] });
      void queryClient.invalidateQueries({ queryKey: ['schedule'] });
    },
  });
}

export const notificationSettingsQueryOptions = () =>
  queryOptions({
    queryKey: settingsKeys.notifications,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/settings/notifications', { signal })).data,
  });

/** За сколько минут до визита напоминать клиенту (действует на ещё не отправленные). */
export function useUpdateNotificationSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: Schema<'NotificationSettingsPatchIn'>) =>
      unwrap(await api.PATCH('/api/admin/v1/settings/notifications', { body })).data,
    onSuccess: (value) => {
      queryClient.setQueryData(settingsKeys.notifications, value);
    },
  });
}

/** Свой кабинет AlphaSMS салона: ключ отдаётся только маской. */
export const smsSettingsQueryOptions = () =>
  queryOptions({
    queryKey: settingsKeys.sms,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/settings/sms', { signal })).data,
  });

/** API-ключ и альфа-имя AlphaSMS; пустая строка — очистить. */
export function useUpdateSmsSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: Schema<'SmsSettingsPatchIn'>) =>
      unwrap(await api.PATCH('/api/admin/v1/settings/sms', { body })).data,
    onSuccess: (value) => {
      queryClient.setQueryData(settingsKeys.sms, value);
    },
  });
}

/** Проверка ключа — баланс кабинета AlphaSMS (SMS не отправляется). */
export function useCheckSmsSettings() {
  return useMutation({
    mutationFn: async (body: Schema<'SmsCheckIn'>) =>
      unwrap(await api.POST('/api/admin/v1/settings/sms/check', { body })).data,
  });
}

/** Telegram-бот сети (только суперюзер): токен отдаётся маской. */
export const telegramBotQueryOptions = () =>
  queryOptions({
    queryKey: settingsKeys.telegramBot,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/admin/v1/telegram/bot', { signal })).data,
  });

/** Новый токен: бекенд проверяет его через getMe и сохраняет имя бота. */
export function useSaveTelegramBot() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (token: string) =>
      unwrap(await api.PUT('/api/admin/v1/telegram/bot', { body: { token } })).data,
    onSuccess: (value) => {
      queryClient.setQueryData(settingsKeys.telegramBot, value);
    },
  });
}

/** Убрать токен из CRM — бот вернётся к токену из окружения сервера. */
export function useDeleteTelegramBot() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => unwrap(await api.DELETE('/api/admin/v1/telegram/bot')).data,
    onSuccess: (value) => {
      queryClient.setQueryData(settingsKeys.telegramBot, value);
    },
  });
}
