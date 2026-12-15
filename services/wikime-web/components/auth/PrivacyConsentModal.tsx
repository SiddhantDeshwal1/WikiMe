'use client';

import * as React from 'react';
import { FlaskConical, ShieldCheck } from 'lucide-react';
import {
  ModalCard,
  ModalCardFeature,
  ModalCardPrimaryButton,
  ModalCardSecondaryButton,
} from '@/components/ui/modal-card';
import { updateUserPreferences } from '@/lib/apiClient';
import { useAuthStore } from '@/stores/authStore';

export interface PrivacyConsentModalProps {
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}

/** Post-signup onboarding modal presenting workspace privacy guarantees and optional testing telemetry opt-in. */
export function PrivacyConsentModal({ open, onOpenChange }: PrivacyConsentModalProps) {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const privacyNoticeAcknowledged = useAuthStore((s) => s.privacyNoticeAcknowledged);

  const isControlled = open !== undefined;
  const resolvedOpen = isControlled ? open : isAuthenticated && !privacyNoticeAcknowledged;

  const [shareTestingData, setShareTestingData] = React.useState(false);
  const [pending, setPending] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const inFlightRef = React.useRef(false);

  React.useEffect(() => {
    if (!resolvedOpen) {
      setShareTestingData(false);
      setError(null);
    }
  }, [resolvedOpen]);

  const savePreferences = React.useCallback(
    async (nextShareTestingData: boolean) => {
      if (inFlightRef.current || pending) {
        return;
      }

      inFlightRef.current = true;
      setPending(true);
      setError(null);

      try {
        await updateUserPreferences({
          share_testing_data: nextShareTestingData,
          acknowledge_privacy_notice: true,
        });
        onOpenChange?.(false);
      } catch (err) {
        const message =
          err instanceof Error && err.message
            ? err.message
            : 'Unable to save privacy preferences. Please try again.';
        setError(message);
      } finally {
        inFlightRef.current = false;
        setPending(false);
      }
    },
    [onOpenChange, pending],
  );

  const handleOpenChange = React.useCallback(
    (nextOpen: boolean) => {
      if (nextOpen) {
        onOpenChange?.(true);
        return;
      }

      if (pending || inFlightRef.current) {
        return;
      }

      if (isControlled && onOpenChange) {
        onOpenChange(false);
        return;
      }

      void savePreferences(false);
    },
    [isControlled, onOpenChange, pending, savePreferences],
  );

  return (
    <ModalCard
      open={resolvedOpen}
      onOpenChange={handleOpenChange}
      size="wide"
      compact
      title="We value your privacy"
      description="Your personal knowledge stays private to your workspace. Choose whether you would also like to share anonymized data to help us test improvements."
      notice={
        error ? (
          <span role="alert" className="text-red-400">
            {error}
          </span>
        ) : (
          'You can review or update your privacy preferences anytime in Settings.'
        )
      }
      footer={
        <>
          <ModalCardPrimaryButton
            onClick={() => void savePreferences(shareTestingData)}
            disabled={pending}
          >
            {pending ? 'Saving preferences...' : 'Continue'}
          </ModalCardPrimaryButton>
          <ModalCardSecondaryButton onClick={() => void savePreferences(false)} disabled={pending}>
            Decide later in Settings
          </ModalCardSecondaryButton>
        </>
      }
    >
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <ModalCardFeature icon={<ShieldCheck />} title="Workspace isolation">
          Your uploaded documents, notes, and chat history stay scoped privately to your account and
          workspace.
        </ModalCardFeature>

        <ModalCardFeature icon={<FlaskConical />} title="Testing & quality evaluation">
          Enabling optional sharing lets our engineering team diagnose edge cases and test new
          recall quality improvements.
        </ModalCardFeature>
      </div>

      <label
        htmlFor="privacy-share-testing-data"
        className="flex min-h-[44px] items-start gap-3 rounded-2xl border border-neutral-800 bg-neutral-950/70 p-3.5 cursor-pointer select-none transition-colors motion-reduce:transition-none hover:border-neutral-700 focus-within:ring-2 focus-within:ring-blue-400 focus-within:ring-offset-2 focus-within:ring-offset-neutral-900"
      >
        <input
          id="privacy-share-testing-data"
          type="checkbox"
          checked={shareTestingData}
          disabled={pending}
          onChange={(event) => setShareTestingData(event.target.checked)}
          className="mt-0.5 h-4 w-4 shrink-0 rounded border-neutral-700 bg-neutral-900 text-blue-600 accent-blue-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 focus-visible:ring-offset-2 focus-visible:ring-offset-neutral-900 cursor-pointer"
        />
        <span className="flex flex-col gap-1">
          <span className="text-sm font-medium text-white">Share data for testing purposes</span>
          <span className="text-xs leading-relaxed text-neutral-400">
            Help improve WikiMe retrieval and AI chat quality. Optional — you can change this
            anytime in Settings.
          </span>
        </span>
      </label>
    </ModalCard>
  );
}
