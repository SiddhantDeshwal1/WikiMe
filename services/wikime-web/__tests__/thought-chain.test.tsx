import React, { useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { Badge } from '@/components/ui/badge';
import { ShimmerText } from '@/components/ui/text-shimmer';
import {
  ThoughtChain,
  ThoughtChainContent,
  ThoughtChainItem,
  ThoughtChainStep,
  ThoughtChainTrigger,
  type ThoughtStepStatus,
} from '@/components/ui/thought-chain';

describe('ThoughtChain primitives', () => {
  it('renders pending, active, and done step states cleanly', () => {
    render(
      <ThoughtChain aria-label="Thinking steps">
        <ThoughtChainStep status="done">
          <ThoughtChainTrigger>Prepared query</ThoughtChainTrigger>
          <ThoughtChainContent>
            <ThoughtChainItem>Normalized query context.</ThoughtChainItem>
          </ThoughtChainContent>
        </ThoughtChainStep>

        <ThoughtChainStep status="active">
          <ThoughtChainTrigger>Retrieving saved knowledge</ThoughtChainTrigger>
          <ThoughtChainContent>
            <ThoughtChainItem>Searching hybrid vector and full-text index.</ThoughtChainItem>
          </ThoughtChainContent>
        </ThoughtChainStep>

        <ThoughtChainStep status="pending" isLast>
          <ThoughtChainTrigger>Generating grounded answer</ThoughtChainTrigger>
          <ThoughtChainContent>
            <ThoughtChainItem>Synthesizing answer with citations.</ThoughtChainItem>
          </ThoughtChainContent>
        </ThoughtChainStep>
      </ThoughtChain>,
    );

    const steps = document.querySelectorAll('[data-slot="thought-chain-step"]');
    expect(steps).toHaveLength(3);

    // Done step: check icon SVG, no "In progress" badge, no shimmer text
    const doneStep = steps[0];
    expect(doneStep).toHaveAttribute('data-status', 'done');
    const doneTrigger = doneStep.querySelector('[data-slot="thought-chain-trigger"]');
    expect(doneTrigger).toHaveAttribute('data-status', 'done');
    expect(doneTrigger?.querySelector('svg.lucide-check')).toBeInTheDocument();
    expect(doneStep.querySelector('[data-slot="shimmer-text"]')).not.toBeInTheDocument();
    expect(doneStep.querySelector('[data-slot="badge"]')).not.toBeInTheDocument();

    // Active step: spinner SVG (.wm-spin-750), ShimmerText, and "In progress" badge
    const activeStep = steps[1];
    expect(activeStep).toHaveAttribute('data-status', 'active');
    const activeTrigger = activeStep.querySelector('[data-slot="thought-chain-trigger"]');
    expect(activeTrigger).toHaveAttribute('data-status', 'active');
    expect(activeTrigger?.querySelector('svg.wm-spin-750')).toBeInTheDocument();

    const shimmer = activeStep.querySelector('[data-slot="shimmer-text"]');
    expect(shimmer).toBeInTheDocument();
    expect(shimmer).toHaveTextContent('Retrieving saved knowledge');
    expect(shimmer).toHaveClass('wm-text-shimmer');

    const badge = activeStep.querySelector('[data-slot="badge"]');
    expect(badge).toBeInTheDocument();
    expect(badge).toHaveTextContent('In progress');

    // Pending step: hollow status dot (no spinner/check icon), no badge, no shimmer
    const pendingStep = steps[2];
    expect(pendingStep).toHaveAttribute('data-status', 'pending');
    const pendingTrigger = pendingStep.querySelector('[data-slot="thought-chain-trigger"]');
    expect(pendingTrigger).toHaveAttribute('data-status', 'pending');
    expect(pendingTrigger?.querySelector('svg.wm-spin-750')).not.toBeInTheDocument();
    expect(pendingTrigger?.querySelector('svg.lucide-check')).not.toBeInTheDocument();
    expect(pendingStep.querySelector('[data-slot="shimmer-text"]')).not.toBeInTheDocument();
    expect(pendingStep.querySelector('[data-slot="badge"]')).not.toBeInTheDocument();
  });

  it('supports standalone Badge and ShimmerText primitives with reduced-motion classes', () => {
    render(
      <div>
        <Badge variant="outline">In progress</Badge>
        <ShimmerText className="text-sm">Synthesizing citations</ShimmerText>
      </div>,
    );

    const badge = screen.getByText('In progress');
    expect(badge).toHaveAttribute('data-slot', 'badge');

    const shimmer = screen.getByText('Synthesizing citations');
    expect(shimmer).toHaveAttribute('data-slot', 'shimmer-text');
    expect(shimmer).toHaveClass('wm-text-shimmer', 'motion-reduce:animate-none');
  });

  it('omits vertical connector line on the final step while connecting preceding steps', () => {
    const { rerender } = render(
      <ThoughtChain>
        <ThoughtChainStep status="done">
          <ThoughtChainTrigger>Step 1</ThoughtChainTrigger>
          <ThoughtChainContent>
            <ThoughtChainItem>Item 1</ThoughtChainItem>
          </ThoughtChainContent>
        </ThoughtChainStep>
        <ThoughtChainStep status="active">
          <ThoughtChainTrigger>Step 2</ThoughtChainTrigger>
          <ThoughtChainContent>
            <ThoughtChainItem>Item 2</ThoughtChainItem>
          </ThoughtChainContent>
        </ThoughtChainStep>
        <ThoughtChainStep status="pending" isLast>
          <ThoughtChainTrigger>Step 3</ThoughtChainTrigger>
          <ThoughtChainContent>
            <ThoughtChainItem>Item 3</ThoughtChainItem>
          </ThoughtChainContent>
        </ThoughtChainStep>
      </ThoughtChain>,
    );

    const steps = document.querySelectorAll('[data-slot="thought-chain-step"]');
    expect(steps[0].querySelector('span[aria-hidden="true"].w-px')).toBeInTheDocument();
    expect(steps[1].querySelector('span[aria-hidden="true"].w-px')).toBeInTheDocument();
    expect(steps[2].querySelector('span[aria-hidden="true"].w-px')).not.toBeInTheDocument();

    // Also verify CSS last-step safeguard when isLast is omitted on the final child
    rerender(
      <ThoughtChain>
        <ThoughtChainStep status="done">
          <ThoughtChainTrigger>Step 1</ThoughtChainTrigger>
        </ThoughtChainStep>
        <ThoughtChainStep status="active">
          <ThoughtChainTrigger>Step 2</ThoughtChainTrigger>
        </ThoughtChainStep>
      </ThoughtChain>,
    );

    const autoSteps = document.querySelectorAll('[data-slot="thought-chain-step"]');
    const lastConnector = autoSteps[1].querySelector('span[aria-hidden="true"].w-px');
    expect(lastConnector).toHaveClass('group-last/step:hidden');
  });

  it('toggles disclosure via click, Enter, and Space in uncontrolled mode', async () => {
    const user = userEvent.setup();

    render(
      <ThoughtChain>
        <ThoughtChainStep status="active">
          <ThoughtChainTrigger>Uncontrolled step</ThoughtChainTrigger>
          <ThoughtChainContent>
            <ThoughtChainItem>Uncontrolled detail</ThoughtChainItem>
          </ThoughtChainContent>
        </ThoughtChainStep>
      </ThoughtChain>,
    );

    const trigger = screen.getByRole('button', { name: /Uncontrolled step/i });
    const content = document.querySelector('[data-slot="collapsible-content"]');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(content).toHaveAttribute('data-state', 'closed');

    // Click to open
    await user.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(content).toHaveAttribute('data-state', 'open');

    // Enter to close
    trigger.focus();
    await user.keyboard('{Enter}');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(content).toHaveAttribute('data-state', 'closed');

    // Space to open
    await user.keyboard(' ');
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(content).toHaveAttribute('data-state', 'open');
  });

  it('toggles disclosure via click, Enter, and Space in controlled mode', async () => {
    const user = userEvent.setup();
    const onOpenChangeSpy = vi.fn();

    function ControlledExample() {
      const [open, setOpen] = useState(false);
      return (
        <ThoughtChain>
          <ThoughtChainStep
            status="done"
            open={open}
            onOpenChange={(next) => {
              onOpenChangeSpy(next);
              setOpen(next);
            }}
          >
            <ThoughtChainTrigger>Controlled step</ThoughtChainTrigger>
            <ThoughtChainContent>
              <ThoughtChainItem>Controlled detail</ThoughtChainItem>
            </ThoughtChainContent>
          </ThoughtChainStep>
        </ThoughtChain>
      );
    }

    render(<ControlledExample />);
    const controlledTrigger = screen.getByRole('button', { name: /^Controlled step$/i });
    expect(controlledTrigger).toHaveAttribute('aria-expanded', 'false');

    await user.click(controlledTrigger);
    expect(onOpenChangeSpy).toHaveBeenNthCalledWith(1, true);
    expect(controlledTrigger).toHaveAttribute('aria-expanded', 'true');

    controlledTrigger.focus();
    await user.keyboard('{Enter}');
    expect(onOpenChangeSpy).toHaveBeenNthCalledWith(2, false);
    expect(controlledTrigger).toHaveAttribute('aria-expanded', 'false');

    await user.keyboard(' ');
    expect(onOpenChangeSpy).toHaveBeenNthCalledWith(3, true);
    expect(controlledTrigger).toHaveAttribute('aria-expanded', 'true');
  });

  it('honors user disclosure toggle overrides across status updates and sets .wm-collapse inert/aria-hidden when collapsed', async () => {
    const user = userEvent.setup();

    function ProgressiveChain({
      status,
      initialOpen = true,
    }: {
      status: ThoughtStepStatus;
      initialOpen?: boolean;
    }) {
      const [userOpenOverride, setUserOpenOverride] = useState<boolean | null>(null);
      const isOpen = userOpenOverride ?? initialOpen;

      return (
        <ThoughtChain>
          <ThoughtChainStep
            status={status}
            isLast
            open={isOpen}
            onOpenChange={(next) => setUserOpenOverride(next)}
          >
            <ThoughtChainTrigger showStatusBadge={false}>Thinking</ThoughtChainTrigger>
            <ThoughtChainContent>
              <ThoughtChainItem>
                <a href="#source-1">Inspected saved note</a>
              </ThoughtChainItem>
            </ThoughtChainContent>
          </ThoughtChainStep>
        </ThoughtChain>
      );
    }

    const { rerender } = render(<ProgressiveChain status="active" initialOpen={true} />);

    const trigger = screen.getByRole('button', { name: /Thinking/i });
    const collapseRegion = document.querySelector('[data-slot="collapsible-content"]');

    expect(collapseRegion).toHaveClass('wm-collapse');
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(collapseRegion).toHaveAttribute('data-open', 'true');
    expect(collapseRegion).not.toHaveAttribute('inert');
    expect(collapseRegion).toHaveAttribute('aria-hidden', 'false');

    // User manually collapses while stream is active
    await user.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(collapseRegion).toHaveAttribute('data-open', 'false');
    expect(collapseRegion).toHaveAttribute('inert');
    expect(collapseRegion).toHaveAttribute('aria-hidden', 'true');

    // Stage advances to done; user override stays respected without crashing
    rerender(<ProgressiveChain status="done" initialOpen={true} />);
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(collapseRegion).toHaveAttribute('data-open', 'false');
    expect(collapseRegion).toHaveAttribute('inert');
    expect(collapseRegion).toHaveAttribute('aria-hidden', 'true');

    // User re-opens after completion
    await user.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(collapseRegion).toHaveAttribute('data-open', 'true');
    expect(collapseRegion).not.toHaveAttribute('inert');
    expect(collapseRegion).toHaveAttribute('aria-hidden', 'false');
  });
});
