import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';
import { TopActions } from '@/components/layout/TopActions';
import { useUIStore } from '@/stores/uiStore';

beforeEach(() => {
  useUIStore.setState({ isIncognitoMode: false });
});

describe('TopActions', () => {
  it('renders a single temporary-chat control that toggles incognito mode', async () => {
    const user = userEvent.setup();
    render(<TopActions />);
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(1);
    expect(buttons[0]).toHaveAttribute('aria-pressed', 'false');
    await user.click(buttons[0]);
    expect(useUIStore.getState().isIncognitoMode).toBe(true);
    expect(buttons[0]).toHaveAttribute('aria-pressed', 'true');
  });
});
