'use client';

import React from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import 'katex/dist/katex.min.css';
import { CodeBlock } from './CodeBlock';

export interface RichContentProps {
  content: string;
  className?: string;
}

export function RichContent({ content, className = '' }: RichContentProps) {
  return (
    <div
      className={`max-w-none text-[var(--text-primary)] text-[15px] leading-relaxed ${className}`}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={{
          pre({ children }) {
            if (
              React.isValidElement<{ className?: string; children?: React.ReactNode }>(children)
            ) {
              const match = /language-([\w-]+)/.exec(children.props.className || '');
              const codeString = String(children.props.children ?? '').replace(/\n$/, '');
              return <CodeBlock language={match ? match[1] : 'text'} code={codeString} />;
            }

            return (
              <pre className="my-4 overflow-x-auto rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-rail)] p-4 font-mono text-sm text-[var(--text-primary)]">
                {children}
              </pre>
            );
          },
          code({ className: codeClassName, children, ...props }) {
            const match = /language-([\w-]+)/.exec(codeClassName || '');
            const codeString = String(children ?? '').replace(/\n$/, '');
            const isInline = !match && !codeString.includes('\n');

            if (isInline) {
              return (
                <code
                  className="rounded-md bg-[var(--bg-raised)] px-1.5 py-0.5 font-mono text-[13px] text-[var(--text-primary)] border border-[var(--border-hairline)]"
                  {...props}
                >
                  {children}
                </code>
              );
            }

            return <CodeBlock language={match ? match[1] : 'text'} code={codeString} />;
          },
          h1({ children }) {
            return (
              <h1 className="text-2xl font-medium tracking-tight text-[var(--text-primary)] mt-6 mb-3 first:mt-0">
                {children}
              </h1>
            );
          },
          h2({ children }) {
            return (
              <h2 className="text-xl font-medium tracking-tight text-[var(--text-primary)] mt-5 mb-2 first:mt-0">
                {children}
              </h2>
            );
          },
          h3({ children }) {
            return (
              <h3 className="text-lg font-medium text-[var(--text-primary)] mt-4 mb-2 first:mt-0">
                {children}
              </h3>
            );
          },
          h4({ children }) {
            return (
              <h4 className="text-base font-medium text-[var(--text-primary)] mt-3 mb-1 first:mt-0">
                {children}
              </h4>
            );
          },
          p({ children }) {
            return <p className="text-[15px] leading-7 mb-3 last:mb-0">{children}</p>;
          },
          strong({ children }) {
            return <strong className="font-medium">{children}</strong>;
          },
          ul({ children }) {
            return (
              <ul className="list-disc pl-5 mb-3 last:mb-0 space-y-1 text-[15px]">{children}</ul>
            );
          },
          ol({ children }) {
            return (
              <ol className="list-decimal pl-5 mb-3 last:mb-0 space-y-1 text-[15px]">{children}</ol>
            );
          },
          li({ children }) {
            return <li className="leading-relaxed">{children}</li>;
          },
          blockquote({ children }) {
            return (
              <blockquote className="border-l-2 border-[var(--accent)] pl-4 py-1 my-3 text-[var(--text-secondary)] bg-[var(--bg-card)] rounded-r-lg">
                {children}
              </blockquote>
            );
          },
          table({ children }) {
            return (
              <div className="my-4 overflow-x-auto rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)]">
                <table className="w-full text-left text-sm border-collapse tabular-nums [&_tbody_tr:last-child_td]:border-b-0">
                  {children}
                </table>
              </div>
            );
          },
          thead({ children }) {
            return (
              <thead className="bg-[var(--bg-rail)] text-[var(--text-primary)]">{children}</thead>
            );
          },
          th({ children }) {
            return (
              <th className="border-b border-[var(--border-hairline)] px-4 py-2 font-medium text-xs text-[var(--text-secondary)]">
                {children}
              </th>
            );
          },
          td({ children }) {
            return (
              <td className="border-b border-[var(--border-hairline)] px-4 py-2 text-[var(--text-primary)]">
                {children}
              </td>
            );
          },
          a({ href, children }) {
            return (
              <a
                href={href}
                target="_blank"
                rel="noopener noreferrer"
                className="text-[var(--accent-ring)] hover:underline underline-offset-4 transition-[color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none font-medium rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
              >
                {children}
              </a>
            );
          },
          hr() {
            return <hr className="border-0 border-t border-[var(--border-hairline)] my-6" />;
          },
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}

export default RichContent;
