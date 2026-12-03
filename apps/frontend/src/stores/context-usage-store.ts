import { create } from 'zustand';

interface ContextUsageData {
  current_tokens: number;
}

interface SummarizingData {
  status: 'started' | 'completed' | 'failed';
  tokens_before?: number;
  tokens_after?: number;
  updatedAt?: number;
}

interface ContextUsageStore {
  usageByThread: Record<string, ContextUsageData>;
  summarizingByThread: Record<string, SummarizingData>;
  setUsage: (threadId: string, usage: any) => void;
  getUsage: (threadId: string) => ContextUsageData | null;
  setSummarizing: (threadId: string, data: SummarizingData) => void;
  clearSummarizing: (threadId: string) => void;
  isSummarizing: (threadId: string) => boolean;
}

export const useContextUsageStore = create<ContextUsageStore>((set, get) => ({
  usageByThread: {},
  summarizingByThread: {},
  setUsage: (threadId, usage) => {
    set((state) => ({
      usageByThread: { ...state.usageByThread, [threadId]: { current_tokens: usage.current_tokens } },
    }));
  },
  getUsage: (threadId) => get().usageByThread[threadId] || null,
  setSummarizing: (threadId, data) => {
    set((state) => ({
      summarizingByThread: {
        ...state.summarizingByThread,
        [threadId]: { ...data, updatedAt: Date.now() },
      },
    }));
  },
  clearSummarizing: (threadId) => {
    set((state) => {
      // Only clear a stuck "started" — a received completed/failed notice
      // should still get its few seconds of display.
      if (state.summarizingByThread[threadId]?.status !== 'started') return state;
      const next = { ...state.summarizingByThread };
      delete next[threadId];
      return { summarizingByThread: next };
    });
  },
  isSummarizing: (threadId) => get().summarizingByThread[threadId]?.status === 'started',
}));

