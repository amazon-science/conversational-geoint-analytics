"use client";

import { Globe, Wrench, FileText, Database } from "lucide-react";
import { Handle, Position, useNodeId, useReactFlow } from "@xyflow/react";
import type { LineageNode } from "@fangorn/core";

interface NodeExtraData {
    _hasIncoming: boolean;
    _hasOutgoing: boolean;
}

const STATUS_COLORS: Record<string, string> = {
    complete: "bg-accent",
    pending: "bg-warning",
    failed: "bg-error",
    collecting: "bg-info",
};

export function LineageDatasetNode({ data }: { data: LineageNode & NodeExtraData & { _isRoot?: boolean } }) {
    const statusColor = STATUS_COLORS[data.status ?? ""] ?? "bg-content-tertiary";
    const isRoot = (data as any)._isRoot === true;
    const nodeId = useNodeId();
    const { getNode } = useReactFlow();
    const node = nodeId ? getNode(nodeId) : null;
    const sourcePos = (node?.sourcePosition as Position) || Position.Bottom;
    const targetPos = (node?.targetPosition as Position) || Position.Top;

    const borderClass = isRoot
        ? "border-accent ring-2 ring-accent/20"
        : "border-subtle";

    return (
        <div className={`bg-card border rounded-lg px-3 py-2 min-w-[160px] max-w-[220px] shadow-sm ${borderClass}`}>
            <div className="flex items-center gap-1.5 mb-1">
                {data.is_spatial ? (
                    <Globe className="h-3.5 w-3.5 text-info-text flex-shrink-0" />
                ) : data.structure === "unstructured" ? (
                    <FileText className="h-3.5 w-3.5 text-content-secondary flex-shrink-0" />
                ) : (
                    <Database className="h-3.5 w-3.5 text-primary-text flex-shrink-0" />
                )}
                <span className="text-[11px] font-semibold text-content-primary truncate">
                    {data.label}
                </span>
                <span
                    className={`ml-auto h-2 w-2 rounded-full flex-shrink-0 ${statusColor}`}
                />
            </div>
            {data.source && (
                <div className="text-[9px] text-content-tertiary truncate">
                    {data.source}
                </div>
            )}
            {isRoot && (
                <div className="text-[8px] text-primary-text font-medium mt-0.5">
                    ● viewing
                </div>
            )}
            {data._hasIncoming && (
                <Handle type="target" position={targetPos} className="!bg-accent !w-1.5 !h-1.5" />
            )}
            {data._hasOutgoing && (
                <Handle type="source" position={sourcePos} className="!bg-accent !w-1.5 !h-1.5" />
            )}
        </div>
    );
}

export function LineageInvocationNode({ data }: { data: LineageNode & NodeExtraData }) {
    const nodeId = useNodeId();
    const { getNode } = useReactFlow();
    const node = nodeId ? getNode(nodeId) : null;
    const sourcePos = (node?.sourcePosition as Position) || Position.Bottom;
    const targetPos = (node?.targetPosition as Position) || Position.Top;
    const shortTool = data.tool_name?.split(".").pop();
    // A failed call is recorded too, and it reaches this graph whenever it read a
    // dataset — so it must not render as if it had succeeded.
    const statusColor = data.status && data.status !== "complete"
        ? STATUS_COLORS[data.status] ?? "bg-content-tertiary"
        : null;

    return (
        <div className="bg-info/5 border border-info/30 rounded-full px-4 py-1.5 min-w-[120px] max-w-[200px]">
            <div className="flex items-center justify-center gap-1.5">
                <Wrench className="h-3 w-3 text-info-text flex-shrink-0" />
                <span className="text-[10px] font-medium text-info-text truncate">
                    {data.label ?? shortTool ?? "Tool Call"}
                </span>
                {statusColor && (
                    <span
                        title={data.status ?? undefined}
                        className={`h-2 w-2 rounded-full flex-shrink-0 ${statusColor}`}
                    />
                )}
            </div>
            {data.server_id && (
                <div className="text-[8px] text-info-text text-center truncate mt-0.5">
                    {data.server_id}
                </div>
            )}
            {data._hasIncoming && (
                <Handle type="target" position={targetPos} className="!bg-info !w-1.5 !h-1.5" />
            )}
            {data._hasOutgoing && (
                <Handle type="source" position={sourcePos} className="!bg-info !w-1.5 !h-1.5" />
            )}
        </div>
    );
}
