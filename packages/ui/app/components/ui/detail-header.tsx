"use client";

import { useState, useCallback } from "react";
import { ArrowLeft } from "lucide-react";
import { cn } from "@/lib/utils";

const ACTION_VARIANTS = {
  default: "text-content-secondary hover:text-content-primary hover:bg-secondary",
  accent: "bg-accent text-accent-foreground hover:bg-accent-hover",
  danger: "bg-error/10 text-error-text hover:bg-error/20",
} as const;

export interface DetailHeaderActionProps {
  icon?: React.ComponentType<{ className?: string }>;
  label?: string;
  onClick: (e: React.MouseEvent) => void;
  variant?: keyof typeof ACTION_VARIANTS;
  disabled?: boolean;
}

export function DetailHeaderAction({
  icon: Icon,
  label,
  onClick,
  variant = "default",
  disabled,
}: DetailHeaderActionProps) {
  const classes = cn(
    "flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded transition-colors disabled:opacity-50",
    ACTION_VARIANTS[variant],
  );

  return (
    <button
      onClick={onClick}
      disabled={disabled}
      className={classes}
    >
      {Icon && <Icon className="h-2.5 w-2.5" />}
      {label}
    </button>
  );
}

interface DetailHeaderProps {
  title: string;
  onBack: () => void;
  onTitleChange?: (newTitle: string) => void;
  sticky?: boolean;
  children?: React.ReactNode;
}

export function DetailHeader({
  title,
  onBack,
  onTitleChange,
  sticky = false,
  children,
}: DetailHeaderProps) {
  const [editing, setEditing] = useState(false);
  const [editValue, setEditValue] = useState(title);

  const inputRef = useCallback((node: HTMLInputElement | null) => {
    if (node) {
      node.focus();
      node.select();
    }
  }, []);

  const handleSave = () => {
    const trimmed = editValue.trim();
    if (trimmed && trimmed !== title && onTitleChange) {
      onTitleChange(trimmed);
    }
    setEditing(false);
  };

  const handleDoubleClick = () => {
    if (!onTitleChange) return;
    setEditValue(title);
    setEditing(true);
  };

  return (
    <div
      className={cn(
        "flex items-center gap-2 h-[38px] px-3 shrink-0 border-b border-subtle shadow-[0_1px_3px_rgba(0,0,0,0.08)]",
        sticky && "sticky top-0 bg-card z-10",
      )}
    >
      <button
        onClick={onBack}
        aria-label="Back"
        className="text-content-tertiary hover:text-content-secondary"
      >
        <ArrowLeft className="h-3.5 w-3.5" />
      </button>

      {editing ? (
        <input
          ref={inputRef}
          value={editValue}
          aria-label="Title"
          onChange={(e) => setEditValue(e.target.value)}
          onBlur={handleSave}
          onKeyDown={(e) => {
            if (e.key === "Enter") handleSave();
            if (e.key === "Escape") setEditing(false);
          }}
          className="flex-1 text-[11px] font-semibold text-content-primary bg-transparent border-b border-accent outline-none"
        />
      ) : (
        <span
          className={cn(
            "text-[11px] font-semibold text-content-primary flex-1 truncate",
            onTitleChange && "cursor-text",
          )}
          onDoubleClick={handleDoubleClick}
        >
          {title}
        </span>
      )}

      {children}
    </div>
  );
}
