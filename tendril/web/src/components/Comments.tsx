import type { Actor, Comment } from "../api";
import { fullTime, timeAgo, useNow } from "../format";
import { Muted, Prose } from "./ui";

export function Comments({ comments }: { comments: Comment[] }) {
  const now = useNow();
  if (comments.length === 0) return <Muted>No comments yet.</Muted>;
  return (
    <ol className="space-y-5">
      {comments.map((comment) => (
        <li key={comment.id}>
          <div className="flex items-baseline gap-2 text-xs">
            <ActorName actor={comment.actor} />
            <time dateTime={comment.at} title={fullTime(comment.at)} className="text-muted">
              {timeAgo(comment.at, now)}
            </time>
          </div>
          <div className="mt-1">
            <Prose text={comment.body} />
          </div>
        </li>
      ))}
    </ol>
  );
}

export function ActorName({ actor }: { actor: Actor }) {
  if (actor === "operator") return <span className="font-semibold">You</span>;
  if (actor === "tendril") return <span className="font-semibold">Tendril</span>;
  return <span className="font-mono font-semibold">{actor.slice("agent:".length)}</span>;
}
