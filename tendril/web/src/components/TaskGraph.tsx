import dagre, { type EdgeLabel, type GraphLabel, type NodeLabel } from "@dagrejs/dagre";
import {
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useNavigate } from "@tanstack/react-router";
import { useMemo } from "react";
import type { Task } from "../api";
import { TASK_STATE_COLORS } from "../states";
import { TaskStateBadge } from "./StateBadge";

type TaskNode = Node<{ task: Task }, "task">;

const NODE_WIDTH = 256;
const NODE_HEIGHT = 80;
const MIN_HEIGHT = 160;
const MAX_HEIGHT = 520;

const nodeTypes = { task: TaskNodeView };

function layout(tasks: Task[]): { nodes: TaskNode[]; edges: Edge[]; height: number } {
  const graph = new dagre.graphlib.Graph<GraphLabel, NodeLabel, EdgeLabel>();
  graph.setGraph({ rankdir: "LR", nodesep: 20, ranksep: 64, marginx: 16, marginy: 16 });
  graph.setDefaultEdgeLabel(() => ({}));
  for (const task of tasks) graph.setNode(task.id, { width: NODE_WIDTH, height: NODE_HEIGHT });
  const edges: Edge[] = tasks.flatMap((task) =>
    task.blocked_by.map((blocker) => ({ id: `${blocker}->${task.id}`, source: blocker, target: task.id })),
  );
  for (const edge of edges) graph.setEdge(edge.source, edge.target);
  dagre.layout(graph);

  const nodes = tasks.map((task): TaskNode => {
    const { x = 0, y = 0 } = graph.node(task.id);
    return {
      id: task.id,
      type: "task",
      position: { x: x - NODE_WIDTH / 2, y: y - NODE_HEIGHT / 2 },
      data: { task },
    };
  });
  const height = Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, (graph.graph().height ?? 0) + 32));
  return { nodes, edges, height };
}

export default function TaskGraph({ tasks }: { tasks: Task[] }) {
  const navigate = useNavigate();
  const { nodes, edges, height } = useMemo(() => layout(tasks), [tasks]);
  // Remount when the set of tasks changes, so the view fits the new graph.
  const shape = tasks.map((task) => task.id).join(",");
  return (
    <div className="rounded-lg border border-line bg-surface" style={{ height }}>
      <ReactFlow<TaskNode>
        key={shape}
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        onNodeClick={(_, node) => navigate({ to: "/tasks/$id", params: { id: node.data.task.id } })}
        defaultEdgeOptions={{ type: "smoothstep", markerEnd: { type: MarkerType.ArrowClosed, width: 18, height: 18 } }}
        fitView
        fitViewOptions={{ padding: 0.1, maxZoom: 1 }}
        minZoom={0.3}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        zoomOnScroll={false}
        zoomOnDoubleClick={false}
        preventScrolling={false}
      />
    </div>
  );
}

function TaskNodeView({ data: { task } }: NodeProps<TaskNode>) {
  return (
    <div
      className="flex flex-col justify-center gap-1 rounded-md border border-line bg-raised py-2 pr-3 pl-3 shadow-sm transition-shadow hover:shadow-md"
      style={{
        width: NODE_WIDTH,
        height: NODE_HEIGHT,
        borderLeft: `3px solid ${TASK_STATE_COLORS[task.state.kind]}`,
      }}
    >
      <Handle type="target" position={Position.Left} isConnectable={false} style={{ opacity: 0 }} />
      <div className="flex items-center justify-between gap-2">
        <span className="font-mono text-xs text-muted">{task.id}</span>
        <TaskStateBadge kind={task.state.kind} />
      </div>
      <div className="line-clamp-2 leading-snug font-medium" title={task.title}>
        {task.title}
      </div>
      <Handle type="source" position={Position.Right} isConnectable={false} style={{ opacity: 0 }} />
    </div>
  );
}
