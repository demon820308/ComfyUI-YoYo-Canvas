import { useEffect, useState } from "react";
import {
  QUICK_ASPECT_RATIOS,
  computeResolutionPreview,
  computeWidthHeightForMp,
  detectQuickAspectRatio,
  type SourceMediaSize,
} from "./workflow-utils";

/** Universal ratio + megapixel quick-calculator for any workflow exposing width & height ports. */
export function WidthHeightPresetBar({
  width,
  height,
  compact = false,
  sourceSize = null,
  onApply,
}: {
  width: number;
  height: number;
  compact?: boolean;
  sourceSize?: SourceMediaSize | null;
  onApply: (nextW: number, nextH: number) => void;
}) {
  const computedMp =
    width > 0 && height > 0 ? Number(((width * height) / 1_000_000).toFixed(2)) : 1;
  const [mpDraft, setMpDraft] = useState(() => String(computedMp));
  const [editingMp, setEditingMp] = useState(false);

  useEffect(() => {
    if (!editingMp) setMpDraft(String(computedMp));
  }, [computedMp, editingMp]);

  const activeRatio = detectQuickAspectRatio(width, height);

  const applyMp = (raw: string) => {
    const mp = Number(raw);
    if (!Number.isFinite(mp) || mp <= 0 || mp > 32) return;
    const next = computeWidthHeightForMp(width || 1024, height || 1024, mp);
    if (next) onApply(next.width, next.height);
  };

  return (
    <div
      className={
        compact
          ? "col-span-2 flex flex-col gap-1 rounded border border-[var(--border)]/70 bg-[var(--surface)]/60 p-1.5"
          : "flex flex-col gap-1.5 rounded-xl border border-[var(--border)] bg-[var(--surface-2)] p-2.5"
      }
    >
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <span className={compact ? "text-[10px] text-[var(--dim)]" : "text-xs font-medium text-[var(--text)]"}>
          快捷比例 / 分辨率 (MP)
        </span>
        <div className="flex items-center gap-1">
          <input
            type="number"
            step="0.1"
            min={0.1}
            max={16}
            value={mpDraft}
            onFocus={() => setEditingMp(true)}
            onBlur={() => {
              setEditingMp(false);
              setMpDraft(String(computedMp));
            }}
            onChange={(e) => {
              const v = e.target.value;
              setMpDraft(v);
              applyMp(v);
            }}
            aria-label="分辨率 (MP)"
            className={
              compact
                ? "w-14 rounded border border-[var(--border)] bg-[var(--surface)] px-1 py-0.5 text-[11px] tabular-nums text-[var(--text)] outline-none focus:border-[var(--accent)]"
                : "w-16 rounded-lg border border-[var(--border)] bg-[var(--surface)] px-1.5 py-0.5 text-xs tabular-nums text-[var(--text)] outline-none focus:border-[var(--accent)]"
            }
          />
          <span className="text-[10px] text-[var(--dim)]">MP</span>
          <button
            type="button"
            onClick={() => {
              if (width > 0 && height > 0) onApply(height, width);
            }}
            title="互换宽高"
            aria-label="互换宽高"
            className="rounded border border-[var(--border)] bg-[var(--surface)] px-1.5 py-0.5 text-[10px] text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
          >
            ⇄
          </button>
        </div>
      </div>
      <div className="flex flex-wrap gap-1">
        {QUICK_ASPECT_RATIOS.map((ratio) => {
          const active = activeRatio === ratio;
          return (
            <button
              key={ratio}
              type="button"
              onClick={() => {
                const mp = Number(mpDraft);
                const budget = Number.isFinite(mp) && mp > 0 ? mp : computedMp;
                const next = computeResolutionPreview(ratio, budget);
                if (next) onApply(next.width, next.height);
              }}
              className={`rounded px-1.5 py-0.5 text-[10px] tabular-nums transition-colors ${
                active
                  ? "bg-[var(--accent)] font-medium text-[var(--accent-ink)]"
                  : "border border-[var(--border)] bg-[var(--surface)] text-[var(--dim)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
              }`}
            >
              {ratio}
            </button>
          );
        })}
        {sourceSize ? (
          <button
            type="button"
            onClick={() => onApply(sourceSize.width, sourceSize.height)}
            title={`按「${sourceSize.title}」原图比例填入 ${sourceSize.width}×${sourceSize.height}（原图 ${sourceSize.rawWidth}×${sourceSize.rawHeight}）`}
            className="rounded border border-[var(--accent)]/60 bg-[var(--accent-soft)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--accent)] hover:brightness-110"
          >
            跟随输入图
          </button>
        ) : null}
      </div>
    </div>
  );
}
