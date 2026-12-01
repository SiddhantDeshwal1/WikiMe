'use client';

import React, { useRef, useState } from 'react';
import { Plus, Brain, Mic, AudioLines } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';
import { toast } from 'sonner';

export interface ChatComposerProps {
  onSubmit?: (query: string) => void;
  className?: string;
  autoFocus?: boolean;
}

export function ChatComposer({
  onSubmit,
  className = '',
  autoFocus = false,
}: ChatComposerProps) {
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
      toast.info('Microphone listening...', {
        description: 'Speak your question or prompt clearly',
      });
    }
  };

  const handleVoiceToggle = () => {
    const nextState = !isVoiceActive;
    setIsVoiceActive(nextState);
    if (nextState) {
      toast.success('Live voice mode activated', {
        description: 'Audio duplex communication enabled',
      });
    } else {
      toast.info('Live voice mode disconnected');
    }
  };

  return (
    <div
      className={`relative mx-auto flex items-center justify-between transition-colors duration-150 focus-within:!border-[#3E3E3E] ${className}`}
      style={{
        width: 'min(1140px, calc(100% - 48px))',
        height: '78px',
        backgroundColor: '#1B1B1B',
        border: '1px solid #292929',
        borderRadius: '999px',
        padding: '0 24px',
      }}
    >
      {/* Hidden file input for attachment dialog */}
      <input
        ref={fileInputRef}
        type="file"
        className="hidden"
        onChange={handleFileChange}
        aria-hidden="true"
      />

      {/* Left Section: Plus Icon & Text Input */}
      <div className="flex flex-1 items-center gap-3 overflow-hidden pr-3">
        {/* Plus Action */}
        <button
          type="button"
          onClick={handlePlusClick}
          aria-label="Attach file or tool"
          className="flex h-6 w-6 shrink-0 cursor-pointer items-center justify-center text-[#EDEDED] transition-colors duration-150 hover:text-white"
        >
          <Plus size={24} />
        </button>

        {/* Text Input */}
        <input
          ref={inputRef}
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={handleKeyDown}
          autoFocus={autoFocus}
          placeholder="Ask WikiMe"
          className="flex-1 min-w-0 bg-transparent border-0 outline-none text-[20px] text-[#EDEDED] placeholder-[#B4B4B4] font-sans selection:bg-[#63A8F8]/30 focus:ring-0 focus:outline-none"
        />
      </div>

      {/* Right Section: Think Control, Mic, Voice Button */}
      <div className="flex shrink-0 items-center gap-[22px]">
        {/* Think Toggle */}
        <button
          type="button"
          onClick={toggleThinkMode}
          aria-label="Toggle think mode"
          className={`group flex cursor-pointer items-center gap-2 select-none transition-all duration-150 ${
            isThinkModeActive
              ? 'text-[#63A8F8] drop-shadow-[0_0_8px_rgba(99,168,248,0.4)]'
              : 'text-[#B4B4B4] hover:text-[#EDEDED]'
          }`}
        >
          <Brain
            size={22}
            className={`transition-colors duration-150 ${
              isThinkModeActive
                ? 'text-[#63A8F8]'
                : 'text-[#B4B4B4] group-hover:text-[#EDEDED]'
            }`}
          />
          <span
            className="text-[19px] font-normal leading-none"
            style={{
              color: isThinkModeActive ? '#63A8F8' : undefined,
            }}
          >
            Think
          </span>
        </button>

        {/* Microphone Button */}
        <button
          type="button"
          onClick={handleMicClick}
          aria-label="Microphone voice input"
          className={`flex h-6 w-6 cursor-pointer items-center justify-center transition-colors duration-150 ${
            isMicListening
              ? 'text-[#63A8F8] animate-pulse'
              : 'text-[#D0D0D0] hover:text-white'
          }`}
        >
          <Mic size={24} />
        </button>

        {/* Voice Action Button */}
        <button
          type="button"
          onClick={handleVoiceToggle}
          aria-label="Toggle live voice interaction"
          className={`relative flex items-center justify-center rounded-full cursor-pointer transition-all duration-120 hover:brightness-110 active:scale-95 ${
            isVoiceActive ? 'ring-2 ring-[#48A04C] ring-offset-2 ring-offset-black' : ''
          }`}
          style={{
            width: '54px',
            height: '54px',
            minWidth: '54px',
            minHeight: '54px',
            backgroundColor: '#48A04C',
            border: 'none',
          }}
        >
          <AudioLines size={22} color="#FFFFFF" className={isVoiceActive ? 'animate-pulse' : ''} />
        </button>
      </div>
    </div>
  );
}

export default ChatComposer;
