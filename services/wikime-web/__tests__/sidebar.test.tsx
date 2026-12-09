import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '@/components/layout/Sidebar';
import { useUIStore } from '@/stores/uiStore';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => '/chat',
}));

beforeAll(() => {
  if (typeof globalThis.ResizeObserver === 'undefined') {
    globalThis.ResizeObserver = class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
  }
});

beforeEach(() => {
  useUIStore.setState({ isSidebarExpanded: true, isSearchModalOpen: false });
});

describe('Sidebar', () => {
  it('shows the full navigation, workspace group and history when expanded', () => {
    render(<Sidebar />);
    const aside = screen.getByRole('complementary', { name: 'Navigation sidebar' });
    expect(aside).toHaveAttribute('data-state', 'expanded');
    expect(screen.getByText('Workspace')).toBeInTheDocument();
    expect(screen.getByText('All')).toBeInTheDocument();
    expect(screen.getByText('Architecture Patterns Deep Dive')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument();
  });

  it('collapses to an icon rail that hides secondary sections', async () => {
    const user = userEvent.setup();
    render(<Sidebar />);
    await user.click(screen.getByRole('button', { name: 'Collapse sidebar' }));

    expect(useUIStore.getState().isSidebarExpanded).toBe(false);
    const aside = screen.getByRole('complementary', { name: 'Navigation sidebar' });
    expect(aside).toHaveAttribute('data-state', 'collapsed');
    expect(screen.queryByText('Workspace')).not.toBeInTheDocument();
    expect(screen.queryByText('Architecture Patterns Deep Dive')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Settings' })).toBeInTheDocument();
  });

  it('moves search into the header when expanded and opens the search modal', async () => {
    const user = userEvent.setup();
    render(<Sidebar />);
    await user.click(screen.getByRole('button', { name: 'Search' }));
    expect(useUIStore.getState().isSearchModalOpen).toBe(true);
  });

  it('filters the conversation list by title', async () => {
    const user = userEvent.setup();
    render(<Sidebar />);
    await user.click(screen.getByRole('button', { name: 'Filter conversations' }));
    await user.type(screen.getByLabelText('Filter conversations by title'), 'postgres');
    expect(screen.getByText('PostgreSQL vs Qdrant Vector Setup')).toBeInTheDocument();
    expect(screen.queryByText('Architecture Patterns Deep Dive')).not.toBeInTheDocument();
  });
});
