/**
 * The Explorer pane state that shows one dataset's detail on its rows tab.
 *
 * Every writer that opens a dataset in Explorer (its own list, focus sync, the
 * `open_dataset` action) uses this, so a change to Explorer's state keys or
 * default tab lands in one place.
 */
export function explorerDetailState(objectId: string): Record<string, unknown> {
  return { viewMode: "detail", objectId, tab: "rows" };
}
