"use client";

import { useEffect, useState } from "react";
import { AlertCircle, CheckCircle2, Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { useContextUsageStore } from "@/stores/context-usage-store";

const COMPLETED_VISIBLE_MS = 8000;
// Backend compaction is time-boxed (30s summary timeout plus file writes);
// a "started" notice older than this is stale state, not a running compaction.
const STARTED_VISIBLE_MS = 10 * 60 * 1000;

function formatTokens(tokens?: number): string | null {
  if (!tokens) return null;
  return tokens >= 1000 ? `${(tokens / 1000).toFixed(0)}k` : `${tokens}`;
}

/**
 * Claude Code-style compaction notice in the transcript: a spinner while the
 * conversation is being summarized, then a short confirmation with the
 * before/after token counts. Driven by the `summarizing context` stream event.
 */
export function ContextCompactionNotice({ threadId }: { threadId?: string }) {
  const t = useTranslations("thread.compaction");
  const data = useContextUsageStore((state) =>
    threadId ? state.summarizingByThread[threadId] : undefined,
  );
  const [now, setNow] = useState(() => Date.now());

  const status = data?.status;
  const updatedAt = data?.updatedAt;

  useEffect(() => {
    if (!data) return;
    if (data.status === "started") {
      setNow(Date.now());
      const id = setInterval(() => setNow(Date.now()), 1000);
      return () => clearInterval(id);
    }
    // Auto-hide the completed/failed notice after a few seconds.
    const remaining = COMPLETED_VISIBLE_MS - (Date.now() - (data.updatedAt || 0));
    if (remaining > 0) {
      const id = setTimeout(() => setNow(Date.now()), remaining + 50);
      return () => clearTimeout(id);
    }
  }, [data]);

  if (!data || !status) return null;

  if (status === "started") {
    if (!updatedAt || now - updatedAt > STARTED_VISIBLE_MS) return null;
  } else if (!updatedAt || now - updatedAt > COMPLETED_VISIBLE_MS) {
    return null;
  }

  const elapsedSeconds =
    status === "started" && updatedAt
      ? Math.max(0, Math.floor((now - updatedAt) / 1000))
      : 0;

  const tokensBefore = formatTokens(data.tokens_before);
  const tokensAfter = formatTokens(data.tokens_after);

  return (
    <div className="mt-6" role="status" aria-live="polite">
      <div className="flex items-center gap-3">
        <div className="h-px flex-1 bg-border/60" />
        <div className="flex items-center gap-2 rounded-full border border-border bg-card px-3.5 py-2 shadow-sm">
          {status === "started" && (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />
              <span className="text-xs font-medium text-foreground">
                {t("compacting")}
              </span>
              {elapsedSeconds >= 2 && (
                <span className="text-[11px] text-muted-foreground tabular-nums">
                  {elapsedSeconds}s
                </span>
              )}
            </>
          )}
          {status === "completed" && (
            <>
              <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
              <span className="text-xs font-medium text-foreground">
                {t("compacted")}
              </span>
              {tokensBefore && tokensAfter && (
                <span className="text-[11px] text-muted-foreground tabular-nums">
                  {t("compactedTokens", { before: tokensBefore, after: tokensAfter })}
                </span>
              )}
            </>
          )}
          {status === "failed" && (
            <>
              <AlertCircle className="h-3.5 w-3.5 text-amber-500" />
              <span className="text-xs font-medium text-foreground">
                {t("compactFailed")}
              </span>
            </>
          )}
        </div>
        <div className="h-px flex-1 bg-border/60" />
      </div>
      {status === "started" && (
        <p className="mt-2 text-center text-[11px] text-muted-foreground">
          {t("compactingHint")}
        </p>
      )}
    </div>
  );
}
