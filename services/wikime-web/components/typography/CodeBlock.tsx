'use client';

import React, { useState } from 'react';
import { Copy, Check } from 'lucide-react';
import { toast } from 'sonner';

export interface CodeBlockProps {
  language?: string;
  code?: string;
  children?: React.ReactNode;
  className?: string;
}

/**
 * Lightweight syntax colorizer for common languages
 * Produces clean styled tokens without heavy WASM or async hydration delays.
 */
function highlightCode(code: string, language: string): React.ReactNode {
  const lang = (language || '').toLowerCase();
  const lines = code.split('\n');

  return lines.map((line, lineIndex) => {
    // Basic syntax highlighting for keywords, comments, strings
    const isPython = lang === 'python' || lang === 'py';
    const isJsTs = ['javascript', 'typescript', 'js', 'ts', 'jsx', 'tsx'].includes(lang);

    // Comment detection
    if ((isPython && line.trim().startsWith('#')) || (isJsTs && line.trim().startsWith('//'))) {
      return (
        <div key={lineIndex} className="table-row">
          <span className="table-cell select-none pr-4 text-right text-xs text-[#525252] w-8">
            {lineIndex + 1}
          </span>
          <span className="table-cell text-[#7F8C8D] italic">{line}</span>
        </div>
      );
    }

    return (
      <div key={lineIndex} className="table-row">
        <span className="table-cell select-none pr-4 text-right text-xs text-[#525252] w-8">
          {lineIndex + 1}
        </span>
        <span className="table-cell whitespace-pre text-[#EDEDED]">{line}</span>
      </div>
    );
  });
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
    <div className={`my-4 overflow-hidden rounded-lg border border-[#262626] ${className ?? ''}`}>
      {/* Header bar */}
      <div className="flex h-9 items-center justify-between bg-[#161616] px-4 border-b border-[#262626]">
        <span className="font-mono text-[13px] text-[#A6A6A6] lowercase select-none">
          {normalizedLanguage}
        </span>

        <button
          type="button"
          onClick={handleCopy}
          aria-label={copied ? 'Copied' : 'Copy code to clipboard'}
          className="flex items-center gap-1.5 text-xs text-[#A6A6A6] hover:text-[#EDEDED] transition-colors focus:outline-none"
        >
          {copied ? (
            <>
              <Check className="h-4 w-4 text-[#48A04C]" />
              <span className="text-[#48A04C] font-mono text-xs">Copied</span>
            </>
          ) : (
            <>
              <Copy className="h-4 w-4" />
              <span className="font-mono text-xs">Copy</span>
            </>
          )}
        </button>
      </div>

      {/* Code container */}
      <div className="bg-[#0D0D0D] p-4 overflow-x-auto font-mono text-[14px] leading-relaxed text-[#EDEDED]">
        <pre className="m-0 p-0 font-mono text-[14px]">
          <code className="font-mono text-[14px]">{codeContent}</code>
        </pre>
      </div>
    </div>
  );
}

export default CodeBlock;
