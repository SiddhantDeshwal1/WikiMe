'use client';

import React, { useState } from 'react';
import { Copy, Check } from 'lucide-react';
import { toast } from 'sonner';
import { CompletionBurst } from '@/components/motion/CompletionBurst';

export interface CodeBlockProps {
  language?: string;
  code?: string;
  children?: React.ReactNode;
  className?: string;
}

export function CodeBlock({ language = 'text', code, children, className }: CodeBlockProps) {
  const [copied, setCopied] = useState(false);

  // Extract raw string content
  const codeContent =
    code ?? (typeof children === 'string' ? children : String(children ?? '')).replace(/\n$/, '');

  const normalizedLanguage = language.replace(/^language-/, '').trim() || 'text';

  const handleCopy = async () => {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(codeContent);
      } else {
        // Fallback for environments where clipboard API is restricted
        const textArea = document.createElement('textarea');
        textArea.value = codeContent;
        document.body.appendChild(textArea);
        textArea.select();
        document.execCommand('copy');
        document.body.removeChild(textArea);
      }

      setCopied(true);
      toast.success('Copied to clipboard');

      setTimeout(() => {
        setCopied(false);
      }, 2000);
    } catch {
      toast.error('Failed to copy to clipboard');
    }
  };

  return (
    <div
      className={`my-4 overflow-hidden rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-rail)] ${className ?? ''}`}
    >
      {/* Header bar */}
      <div className="flex h-9 items-center justify-between bg-[var(--bg-card)] px-4 border-b border-[var(--border-hairline)]">
        <span className="font-mono text-xs text-[var(--text-muted)] lowercase select-none">
          {normalizedLanguage}
        </span>

        <button
          type="button"
          onClick={handleCopy}
          aria-label={copied ? 'Copied' : 'Copy code to clipboard'}
          className="relative flex items-center gap-2 text-xs text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none rounded-md px-2 py-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] cursor-pointer"
        >
          <CompletionBurst active={copied} />
          {copied ? (
            <>
              <Check
                className="w-4 h-4 text-[var(--semantic-positive)]"
                strokeWidth={1.5}
                aria-hidden="true"
              />
              <span className="text-[var(--semantic-positive)] font-mono text-xs">Copied</span>
            </>
          ) : (
            <>
              <Copy className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              <span className="font-mono text-xs">Copy</span>
            </>
          )}
        </button>
      </div>

      {/* Code container */}
      <div className="bg-[var(--bg-rail)] p-4 overflow-x-auto font-mono text-sm leading-relaxed text-[var(--text-primary)]">
        <pre className="m-0 p-0 font-mono text-sm">
          <code className="font-mono text-sm">{codeContent}</code>
        </pre>
      </div>
    </div>
  );
}

export default CodeBlock;
