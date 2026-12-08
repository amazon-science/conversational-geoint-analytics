"use client";

import { useState, useMemo, useCallback, type ReactNode } from "react";
import { Search } from "lucide-react";
import { List, useDynamicRowHeight } from "react-window";
import { cn } from "@/lib/utils";

const BADGE_VARIANTS = {
  default: "bg-content-tertiary/10 text-content-tertiary",
  danger: "bg-red-400/10 text-red-500",
  warning: "bg-amber-400/10 text-amber-500",
  success: "bg-emerald-400/10 text-emerald-500",
  accent: "bg-accent/10 text-primary-text",
  muted: "bg-indigo-400/10 text-indigo-400",
} as const;

export interface EntityListBadgeProps {
  label: string;
  variant?: keyof typeof BADGE_VARIANTS;
}

export function EntityListBadge({ label, variant = "default" }: EntityListBadgeProps) {
  return (
    <span
      className={cn(
        "text-[9px] font-medium px-1.5 py-0.5 rounded-full whitespace-nowrap",
        BADGE_VARIANTS[variant],
      )}
    >
      {label}
    </span>
  );
}

const ACTION_VARIANTS = {
  default: "bg-content-tertiary/10 text-content-secondary hover:bg-content-tertiary/20",
  danger: "bg-red-500/10 text-red-600 hover:bg-red-500/20",
  warning: "bg-amber-500/10 text-amber-600 hover:bg-amber-500/20",
  success: "bg-emerald-500/10 text-emerald-600 hover:bg-emerald-500/20",
} as const;

export interface EntityListActionProps {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  onClick: (e: React.MouseEvent) => void;
  variant?: keyof typeof ACTION_VARIANTS;
}

export function EntityListAction({
  icon: Icon,
  label,
  onClick,
  variant = "default",
}: EntityListActionProps) {
  return (
    <button
      onClick={(e) => {
        e.stopPropagation();
        onClick(e);
      }}
      className={cn(
        "flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[9px] font-medium transition-colors",
        ACTION_VARIANTS[variant],
      )}
    >
      <Icon className="h-2.5 w-2.5" />
      {label}
    </button>
  );
}

export interface ToolbarAction {
  label: string;
  icon?: React.ComponentType<{ className?: string }>;
  onClick: () => void;
  variant?: "default" | "accent";
}

/**
 * Above this many rows the list is windowed rather than fully mounted.
 * Small static lists (members, chats, capabilities) stay on the plain path so
 * their DOM and scroll behavior are untouched.
 */
const VIRTUALIZE_THRESHOLD = 60;

/** Seed height for the dynamic-height cache; real heights are measured. */
const DEFAULT_ROW_HEIGHT = 64;

/**
 * Viewport height assumed before the real one is measured.
 *
 * A percentage `style.height` is not a number react-window can use, so until
 * the ResizeObserver reports the flex-resolved height this is what decides how
 * many rows mount. Without it the list would render zero rows during SSR and
 * under jsdom (where ResizeObserver never fires).
 */
const DEFAULT_VIEWPORT_HEIGHT = 600;

/** How close to the end of the loaded rows before asking for the next page. */
const LOAD_MORE_SLACK = 8;

export interface EntityListProps<T> {
  items: T[];
  isLoading?: boolean;
  error?: Error | null;

  getKey: (item: T) => string;
  getTitle: (item: T) => string;
  getSearchableText?: (item: T) => string;

  onSelect: (item: T) => void;

  searchPlaceholder?: string;
  toolbarActions?: ToolbarAction[];

  emptyMessage?: ReactNode;
  emptySearchMessage?: string;
  loadingMessage?: string;

  truncateTitle?: boolean;

  renderStatus?: (item: T) => React.ReactNode;
  renderBadges?: (item: T) => React.ReactNode;
  renderMeta?: (item: T) => React.ReactNode;
  renderActions?: (item: T) => React.ReactNode;

  /**
   * Hand search off to the caller (server-side search).
   *
   * When provided, the component stops filtering `items` — the caller owns
   * what `items` contains for the current term. Without it, search filters
   * `items` in the browser as before.
   */
  onSearchChange?: (value: string) => void;
  /** Caller-owned search term. Required with `onSearchChange`. */
  searchValue?: string;

