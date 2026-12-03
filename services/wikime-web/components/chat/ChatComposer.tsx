'use client';

import React, { useRef, useState } from 'react';
import { Plus, Brain, Mic, AudioLines, ArrowUp } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { toast } from 'sonner';

export interface ChatComposerProps {
  onSubmit?: (query: string) => void;
  className?: string;
  autoFocus?: boolean;
}

export function ChatComposer({ onSubmit, className = '', autoFocus = false }: ChatComposerProps) {
  const [query, setQuery] = useState('');
  const [isVoiceActive, setIsVoiceActive] = useState(false);
  const [isMicListening, setIsMicListening] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const isThinkModeActive = useUIStore((state) => state.isThinkModeActive);
  const toggleThinkMode = useUIStore((state) => state.toggleThinkMode);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleFormSubmit();
    }
  };

  const handleFormSubmit = () => {
    const trimmed = query.trim();
    if (!trimmed) return;
    if (onSubmit) {
      onSubmit(trimmed);
    }
    setQuery('');
  };

  const handlePlusClick = () => {
    fileInputRef.current?.click();
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (files && files.length > 0) {
      const fileName = files[0].name;
      toast.info('File attached', {
        description: fileName,
      });
      // Reset input value so same file can be picked again if needed
      e.target.value = '';
    }
  };

  const handleMicClick = () => {
    if (isMicListening) {
      setIsMicListening(false);
      toast.dismiss();
      toast.info('Microphone stopped');
    } else {
      setIsMicListening(true);
      toast.info('Microphone listening', {
        description: 'Speak your question or prompt',
      });
    }
  };

  const handleVoiceToggle = () => {
    const nextState = !isVoiceActive;
    setIsVoiceActive(nextState);
    if (nextState) {
      toast.success('Live voice mode enabled', {
        description: 'Audio input and playback active',
      });
    } else {
      toast.info('Live voice mode disconnected');
    }
  };

  const hasQuery = query.trim().length > 0;

  return (
    <div
      className={`w-full max-w-[760px] mx-auto bg-[#19191B] border border-[#EDEDED]/[0.08] focus-within:border-[#EDEDED]/[0.20] rounded-2xl p-3 transition-[border-color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] ${className}`}
    >
      {/* Hidden file input for attachment dialog */}
      <input
        ref={fileInputRef}
        type="file"
        className="hidden"
        onChange={handleFileChange}
        aria-hidden="true"
      />

      {/* Top Input Row */}
      <div className="flex items-center">
        <input
          ref={inputRef}
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={handleKeyDown}
          autoFocus={autoFocus}
          placeholder="Ask your saved memories"
          className="w-full min-w-0 bg-transparent border-0 px-2 py-1 text-[15px] leading-6 text-[#EDEDED] placeholder:text-[#85858B] font-sans selection:bg-[#E09F3E]/25 focus:outline-none focus:ring-0"
        />
      </div>

      {/* Bottom Action Bar */}
      <div className="mt-2 pt-2 border-t border-[#EDEDED]/[0.08] flex items-center justify-between gap-2">
        <div className="flex items-center gap-1">
          {/* Attach Action */}
          <button
            type="button"
            onClick={handlePlusClick}
            aria-label="Attach file or tool"
            className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg text-xs text-[#A1A1A6] hover:text-[#EDEDED] hover:bg-[#232325] cursor-pointer transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70"
          >
            <Plus className="w-4 h-4 shrink-0" strokeWidth={1.5} />
            <span>Attach</span>
          </button>

          {/* Think Toggle */}
          <button
            type="button"
            onClick={toggleThinkMode}
            aria-label="Toggle think mode"
            aria-pressed={isThinkModeActive}
            className={`inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg text-xs cursor-pointer select-none transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 ${
              isThinkModeActive
                ? 'bg-[#E09F3E]/12 text-[#E09F3E] border border-[#E09F3E]/30'
                : 'text-[#A1A1A6] border border-transparent hover:text-[#EDEDED] hover:bg-[#232325]'
            }`}
          >
            <Brain className="w-4 h-4 shrink-0" strokeWidth={1.5} />
            <span>Think</span>
          </button>

          {/* Microphone Toggle */}
          <button
            type="button"
            onClick={handleMicClick}
            aria-label="Microphone voice input"
            aria-pressed={isMicListening}
            className={`inline-flex items-center justify-center h-8 w-8 rounded-lg cursor-pointer transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 ${
              isMicListening
                ? 'text-[#E09F3E] bg-[#E09F3E]/12'
                : 'text-[#85858B] hover:text-[#EDEDED] hover:bg-[#232325]'
            }`}
          >
            <Mic className="w-4 h-4" strokeWidth={1.5} />
          </button>

          {/* Live Voice Toggle */}
          <button
            type="button"
            onClick={handleVoiceToggle}
            aria-label="Toggle live voice interaction"
            aria-pressed={isVoiceActive}
            className={`inline-flex items-center justify-center h-8 w-8 rounded-lg cursor-pointer transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70 ${
              isVoiceActive
                ? 'bg-[#E09F3E]/12 text-[#E09F3E]'
                : 'text-[#85858B] hover:text-[#EDEDED] hover:bg-[#232325]'
            }`}
          >
            <AudioLines className="w-4 h-4" strokeWidth={1.5} />
          </button>
        </div>

        {/* Send Submit Button */}
        <button
          type="button"
          onClick={handleFormSubmit}
          disabled={!hasQuery}
          aria-label="Send message"
          className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg bg-[#EDEDED] text-[#141415] hover:bg-[#D6D6D8] disabled:opacity-40 disabled:cursor-not-allowed font-medium text-xs cursor-pointer transition-[color,background-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70"
        >
          <ArrowUp className="w-4 h-4" strokeWidth={1.5} />
          <span>Send</span>
        </button>
      </div>
    </div>
  );
}

export default ChatComposer;
