import * as React from 'react';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ShieldCheck, Sparkles } from 'lucide-react';
import { describe, expect, it, vi } from 'vitest';
import {
  ModalCard,
  ModalCardFeature,
  ModalCardPrimaryButton,
  ModalCardSecondaryButton,
} from '@/components/ui/modal-card';

type ControlledModalFixtureProps = {
  title?: string;
  description?: string;
  notice?: React.ReactNode;
  showTrigger?: boolean;
  initialOpen?: boolean;
  onConfirm?: () => Promise<void>;
  onOpenChangeSpy?: (open: boolean) => void;
};

function ControlledModalFixture(props: ControlledModalFixtureProps) {
  const {
    title = 'Upgrade your workspace',
    notice = (
      <>
        Need more details? <a href="#docs">Read workspace documentation</a>.
      </>
    ),
    showTrigger = true,
    initialOpen = false,
    onConfirm = async () => {},
    onOpenChangeSpy,
  } = props;
  const description =
    'description' in props
      ? props.description
      : 'Unlock collaborative knowledge graphs and fast retrieval.';
  const [open, setOpen] = React.useState(initialOpen);
  const [pending, setPending] = React.useState(false);
  const inFlightRef = React.useRef(false);

  const handleOpenChange = (nextOpen: boolean) => {
    setOpen(nextOpen);
    onOpenChangeSpy?.(nextOpen);
  };

  const handlePrimaryClick = async () => {
    if (inFlightRef.current || pending) {
      return;
    }
    inFlightRef.current = true;
    setPending(true);
    try {
      await onConfirm();
      handleOpenChange(false);
    } finally {
      inFlightRef.current = false;
      setPending(false);
    }
  };

  return (
    <div>
      {showTrigger ? (
        <button type="button" onClick={() => handleOpenChange(true)}>
          Open workspace modal
        </button>
      ) : null}

      <ModalCard
        open={open}
        onOpenChange={handleOpenChange}
        title={title}
        description={description}
        notice={notice}
        footer={
          <>
            <ModalCardPrimaryButton onClick={handlePrimaryClick} disabled={pending}>
              {pending ? 'Submitting...' : 'Confirm upgrade'}
            </ModalCardPrimaryButton>
            <ModalCardSecondaryButton onClick={() => handleOpenChange(false)} disabled={pending}>
              Cancel
            </ModalCardSecondaryButton>
          </>
        }
      >
        <ModalCardFeature
          icon={<Sparkles data-testid="feature-icon-sparkles" />}
          title="Instant synthesis"
        >
          Summarize connected documents into structured briefs.
        </ModalCardFeature>
        <ModalCardFeature
          icon={<ShieldCheck data-testid="feature-icon-shield" />}
          title="Private by default"
        >
          Workspace sources stay isolated with strict access controls.
        </ModalCardFeature>
      </ModalCard>
    </div>
  );
}

