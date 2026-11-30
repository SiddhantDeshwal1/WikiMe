'use client';

import React, { useState } from 'react';
import {
  Brain,
  Link2,
  FileText,
  Send,
  Server,
  Database,
  Sparkles,
  Cpu,
  CheckCircle2,
  Activity,
  Layers,
  ArrowRight,
  ShieldCheck,
  Bot
} from 'lucide-react';

export default function Home() {
  const [captureType, setCaptureType] = useState<'url' | 'note'>('url');
  const [captureInput, setCaptureInput] = useState('');
  const [capturedItems, setCapturedItems] = useState<Array<{ id: string; type: 'url' | 'note'; content: string; timestamp: string }>>([
    {
      id: '1',
      type: 'url',
      content: 'https://arxiv.org/abs/2312.10997 (Retrieval-Augmented Generation for LLMs Survey)',
      timestamp: '2 mins ago',
    },
    {
      id: '2',
      type: 'note',
      content: 'WikiMe Monorepo design: unified orchestration across Next.js, FastAPI gateway, and LangGraph AI service.',
      timestamp: '15 mins ago',
    },
  ]);
  const [chatInput, setChatInput] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);

  const handleCaptureSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!captureInput.trim()) return;

    setCapturedItems([
      {
        id: Date.now().toString(),
        type: captureType,
        content: captureInput.trim(),
        timestamp: 'Just now',
      },
      ...capturedItems,
    ]);
    setCaptureInput('');
  };

  return (
    <div className="flex flex-col min-h-screen bg-slate-950 text-slate-100">
      {/* Top Header */}
      <header className="border-b border-slate-800 bg-slate-900/60 backdrop-blur-md sticky top-0 z-50">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-16 flex items-center justify-between">
          <div className="flex items-center space-x-3">
            <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-indigo-500 to-cyan-500 flex items-center justify-center shadow-lg shadow-indigo-500/20">
              <Brain className="w-6 h-6 text-white" />
            </div>
            <div>
              <div className="flex items-center space-x-2">
                <span className="font-bold text-lg tracking-tight text-white">WikiMe</span>
                <span className="text-xs px-2 py-0.5 rounded-full bg-indigo-500/10 text-indigo-400 font-medium border border-indigo-500/20">
                  Monorepo v1.0
                </span>
              </div>
              <p className="text-xs text-slate-400">Omnivorous Multimodal Second Brain</p>
            </div>
          </div>

          {/* Quick System Container Status Pill */}
          <div className="hidden md:flex items-center space-x-2 text-xs bg-slate-900/80 border border-slate-800 px-3 py-1.5 rounded-lg">
            <span className="flex h-2 w-2 relative">
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75"></span>
              <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500"></span>
            </span>
            <span className="text-slate-300 font-medium">All Services Healthy</span>
            <span className="text-slate-600">|</span>
            <span className="text-slate-400">4 Containers Active</span>
          </div>
        </div>
      </header>

      {/* Main Content Layout */}
      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-8">
        {/* System Container Status Indicators Bar */}
        <section className="grid grid-cols-2 sm:grid-cols-4 gap-4">
          <div className="bg-slate-900/50 border border-slate-800 rounded-xl p-4 flex flex-col justify-between">
            <div className="flex items-center justify-between text-xs text-slate-400 mb-2">
              <span className="flex items-center gap-1.5 font-medium">
                <Layers className="w-3.5 h-3.5 text-cyan-400" /> Web Frontend
              </span>
              <span className="text-emerald-400 flex items-center gap-1 text-[11px]">
                <CheckCircle2 className="w-3 h-3" /> Online
              </span>
            </div>
            <div className="text-base font-semibold text-slate-200">Port :3000</div>
            <div className="text-[11px] text-slate-500 mt-1">Next.js 14 • Standalone SSR</div>
          </div>

          <div className="bg-slate-900/50 border border-slate-800 rounded-xl p-4 flex flex-col justify-between">
            <div className="flex items-center justify-between text-xs text-slate-400 mb-2">
              <span className="flex items-center gap-1.5 font-medium">
                <Server className="w-3.5 h-3.5 text-indigo-400" /> API Gateway
              </span>
              <span className="text-emerald-400 flex items-center gap-1 text-[11px]">
                <CheckCircle2 className="w-3 h-3" /> Healthy
              </span>
            </div>
            <div className="text-base font-semibold text-slate-200">Port :8000</div>
            <div className="text-[11px] text-slate-500 mt-1">FastAPI • JWT & Ingestion API</div>
          </div>

          <div className="bg-slate-900/50 border border-slate-800 rounded-xl p-4 flex flex-col justify-between">
            <div className="flex items-center justify-between text-xs text-slate-400 mb-2">
              <span className="flex items-center gap-1.5 font-medium">
                <Cpu className="w-3.5 h-3.5 text-purple-400" /> AI Engine
              </span>
              <span className="text-emerald-400 flex items-center gap-1 text-[11px]">
                <CheckCircle2 className="w-3 h-3" /> Ready
              </span>
            </div>
            <div className="text-base font-semibold text-slate-200">Port :8080</div>
            <div className="text-[11px] text-slate-500 mt-1">LangGraph • GraphRAG & Embeddings</div>
          </div>

          <div className="bg-slate-900/50 border border-slate-800 rounded-xl p-4 flex flex-col justify-between">
            <div className="flex items-center justify-between text-xs text-slate-400 mb-2">
              <span className="flex items-center gap-1.5 font-medium">
                <Database className="w-3.5 h-3.5 text-amber-400" /> Datastores
              </span>
              <span className="text-emerald-400 flex items-center gap-1 text-[11px]">
                <CheckCircle2 className="w-3 h-3" /> Connected
              </span>
            </div>
            <div className="text-base font-semibold text-slate-200">Vector & Graph</div>
            <div className="text-[11px] text-slate-500 mt-1">Qdrant, Redis, Postgres, Neo4j</div>
          </div>
        </section>

        {/* Quick Capture Input Bar */}
        <section className="bg-slate-900/70 border border-slate-800 rounded-2xl p-6 shadow-xl space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div>
              <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                <Sparkles className="w-5 h-5 text-indigo-400" />
                Omnivorous Quick Capture
              </h2>
              <p className="text-xs text-slate-400">
                Instantly feed links, articles, documents, or quick thoughts into your associative memory graph.
              </p>
            </div>

            {/* Mode Toggle */}
            <div className="flex items-center bg-slate-950 p-1 rounded-xl border border-slate-800 self-start sm:self-auto">
              <button
                type="button"
                onClick={() => setCaptureType('url')}
                className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                  captureType === 'url'
                    ? 'bg-indigo-600 text-white shadow'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <Link2 className="w-3.5 h-3.5" />
                URL / Web
              </button>
              <button
                type="button"
                onClick={() => setCaptureType('note')}
                className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                  captureType === 'note'
                    ? 'bg-indigo-600 text-white shadow'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <FileText className="w-3.5 h-3.5" />
                Quick Note
              </button>
            </div>
          </div>

          {/* Form */}
          <form onSubmit={handleCaptureSubmit} className="flex flex-col sm:flex-row gap-3">
            <div className="relative flex-1">
              <input
                type={captureType === 'url' ? 'url' : 'text'}
                placeholder={
                  captureType === 'url'
                    ? 'Paste an article, GitHub repository, PDF, or YouTube URL...'
                    : 'Type a thought, task, snippet, or note to associate...'
                }
                value={captureInput}
                onChange={(e) => setCaptureInput(e.target.value)}
                className="w-full bg-slate-950 border border-slate-700 rounded-xl px-4 py-3 text-sm text-slate-100 placeholder-slate-500 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent transition"
              />
            </div>
            <button
              type="submit"
              className="inline-flex items-center justify-center gap-2 px-6 py-3 bg-gradient-to-r from-indigo-500 to-indigo-600 hover:from-indigo-600 hover:to-indigo-700 text-white font-medium text-sm rounded-xl transition shadow-lg shadow-indigo-500/20 shrink-0"
            >
              <span>Capture</span>
              <ArrowRight className="w-4 h-4" />
            </button>
          </form>

          {/* Recent Ingestions ticker */}
          <div className="pt-2 border-t border-slate-800/80">
            <div className="text-xs font-medium text-slate-400 mb-2 flex items-center gap-2">
              <Activity className="w-3.5 h-3.5 text-indigo-400" />
              <span>Recent Memory Ingestions:</span>
            </div>
            <div className="space-y-2 max-h-28 overflow-y-auto pr-2">
              {capturedItems.map((item) => (
                <div
                  key={item.id}
                  className="flex items-center justify-between text-xs bg-slate-950/60 border border-slate-800/60 px-3 py-2 rounded-lg"
                >
                  <div className="flex items-center gap-2 truncate mr-3">
                    {item.type === 'url' ? (
                      <Link2 className="w-3.5 h-3.5 text-cyan-400 shrink-0" />
                    ) : (
                      <FileText className="w-3.5 h-3.5 text-amber-400 shrink-0" />
                    )}
                    <span className="truncate text-slate-300">{item.content}</span>
                  </div>
                  <span className="text-[11px] text-slate-500 shrink-0">{item.timestamp}</span>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* Chat Viewport Skeleton with Mock Streaming Preview */}
        <section className="bg-slate-900/70 border border-slate-800 rounded-2xl p-6 shadow-xl space-y-4">
          <div className="flex items-center justify-between border-b border-slate-800 pb-4">
            <div className="flex items-center gap-3">
              <div className="w-8 h-8 rounded-lg bg-indigo-500/20 border border-indigo-500/30 flex items-center justify-center text-indigo-400">
                <Bot className="w-4 h-4" />
              </div>
              <div>
                <h3 className="text-base font-semibold text-white">Multimodal Synthesis & Retrieval</h3>
                <p className="text-xs text-slate-400">Hybrid Dense Vector (Qdrant) + Knowledge Graph (Neo4j) Context</p>
              </div>
            </div>
            <div className="flex items-center gap-2 text-xs text-slate-400">
              <span className="px-2 py-1 rounded bg-slate-800 text-slate-300 font-mono text-[11px]">
                gpt-4o / Claude-3.5-Sonnet
              </span>
            </div>
          </div>

          {/* Conversation Stream Skeleton */}
          <div className="space-y-4 py-2 min-h-[220px]">
            {/* User message */}
            <div className="flex justify-end">
              <div className="max-w-xl bg-indigo-600/90 text-white px-4 py-3 rounded-2xl rounded-tr-none text-sm shadow">
                How does WikiMe handle multimodal ingestion across text, PDFs, and YouTube videos?
              </div>
            </div>

            {/* AI Assistant Mock Streaming Response */}
            <div className="flex justify-start items-start gap-3">
              <div className="w-7 h-7 rounded-md bg-slate-800 border border-slate-700 flex items-center justify-center text-indigo-400 shrink-0 mt-1">
                <Brain className="w-4 h-4" />
              </div>
              <div className="max-w-2xl bg-slate-950/80 border border-slate-800 rounded-2xl rounded-tl-none p-4 text-sm text-slate-200 space-y-3">
                <p>
                  WikiMe utilizes an omnivorous ingestion pipeline orchestrated through our FastAPI Gateway (<code className="text-indigo-400 bg-slate-900 px-1.5 py-0.5 rounded text-xs">:8000</code>) and AI Engine (<code className="text-indigo-400 bg-slate-900 px-1.5 py-0.5 rounded text-xs">:8080</code>):
                </p>
                <ul className="list-disc list-inside space-y-1.5 text-slate-300 text-xs">
                  <li><strong className="text-white">Document Parsing:</strong> Chunking via Docling / PyMuPDF with table and visual preservation.</li>
                  <li><strong className="text-white">Hybrid Retrieval:</strong> Dual indexing into Qdrant for semantic dense embeddings and Neo4j for relational entity graphs.</li>
                  <li><strong className="text-white">Streaming Synthesis:</strong> Agentic synthesis powered by LangGraph with live citations and confidence scoring.</li>
                </ul>
                <div className="pt-2 flex items-center gap-2 text-[11px] text-slate-500">
                  <ShieldCheck className="w-3.5 h-3.5 text-emerald-400" />
                  <span>Synthesized with 3 retrieved citations in 420ms</span>
                </div>
              </div>
            </div>
          </div>

          {/* Chat Input Field */}
          <div className="pt-2">
            <div className="relative">
              <input
                type="text"
                placeholder="Ask your second brain anything across all captured sources..."
                value={chatInput}
                onChange={(e) => setChatInput(e.target.value)}
                className="w-full bg-slate-950 border border-slate-700 rounded-xl pl-4 pr-12 py-3 text-sm text-slate-100 placeholder-slate-500 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent transition"
              />
              <button
                type="button"
                className="absolute right-2.5 top-1/2 -translate-y-1/2 p-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white transition"
              >
                <Send className="w-4 h-4" />
              </button>
            </div>
          </div>
        </section>
      </main>

      {/* Footer */}
      <footer className="border-t border-slate-900 py-6 text-center text-xs text-slate-500">
        WikiMe Monorepo • Unified Services: Frontend, API Gateway, AI Service, and Datastores
      </footer>
    </div>
  );
}