  /** More pages exist; used with `onLoadMore`. */
  hasMore?: boolean;
  /** Ask for the next page. Providing this also enables windowing. */
  onLoadMore?: () => void;
  /** A next-page request is in flight. */
  isLoadingMore?: boolean;
}

interface RowChromeProps<T> {
  getKey: (item: T) => string;
  getTitle: (item: T) => string;
  onSelect: (item: T) => void;
  truncateTitle?: boolean;
  renderStatus?: (item: T) => React.ReactNode;
  renderBadges?: (item: T) => React.ReactNode;
  renderMeta?: (item: T) => React.ReactNode;
  renderActions?: (item: T) => React.ReactNode;
}

/** One row. Shared by the plain and windowed paths so they cannot diverge. */
function EntityRowBody<T>({
  item,
  getTitle,
  onSelect,
  truncateTitle,
  renderStatus,
  renderBadges,
  renderMeta,
  renderActions,
}: RowChromeProps<T> & { item: T }) {
  return (
    <div
      className="px-4 py-3 hover:bg-surface-elevated transition-colors cursor-pointer"
      onClick={() => onSelect(item)}
    >
      {/* Row 1: status + title + badges */}
      <div className={cn("flex gap-2", truncateTitle ? "items-center" : "items-start")}>
        {renderStatus && renderStatus(item)}
        <span className={cn("text-xs font-medium text-content-primary flex-1 min-w-0", truncateTitle ? "truncate" : "break-words")}>
          {getTitle(item)}
        </span>
        {renderBadges && (
          <div className="flex items-center gap-1 flex-shrink-0">
            {renderBadges(item)}
          </div>
        )}
      </div>

      {/* Row 2: metadata */}
      {renderMeta && (
        <div className={cn("flex items-center gap-3 mt-1.5 text-[9px] text-content-tertiary", renderStatus && "ml-5")}>
          {renderMeta(item)}
        </div>
      )}

      {/* Row 3: actions */}
      {renderActions && (
        <div className={cn("flex items-center gap-1 mt-2", renderStatus && "ml-5")}>
          {renderActions(item)}
        </div>
      )}
    </div>
  );
}

interface VirtualRowProps<T> extends RowChromeProps<T> {
  rows: T[];
}

interface VirtualRowAria {
  "aria-posinset": number;
  "aria-setsize": number;
  role: "listitem";
}

function VirtualRow<T>({
  ariaAttributes,
  index,
  style,
  rows,
  ...chrome
}: {
  ariaAttributes: VirtualRowAria;
  index: number;
  style: React.CSSProperties;
} & VirtualRowProps<T>) {
  const item = rows[index];
  if (!item) return null;
  return (
    // ariaAttributes must be applied: windowing removes the rows a screen
    // reader would otherwise count, so position/size have to be stated.
    <div style={style} className="border-b border-subtle" {...ariaAttributes}>
      <EntityRowBody item={item} {...chrome} />
    </div>
  );
}

