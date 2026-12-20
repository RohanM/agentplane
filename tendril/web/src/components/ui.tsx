import { useEffect, useId, type ReactNode } from "react";
import { ApiError } from "../queries";

export function useTitle(title: string | undefined) {
  useEffect(() => {
    document.title = title ? `${title} · Tendril` : "Tendril";
  }, [title]);
}

export function Section({
  title,
  count,
  children,
}: {
  title: string;
  count?: number;
  children: ReactNode;
}) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="mt-8 first:mt-0">
      <h2 id={id} className="mb-3 flex items-baseline gap-2 text-xs font-semibold tracking-wide text-muted uppercase">
        {title}
        {count !== undefined && <span className="font-normal tabular-nums">{count}</span>}
      </h2>
      {children}
    </section>
  );
}

/** Text an agent or the operator wrote, shown as plain text. */
export function Prose({ text, empty }: { text: string; empty?: string }) {
  if (text.trim() === "") return <Muted>{empty ?? "Nothing yet."}</Muted>;
  return <p className="leading-relaxed break-words whitespace-pre-wrap">{text}</p>;
}

export function Muted({ children }: { children: ReactNode }) {
  return <p className="text-muted">{children}</p>;
}

export function Code({ children }: { children: ReactNode }) {
  return (
    <code className="rounded bg-surface px-1 py-0.5 font-mono text-[0.92em] break-all">
      {children}
    </code>
  );
}

export function Pending({ error }: { error: Error | null }) {
  if (!error) return <Muted>Loading…</Muted>;
  const notFound = error instanceof ApiError && error.status === 404;
  return (
    <div className="rounded-lg border border-line bg-surface px-4 py-3">
      <p className="font-medium">{notFound ? "Not found" : "Could not load this page"}</p>
      <p className="mt-1 text-muted">{error.message}</p>
    </div>
  );
}
