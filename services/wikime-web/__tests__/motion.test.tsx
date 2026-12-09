import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Collapse } from '@/components/motion/Collapse';
import { MotionDialog } from '@/components/motion/MotionDialog';

describe('motion accessibility', () => {
  it('makes collapsed content inert and restores it on expansion', () => {
    const { rerender } = render(
      <Collapse open={false}>
        <button>Source link</button>
      </Collapse>,
    );
    const region = screen.getByText('Source link').closest('[data-open]');
    expect(region).toHaveAttribute('inert');
    expect(region).toHaveAttribute('aria-hidden', 'true');
    rerender(
      <Collapse open>
        <button>Source link</button>
      </Collapse>,
    );
    expect(region).not.toHaveAttribute('inert');
    expect(screen.getByRole('button', { name: 'Source link' })).toBeVisible();
  });
  it('unmounts closed overlay controls instead of leaving focusable content offscreen', () => {
    render(
      <MotionDialog open={false} onOpenChange={() => {}} title="History" side>
        <aside>
          <button>Hidden action</button>
        </aside>
      </MotionDialog>,
    );
    expect(screen.queryByText('Hidden action')).not.toBeInTheDocument();
  });
});
