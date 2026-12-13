import * as React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ToasterProps } from 'sonner';
import {
  ALERT_VARIANT_CONFIG,
  AlertCard,
  AlertStack,
  type AlertStackItem,
  type AlertVariant,
} from '@/components/ui/alert-stack';

const capturedToasterProps: ToasterProps[] = [];

vi.mock('sonner', () => ({
  Toaster: (props: ToasterProps) => {
    capturedToasterProps.push(props);
    return (
      <div data-testid="sonner-toaster" data-position={props.position} data-theme={props.theme} />
    );
  },
  toast: Object.assign(vi.fn(), {
    success: vi.fn(),
    info: vi.fn(),
    warning: vi.fn(),
    error: vi.fn(),
  }),
}));

vi.mock('@/hooks/useCanvasMotion', () => ({
  useCanvasMotion: () => React.createRef<HTMLElement>(),
}));

vi.mock('@/components/layout/Sidebar', () => ({
  Sidebar: () => <aside data-testid="mock-sidebar" />,
}));

vi.mock('@/components/layout/TopActions', () => ({
  TopActions: () => <div data-testid="mock-top-actions" />,
}));

vi.mock('@/components/panels', () => ({
  HistoryDrawer: () => null,
  SearchModal: () => null,
  LibraryDrawer: () => null,
}));

vi.mock('@/components/capture/QuickCaptureBar', () => ({
  QuickCaptureBar: () => null,
}));

vi.mock('@/stores/uiStore', () => {
  const useUIStore = Object.assign(
    (selector: (state: { isSidebarExpanded: boolean }) => unknown) =>
      selector({ isSidebarExpanded: false }),
    {
      persist: {
        rehydrate: vi.fn(),
      },
    },
  );
  return { useUIStore };
});

import { AppShell } from '@/components/layout/AppShell';

function mockMatchMedia(reducedMotion: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: (query: string): MediaQueryList => ({
      matches: query === '(prefers-reduced-motion: reduce)' ? reducedMotion : false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }),
  });
}

describe('AlertCard & ALERT_VARIANT_CONFIG', () => {
  it.each<{
    variant: AlertVariant;
    expectedRole: 'status' | 'alert';
    expectedBorder: string;
    expectedAccent: string;
  }>([
    {
      variant: 'success',
      expectedRole: 'status',
      expectedBorder: 'border-success',
      expectedAccent: 'text-success',
    },
    {
      variant: 'info',
      expectedRole: 'status',
      expectedBorder: 'border-foreground',
      expectedAccent: 'text-foreground',
    },
    {
      variant: 'warning',
      expectedRole: 'alert',
      expectedBorder: 'border-warning',
      expectedAccent: 'text-warning',
    },
    {
      variant: 'error',
      expectedRole: 'alert',
      expectedBorder: 'border-destructive',
      expectedAccent: 'text-destructive',
    },
  ])(
    'renders $variant variant with matching $expectedBorder border, $expectedAccent icon accent, and role="$expectedRole"',
    ({ variant, expectedRole, expectedBorder, expectedAccent }) => {
      expect(ALERT_VARIANT_CONFIG[variant].border).toBe(expectedBorder);
      expect(ALERT_VARIANT_CONFIG[variant].accent).toBe(expectedAccent);

      render(
        <AlertCard variant={variant} title={`${variant} title`} body={`${variant} details`} />,
      );

      const card = screen.getByRole(expectedRole);
      expect(card).toHaveClass('wm-alert-enter', 'rounded-2xl', expectedBorder, 'bg-background');
      expect(card).toHaveTextContent(`${variant} title`);
      expect(card).toHaveTextContent(`${variant} details`);

      const icon = card.querySelector('svg');
      expect(icon).not.toBeNull();
      expect(icon).toHaveAttribute('aria-hidden', 'true');
      expect(icon).toHaveClass(expectedAccent);
      expect(screen.queryByRole('button', { name: 'Dismiss' })).not.toBeInTheDocument();
    },
  );

  it('omits body when not provided and renders dismiss button when onDismiss is passed', () => {
    const onDismiss = vi.fn();
    render(<AlertCard variant="info" title="Heads up" onDismiss={onDismiss} />);

    const card = screen.getByRole('status');
    expect(card).toHaveTextContent('Heads up');
    expect(card.querySelectorAll('span')).toHaveLength(1);

    const dismissButton = screen.getByRole('button', { name: 'Dismiss' });
    expect(dismissButton).toHaveAttribute('type', 'button');
    fireEvent.click(dismissButton);
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });
});

