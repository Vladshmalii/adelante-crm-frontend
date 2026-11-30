import { App } from 'antd';

import { crossBranchConflicts } from '@/shared/api';

import { CrossBranchConflicts } from './CrossBranchConflicts';

/** Запись отменили в диалоге «Майстер зайнятий в іншій філії». */
export const CROSS_BRANCH_DECLINED = Symbol('cross-branch-declined');

/**
 * Сохранение записи с учётом других филиалов мастера: бекенд отвечает 409
 * `cross_branch_conflict` — спрашиваем подтверждение и повторяем с `confirmCrossBranch`.
 * Отказ в диалоге — `CROSS_BRANCH_DECLINED` (вызывающий молча закрывает операцию).
 */
export function useCrossBranchConfirm() {
  const { modal } = App.useApp();
  return async <T,>(
    attempt: (confirmCrossBranch: boolean) => Promise<T>,
  ): Promise<T | typeof CROSS_BRANCH_DECLINED> => {
    try {
      return await attempt(false);
    } catch (error) {
      const conflicts = crossBranchConflicts(error);
      if (!conflicts) throw error;
      const confirmed = await new Promise<boolean>((resolve) => {
        modal.confirm({
          title: 'Майстер зайнятий в іншій філії',
          content: <CrossBranchConflicts conflicts={conflicts} />,
          okText: 'Записати все одно',
          cancelText: 'Скасувати',
          width: 480,
          onOk: () => {
            resolve(true);
          },
          onCancel: () => {
            resolve(false);
          },
        });
      });
      if (!confirmed) return CROSS_BRANCH_DECLINED;
      return attempt(true);
    }
  };
}
