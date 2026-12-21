import "./index.css";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { startLiveFeed } from "./live";
import { ApiError } from "./queries";
import { router } from "./router";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // The live feed invalidates whatever changes, so cached data is never
      // stale until an event says so.
      staleTime: Infinity,
      retry: (failures, error) => !(error instanceof ApiError && error.status < 500) && failures < 2,
    },
  },
});

startLiveFeed(queryClient);

const root = document.getElementById("root");
if (!root) throw new Error("index.html has no #root element");
createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
