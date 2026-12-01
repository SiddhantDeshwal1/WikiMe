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
    <div className={`prose prose-invert max-w-none text-[#EDEDED] text-[15px] leading-relaxed ${className}`}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={{
          code({ className, children, ...props }) {
            const match = /language-(\w+)/.exec(className || '');
            const codeString = String(children ?? '').replace(/\n$/, '');
            const isInline = !match && !codeString.includes('\n');

            if (isInline) {
              return (
                <code
                  className="rounded bg-[#1B1B1B] px-1.5 py-0.5 font-mono text-[13px] text-[#EDEDED] border border-[#292929]"
                  {...props}
                >
                  {children}
                </code>
              );
            }

            return (
              <CodeBlock
                language={match ? match[1] : 'text'}
                code={codeString}
              />
            );
          },
          h1({ children }) {
            return (
              <h1 className="text-2xl font-bold tracking-tight text-[#EDEDED] mt-6 mb-3 first:mt-0">
                {children}
              </h1>
            );
          },
          h2({ children }) {
            return (
              <h2 className="text-xl font-semibold tracking-tight text-[#EDEDED] mt-5 mb-2.5 first:mt-0">
                {children}
              </h2>
            );
          },
          h3({ children }) {
            return (
              <h3 className="text-lg font-medium text-[#EDEDED] mt-4 mb-2 first:mt-0">
                {children}
              </h3>
            );
          },
          h4({ children }) {
            return (
              <h4 className="text-base font-medium text-[#EDEDED] mt-3 mb-1.5 first:mt-0">
                {children}
              </h4>
            );
          },
          p({ children }) {
            return (
              <p className="text-[15px] leading-7 text-[#EDEDED]/90 mb-3.5 last:mb-0">
                {children}
              </p>
            );
          },
          ul({ children }) {
            return (
              <ul className="list-disc pl-5 mb-3.5 space-y-1.5 text-[15px] text-[#EDEDED]/90">
                {children}
              </ul>
            );
          },
          ol({ children }) {
            return (
              <ol className="list-decimal pl-5 mb-3.5 space-y-1.5 text-[15px] text-[#EDEDED]/90">
                {children}
              </ol>
            );
          },
          li({ children }) {
            return <li className="leading-relaxed">{children}</li>;
          },
          blockquote({ children }) {
            return (
              <blockquote className="border-l-2 border-[#63A8F8] pl-4 py-1 my-3 text-[#B4B4B4] italic bg-[#161616]/40 rounded-r">
                {children}
              </blockquote>
            );
          },
          table({ children }) {
            return (
              <div className="my-4 overflow-x-auto rounded-lg border border-[#292929]">
                <table className="w-full text-left text-sm border-collapse">
                  {children}
                </table>
              </div>
            );
          },
          thead({ children }) {
            return <thead className="bg-[#161616] text-[#EDEDED]">{children}</thead>;
          },
          th({ children }) {
            return (
              <th className="border-b border-[#292929] px-4 py-2 font-medium text-xs uppercase tracking-wider text-[#A6A6A6]">
                {children}
              </th>
            );
          },
          td({ children }) {
            return (
              <td className="border-b border-[#202020] px-4 py-2 text-[#EDEDED]/85">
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
                className="text-[#63A8F8] hover:underline underline-offset-4 transition-colors font-medium"
              >
                {children}
              </a>
            );
          },
          hr() {
            return <hr className="border-[#262626] my-6" />;
          },
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}

export default RichContent;
