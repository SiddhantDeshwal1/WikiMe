'use client';

import React from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import 'katex/dist/katex.min.css';

const REMARK_MATH_PLUGINS = [remarkGfm, remarkMath];
const REHYPE_KATEX_PLUGINS = [rehypeKatex];

export interface RichContentMathProps {
  content: string;
  components: Components;
}

export function RichContentMath({ content, components }: RichContentMathProps) {
  return (
    <ReactMarkdown
      remarkPlugins={REMARK_MATH_PLUGINS}
      rehypePlugins={REHYPE_KATEX_PLUGINS}
      components={components}
    >
      {content}
    </ReactMarkdown>
  );
}

export default RichContentMath;