describe('AlertStack', () => {
  const sampleItems: AlertStackItem[] = [
    { id: '1', variant: 'success', title: 'Synced', body: 'All notes indexed.' },
    { id: '2', variant: 'info', title: 'Background task', body: 'Embeddings queued.' },
    { id: '3', variant: 'warning', title: 'Quota notice', body: '85% storage used.' },
    { id: '4', variant: 'error', title: 'Sync failed', body: 'Check network connection.' },
  ];

  beforeEach(() => {
    vi.useFakeTimers();
    mockMatchMedia(false);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('renders all 4 variants with matching border colors and accessibility roles', () => {
    render(<AlertStack defaultItems={sampleItems} />);

    const statuses = screen.getAllByRole('status');
    const alerts = screen.getAllByRole('alert');
    expect(statuses).toHaveLength(2);
    expect(alerts).toHaveLength(2);

    expect(statuses[0]).toHaveClass('border-success');
    expect(statuses[1]).toHaveClass('border-foreground');
    expect(alerts[0]).toHaveClass('border-warning');
    expect(alerts[1]).toHaveClass('border-destructive');
  });

  it('animates dismissal for ~150ms before removing items and showing empty state in uncontrolled mode', () => {
    const onDismiss = vi.fn();
    render(
      <AlertStack
        defaultItems={[
          { id: 'a', variant: 'success', title: 'First alert' },
          { id: 'b', variant: 'error', title: 'Second alert' },
        ]}
        onDismiss={onDismiss}
      />,
    );

    const dismissButtons = screen.getAllByRole('button', { name: 'Dismiss' });
    fireEvent.click(dismissButtons[0]);

    // Still mounted while exiting smoothly
    const firstCard = screen.getByRole('status');
    expect(firstCard).toHaveAttribute('data-exiting', 'true');
    expect(firstCard).toHaveClass('opacity-0', 'scale-[0.98]');
    expect(onDismiss).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(150);
    });

    expect(onDismiss).toHaveBeenCalledWith('a');
    expect(screen.queryByText('First alert')).not.toBeInTheDocument();
    expect(screen.getByText('Second alert')).toBeInTheDocument();

    // Dismiss the final item
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    act(() => {
      vi.advanceTimersByTime(150);
    });

    expect(onDismiss).toHaveBeenCalledWith('b');
    const emptyState = screen.getByText("You're all caught up.");
    expect(emptyState).toBeInTheDocument();
    expect(emptyState).toHaveClass('wm-empty-enter', 'rounded-2xl', 'border-dashed');
  });

  it('dismisses immediately without exit delay when prefers-reduced-motion is reduce', () => {
    mockMatchMedia(true);
    const onDismiss = vi.fn();

    render(
      <AlertStack
        defaultItems={[{ id: 'only', variant: 'warning', title: 'Immediate dismiss' }]}
        onDismiss={onDismiss}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));

    expect(onDismiss).toHaveBeenCalledWith('only');
    expect(screen.queryByText('Immediate dismiss')).not.toBeInTheDocument();
    expect(screen.getByText("You're all caught up.")).toBeInTheDocument();
  });

  it('supports controlled items mode and customizable empty state props', () => {
    function ControlledHarness() {
      const [items, setItems] = React.useState<AlertStackItem[]>([
        { id: 10, variant: 'info', title: 'Controlled item' },
      ]);
      return (
        <AlertStack
          items={items}
          onDismiss={(id) => setItems((prev) => prev.filter((item) => item.id !== id))}
          emptyMessage="No pending notifications."
        />
      );
    }

    render(<ControlledHarness />);
    expect(screen.getByText('Controlled item')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    act(() => {
      vi.advanceTimersByTime(150);
    });

    expect(screen.queryByText('Controlled item')).not.toBeInTheDocument();
    expect(screen.getByText('No pending notifications.')).toBeInTheDocument();
  });

  it('hides empty state when hideEmptyState is true', () => {
    const { container } = render(<AlertStack defaultItems={[]} hideEmptyState />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('AppShell Toaster configuration', () => {
  beforeEach(() => {
    capturedToasterProps.length = 0;
  });

  it('configures Sonner Toaster with matching AlertCard tokens, icons, and borders', () => {
    render(
      <AppShell>
        <div>Workspace child</div>
      </AppShell>,
    );

    expect(screen.getByText('Workspace child')).toBeInTheDocument();
    expect(screen.getByTestId('sonner-toaster')).toBeInTheDocument();
    expect(capturedToasterProps).toHaveLength(1);

    const toasterProps = capturedToasterProps[0];
    expect(toasterProps.position).toBe('bottom-right');
    expect(toasterProps.theme).toBe('dark');
    expect(toasterProps.expand).toBe(true);
    expect(toasterProps.closeButton).toBe(true);

    expect(toasterProps.toastOptions?.unstyled).toBe(true);
    expect(toasterProps.toastOptions?.classNames).toMatchObject({
      toast:
        'flex w-full max-w-sm items-start gap-3 rounded-2xl border border-foreground bg-black p-4 text-foreground shadow-sm relative transition-all duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
      success: '!border-success',
      info: '!border-foreground',
      warning: '!border-warning',
      error: '!border-destructive',
      default: '!border-foreground',
      icon: 'mt-0.5 size-5 shrink-0',
      content: 'flex min-w-0 flex-1 flex-col gap-0.5',
      title: 'text-sm font-semibold text-foreground',
      description: 'text-xs text-muted-foreground',
      closeButton:
        'ml-auto shrink-0 text-muted-foreground hover:text-foreground cursor-pointer bg-transparent border-0 static order-last p-0.5',
    });

    // Render and inspect the custom icons passed to Sonner Toaster
    const { container } = render(
      <div>
        {toasterProps.icons?.success}
        {toasterProps.icons?.info}
        {toasterProps.icons?.warning}
        {toasterProps.icons?.error}
        {toasterProps.icons?.close}
      </div>,
    );

    const svgs = container.querySelectorAll('svg');
    expect(svgs).toHaveLength(5);
    expect(svgs[0]).toHaveClass('size-5', 'text-success');
    expect(svgs[1]).toHaveClass('size-5', 'text-foreground');
    expect(svgs[2]).toHaveClass('size-5', 'text-warning');
    expect(svgs[3]).toHaveClass('size-5', 'text-destructive');
    expect(svgs[4]).toHaveClass('size-4');
    svgs.forEach((svg) => {
      expect(svg).toHaveAttribute('aria-hidden', 'true');
    });
  });
});
