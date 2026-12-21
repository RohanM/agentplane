import { Link, Outlet } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useLiveState, type LiveState } from "../live";
import { TASK_STATE_COLORS } from "../states";
import { Dot } from "./StateBadge";

export function Layout() {
  return (
    <div className="min-h-dvh">
      <header className="sticky top-0 z-10 border-b border-line bg-canvas/90 backdrop-blur">
        <div className="mx-auto flex h-12 max-w-6xl items-center gap-6 px-6">
          <Link to="/" className="flex items-center gap-2 font-semibold">
            <img src="/favicon.svg" alt="" className="size-5" />
            Tendril
          </Link>
          <nav className="flex gap-1">
            <NavLink to="/" exact>
              Inbox
            </NavLink>
            <NavLink to="/goals">Goals</NavLink>
          </nav>
          <LiveIndicator />
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-6 py-8">
        <Outlet />
      </main>
    </div>
  );
}

function NavLink({ to, exact = false, children }: { to: "/" | "/goals"; exact?: boolean; children: ReactNode }) {
  return (
    <Link
      to={to}
      activeOptions={{ exact }}
      className="rounded-md px-2.5 py-1 text-muted transition-colors hover:bg-surface hover:text-ink"
      activeProps={{ className: "bg-surface !text-ink" }}
    >
      {children}
    </Link>
  );
}

const LIVE_LOOK: Record<LiveState, { label: string; color: string }> = {
  connecting: { label: "Connecting", color: TASK_STATE_COLORS.Open },
  live: { label: "Live", color: TASK_STATE_COLORS.Done },
  reconnecting: { label: "Reconnecting", color: TASK_STATE_COLORS.Waiting },
};

function LiveIndicator() {
  const { label, color } = LIVE_LOOK[useLiveState()];
  return (
    <span className="ml-auto flex items-center gap-2 text-xs text-muted">
      <Dot color={color} />
      <span role="status">{label}</span>
    </span>
  );
}

export function NotFound() {
  return (
    <div className="rounded-lg border border-line bg-surface px-4 py-3">
      <p className="font-medium">Not found</p>
      <p className="mt-1 text-muted">
        Nothing lives at this address. <Link to="/" className="text-accent hover:underline">Go to the inbox</Link>.
      </p>
    </div>
  );
}