describe('ModalCard', () => {
  it('renders nothing when closed', () => {
    render(<ControlledModalFixture />);

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('opens on trigger click with accessible title, description, and visible heading', async () => {
    const user = userEvent.setup();
    render(<ControlledModalFixture />);

    await user.click(screen.getByRole('button', { name: 'Open workspace modal' }));

    const dialog = screen.getByRole('dialog', { name: 'Upgrade your workspace' });
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveAttribute('data-modal-size', 'default');
    expect(dialog).toHaveAttribute('data-modal-compact', 'false');
    expect(dialog).toHaveClass('max-w-[448px]');

    const labelledById = dialog.getAttribute('aria-labelledby');
    expect(labelledById).toBeTruthy();
    expect(document.getElementById(labelledById as string)).toHaveTextContent(
      'Upgrade your workspace',
    );

    const describedById = dialog.getAttribute('aria-describedby');
    expect(describedById).toBeTruthy();
    expect(document.getElementById(describedById as string)).toHaveTextContent(
      'Unlock collaborative knowledge graphs and fast retrieval.',
    );
    expect(dialog).toHaveAccessibleDescription(
      'Unlock collaborative knowledge graphs and fast retrieval.',
    );

    const headings = within(dialog).getAllByRole('heading', {
      level: 2,
      name: 'Upgrade your workspace',
    });
    const visibleHeading = headings.find((heading) => !heading.classList.contains('sr-only'));
    expect(visibleHeading).toBeDefined();
    expect(visibleHeading).toBeVisible();
    expect(within(dialog).getByText('Instant synthesis')).toBeVisible();
    expect(within(dialog).getByText('Private by default')).toBeVisible();
  });

  it('omits aria-describedby when description is not provided', async () => {
    const user = userEvent.setup();
    render(<ControlledModalFixture description={undefined} />);

    await user.click(screen.getByRole('button', { name: 'Open workspace modal' }));

    const dialog = screen.getByRole('dialog', { name: 'Upgrade your workspace' });
    expect(dialog).not.toHaveAttribute('aria-describedby');
  });

  it('marks decorative feature icon containers with aria-hidden="true"', async () => {
    const user = userEvent.setup();
    render(<ControlledModalFixture />);

    await user.click(screen.getByRole('button', { name: 'Open workspace modal' }));

    const sparklesIcon = screen.getByTestId('feature-icon-sparkles');
    const shieldIcon = screen.getByTestId('feature-icon-shield');

    expect(sparklesIcon.closest('[aria-hidden="true"]')).toBeInTheDocument();
    expect(shieldIcon.closest('[aria-hidden="true"]')).toBeInTheDocument();
  });

  it('closes via the accessible close button and notifies onOpenChange(false)', async () => {
    const user = userEvent.setup();
    const onOpenChangeSpy = vi.fn();
    render(<ControlledModalFixture onOpenChangeSpy={onOpenChangeSpy} />);

    await user.click(screen.getByRole('button', { name: 'Open workspace modal' }));

    const closeButton = screen.getByRole('button', { name: 'Close dialog' });
    expect(closeButton).toHaveAttribute('type', 'button');
    expect(closeButton).toHaveAttribute('aria-label', 'Close dialog');

    await user.click(closeButton);

    expect(onOpenChangeSpy).toHaveBeenLastCalledWith(false);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('closes on Escape and restores focus to the trigger button', async () => {
    const user = userEvent.setup();
    render(<ControlledModalFixture />);

    const trigger = screen.getByRole('button', { name: 'Open workspace modal' });
    await user.click(trigger);

    expect(screen.getByRole('dialog')).toBeInTheDocument();

    await user.keyboard('{Escape}');

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
    expect(trigger).toHaveFocus();
  });

  it('dismisses safely when clicking the backdrop overlay', async () => {
    const user = userEvent.setup();
    const onOpenChangeSpy = vi.fn();
    render(<ControlledModalFixture onOpenChangeSpy={onOpenChangeSpy} />);

    await user.click(screen.getByRole('button', { name: 'Open workspace modal' }));
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    const backdrop = document.querySelector('[data-state="open"].wm-backdrop');
    expect(backdrop).not.toBeNull();

    await user.click(backdrop as Element);

    expect(onOpenChangeSpy).toHaveBeenLastCalledWith(false);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('closes without throwing when the trigger unmounts while the dialog is open', async () => {
    const user = userEvent.setup();
    const { rerender } = render(<ControlledModalFixture showTrigger />);

    await user.click(screen.getByRole('button', { name: 'Open workspace modal' }));
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    rerender(<ControlledModalFixture showTrigger={false} />);
    expect(screen.queryByRole('button', { name: 'Open workspace modal' })).not.toBeInTheDocument();

    await user.keyboard('{Escape}');

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('keeps state clean across rapid open, close, and reopen toggling', async () => {
    const user = userEvent.setup();
    render(<ControlledModalFixture />);

    const trigger = screen.getByRole('button', { name: 'Open workspace modal' });

    await user.click(trigger);
    expect(screen.getAllByRole('dialog')).toHaveLength(1);

    await user.click(screen.getByRole('button', { name: 'Close dialog' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    await user.click(trigger);
    expect(screen.getAllByRole('dialog')).toHaveLength(1);

    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    await user.click(trigger);
    expect(screen.getAllByRole('dialog')).toHaveLength(1);
  });

  it('prevents double submission while async action is pending and closes after resolution', async () => {
    const user = userEvent.setup();
    let resolveConfirm!: () => void;
    const onConfirm = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveConfirm = resolve;
        }),
    );

    render(<ControlledModalFixture onConfirm={onConfirm} />);

    await user.click(screen.getByRole('button', { name: 'Open workspace modal' }));

    const primaryButton = screen.getByRole('button', { name: 'Confirm upgrade' });
    await user.click(primaryButton);

    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    const pendingButton = screen.getByRole('button', { name: 'Submitting...' });
    expect(pendingButton).toBeDisabled();

    await user.click(pendingButton);
    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    await act(async () => {
      resolveConfirm();
    });

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
  });

  it('renders long title, copy, notice, and footer controls inside a scrollable viewport-bounded container', async () => {
    const user = userEvent.setup();
    const longTitle =
      'Extremely Long Workspace Migration And Knowledge Graph Synchronization Confirmation Title';
    const longDescription =
      'This extended description explains every step of the workspace upgrade pipeline, including vector index migration, access policy verification, and zero-downtime replication across all active knowledge bases.';
    const longNotice =
      'By continuing, you acknowledge that archival snapshots and audit logs will remain accessible according to your organization retention policy for up to 365 days.';

    render(
      <ControlledModalFixture
        title={longTitle}
        description={longDescription}
        notice={longNotice}
      />,
    );

    await user.click(screen.getByRole('button', { name: 'Open workspace modal' }));

    const dialog = screen.getByRole('dialog', { name: longTitle });
    expect(dialog).toHaveClass('max-h-[calc(100dvh-2rem)]', 'overflow-y-auto');
    const headings = within(dialog).getAllByRole('heading', { level: 2, name: longTitle });
    const visibleHeading = headings.find((heading) => !heading.classList.contains('sr-only'));
    expect(visibleHeading).toBeDefined();
    expect(visibleHeading).toBeInTheDocument();
    expect(within(dialog).getByText(longDescription)).toBeInTheDocument();
    expect(within(dialog).getByText(longNotice)).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Confirm upgrade' })).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
  });
});
