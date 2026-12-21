import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { InboxItem, TaskStateKind } from "../api";
import { TaskActions } from "../components/Actions";
import { StateDetails } from "../components/StateDetails";
import { Pending, Section, useTitle } from "../components/ui";
import { fullTime, timeAgo, useNow } from "../format";
import { inboxQuery } from "../queries";

const GROUPS: { title: string; kind: TaskStateKind }[] = [
  { title: "Questions", kind: "Waiting" },
  { title: "Review", kind: "Review" },
  { title: "Failed", kind: "Failed" },
];

export function InboxPage() {
  useTitle("Inbox");
  const { data: items, error } = useQuery(inboxQuery);
  return (
    <>
      <h1 className="mb-6 text-xl font-semibold">Inbox</h1>
      {!items ? (
        <Pending error={error} />
      ) : items.length === 0 ? (
        <div className="rounded-lg border border-dashed border-line px-6 py-12 text-center">
          <p className="font-medium">Nothing needs you right now.</p>
          <p className="mt-1 text-muted">Questions for you, work to review, and failed tasks show up here.</p>
        </div>
      ) : (
        GROUPS.map(({ title, kind }) => {
          const group = items.filter((item) => item.state.kind === kind);
          return (
            group.length > 0 && (
              <Section key={kind} title={title} count={group.length}>
                <ul className="divide-y divide-line rounded-lg border border-line">
                  {group.map((item) => (
                    <Row key={item.id} item={item} />
                  ))}
                </ul>
              </Section>
            )
          );
        })
      )}
    </>
  );
}

function Row({ item }: { item: InboxItem }) {
  const now = useNow();
  return (
    <li className="flex gap-4 px-4 py-3">
      <span className="w-12 shrink-0 pt-px font-mono text-xs leading-5 text-muted">{item.id}</span>
      <div className="min-w-0 flex-1">
        <Link to="/tasks/$id" params={{ id: item.id }} className="font-medium hover:text-accent">
          {item.title}
        </Link>
        <div className="mt-1">
          <StateDetails state={item.state} />
        </div>
        <div className="mt-3">
          <TaskActions task={item} />
        </div>
      </div>
      <div className="w-60 shrink-0 text-right text-xs leading-5 text-muted">
        <Link
          to="/goals/$id"
          params={{ id: item.goal }}
          title={item.goal_title}
          className="block truncate hover:text-accent"
        >
          {item.goal_title}
        </Link>
        <time dateTime={item.changed_at} title={fullTime(item.changed_at)}>
          {timeAgo(item.changed_at, now)}
        </time>
      </div>
    </li>
  );
}
