"use client";

import { useState } from "react";
import { Clock } from "lucide-react";

/**
 * Shown when the dataset neither declares a time column nor has one that
 * looks time-like. The choice is view state only: the Timeline and the map
 * use it at once, and saving it to the dataset is a separate header action.
 */
export function TimeColumnPicker({
  columns,
  onPick,
}: {
  columns: Array<{ name: string; type: string }>;
  onPick: (column: string) => void;
}) {
  const [choice, setChoice] = useState<string>(columns[0]?.name ?? "");

  if (columns.length === 0) {
    return (
      <div className="flex flex-col h-full items-center justify-center text-[11px] text-content-tertiary">
        <Clock className="h-5 w-5 mb-2 text-content-tertiary" />
        This dataset has no columns to use as time.
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full items-center justify-center gap-2 text-[11px] text-content-tertiary">
      <Clock className="h-5 w-5 text-content-tertiary" />
      <span>Which column holds the time?</span>
      <div className="flex items-center gap-1">
        <select
          aria-label="Time column"
          value={choice}
          onChange={(e) => setChoice(e.target.value)}
          className="text-[10px] bg-secondary rounded px-1 h-[20px] border-0 text-foreground outline-none cursor-pointer max-w-[160px]"
        >
          {columns.map((c) => (
            <option key={c.name} value={c.name}>{c.name} ({c.type})</option>
          ))}
        </select>
        <button
          onClick={() => onPick(choice)}
          disabled={!choice}
          className="text-[10px] px-2 h-[20px] rounded bg-primary text-primary-foreground disabled:opacity-50"
        >
          Use as time column
        </button>
      </div>
    </div>
  );
}