export function EntityList<T>({
  items,
  isLoading,
  error,
  getKey,
  getTitle,
  getSearchableText,
  onSelect,
  searchPlaceholder = "Search...",
  toolbarActions,
  emptyMessage = "No items",
  emptySearchMessage = "No items match your search",
  loadingMessage = "Loading...",
  truncateTitle = false,
  renderStatus,
  renderBadges,
  renderMeta,
  renderActions,
  onSearchChange,
  searchValue,
  hasMore = false,
  onLoadMore,
  isLoadingMore = false,
}: EntityListProps<T>) {
  const [localSearch, setLocalSearch] = useState("");
  const serverSearch = !!onSearchChange;
  const search = serverSearch ? (searchValue ?? "") : localSearch;

  const searchFn = getSearchableText ?? getTitle;

  const filtered = useMemo(() => {
    // Server-side search: `items` already reflects the term.
    if (serverSearch || !search) return items;
    const lower = search.toLowerCase();
    return items.filter((item) => searchFn(item).toLowerCase().includes(lower));
  }, [items, search, searchFn, serverSearch]);

  const setSearch = useCallback(
    (value: string) => {
      if (onSearchChange) onSearchChange(value);
      else setLocalSearch(value);
    },
    [onSearchChange],
  );

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === "Escape") setSearch("");
    },
    [setSearch],
  );

  // Windowing is on when the caller paginates, or when the list is long
  // enough that mounting every row would be wasteful.
  const virtualize = !!onLoadMore || filtered.length > VIRTUALIZE_THRESHOLD;

  const rowHeight = useDynamicRowHeight({ defaultRowHeight: DEFAULT_ROW_HEIGHT });

  const rowProps = useMemo(
    () => ({
      rows: filtered,
      getKey,
      getTitle,
      onSelect,
      truncateTitle,
      renderStatus,
      renderBadges,
      renderMeta,
      renderActions,
    }),
    [filtered, getKey, getTitle, onSelect, truncateTitle, renderStatus, renderBadges, renderMeta, renderActions],
  );

  const rowKey = useCallback(
    (index: number, data: VirtualRowProps<T>) => {
      const item = data.rows[index];
      return item ? getKey(item) : index;
    },
    [getKey],
  );

  const handleRowsRendered = useCallback(
    (visible: { startIndex: number; stopIndex: number }) => {
      if (!onLoadMore || !hasMore || isLoadingMore) return;
      if (visible.stopIndex >= filtered.length - LOAD_MORE_SLACK) onLoadMore();
    },
    [onLoadMore, hasMore, isLoadingMore, filtered.length],
  );

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-full text-content-tertiary text-sm">
        {loadingMessage}
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex items-center justify-center h-full text-error-text text-sm">
        Failed to load
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full">
      <div className="h-[38px] shrink-0 px-3 border-b border-subtle shadow-[0_1px_3px_rgba(0,0,0,0.08)] flex items-center gap-2">
        <div className="relative flex-1">
          <Search className="absolute left-2 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-content-tertiary" />
          <input
            type="text"
            placeholder={searchPlaceholder}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={handleKeyDown}
            className="w-full pl-7 pr-3 py-1 text-[11px] bg-surface-elevated border border-control rounded-md focus:outline-none focus:ring-1 focus:ring-accent/50"
          />
        </div>
        {toolbarActions?.map((action) => {
          const Icon = action.icon;
          return (
            <button
              key={action.label}
              onClick={action.onClick}
              className={cn(
                "flex items-center gap-1 px-2 py-1 text-[10px] font-medium rounded whitespace-nowrap",
                action.variant === "accent"
                  ? "bg-accent text-accent-foreground hover:bg-accent-hover"
                  : "bg-surface-elevated text-content-secondary border border-subtle hover:bg-surface-elevated/80",
              )}
            >
              {Icon && <Icon className="h-2.5 w-2.5" />}
              {action.label}
            </button>
          );
        })}
      </div>

      <div className="flex-1 overflow-hidden">
        {filtered.length === 0 ? (
          <div className="flex items-center justify-center h-32 text-content-tertiary text-xs">
            {search ? emptySearchMessage : emptyMessage}
          </div>
        ) : virtualize ? (
          <List
            className="h-full"
            style={{ height: "100%" }}
            defaultHeight={DEFAULT_VIEWPORT_HEIGHT}
            rowCount={filtered.length}
            rowHeight={rowHeight}
            rowComponent={VirtualRow<T>}
            rowProps={rowProps}
            rowKey={rowKey}
            onRowsRendered={handleRowsRendered}
            overscanCount={6}
          />
        ) : (
          <div className="h-full overflow-y-auto divide-y divide-subtle">
            {filtered.map((item) => (
              <EntityRowBody
                key={getKey(item)}
                item={item}
                getKey={getKey}
                getTitle={getTitle}
                onSelect={onSelect}
                truncateTitle={truncateTitle}
                renderStatus={renderStatus}
                renderBadges={renderBadges}
                renderMeta={renderMeta}
                renderActions={renderActions}
              />
            ))}
          </div>
        )}
      </div>

      {isLoadingMore && (
        <div className="shrink-0 py-1.5 text-center text-[9px] text-content-tertiary border-t border-subtle">
          Loading more…
        </div>
      )}
    </div>
  );
}
