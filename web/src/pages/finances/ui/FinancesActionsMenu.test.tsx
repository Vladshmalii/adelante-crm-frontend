import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { FinancesActionsMenu } from './FinancesActionsMenu';

describe('FinancesActionsMenu', () => {
  it('на вкладке с периодом — экспорты, импорт и история', async () => {
    const onSelect = vi.fn();
    render(<FinancesActionsMenu periodic onSelect={onSelect} />);
    await userEvent.click(screen.getByRole('button', { name: /Експорт/ }));
    expect(await screen.findByText('Звіт по операціях')).toBeInTheDocument();
    expect(screen.getByText('Журнал у форматі Altegio')).toBeInTheDocument();
    await userEvent.click(screen.getByText('Історія імпортів'));
    expect(onSelect).toHaveBeenCalledWith('history');
  });

  it('на «Методи оплат і каси» — только импорт и история', async () => {
    const onSelect = vi.fn();
    render(<FinancesActionsMenu periodic={false} onSelect={onSelect} />);
    expect(screen.queryByRole('button', { name: /Експорт/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /Імпорт/ }));
    expect(await screen.findByText('Імпорт журналу з Altegio')).toBeInTheDocument();
    expect(screen.queryByText('Звіт по операціях')).not.toBeInTheDocument();
    expect(screen.queryByText('Журнал у форматі Altegio')).not.toBeInTheDocument();
    await userEvent.click(screen.getByText('Імпорт журналу з Altegio'));
    expect(onSelect).toHaveBeenCalledWith('import');
  });
});
