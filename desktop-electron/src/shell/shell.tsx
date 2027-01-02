import { useEffect } from "react";
import { Outlet, useLocation } from "react-router-dom";
import { ToastViewport } from "../components/toast";
import { MergeNotifier } from "../features/publish-kit/merge-notifier";
import { LargeMergeNotifier } from "../features/progress/large-merge-notifier";
import { Footer } from "./footer";
import { NavigationGuardProvider } from "./navigation-guard";
import { Sidebar } from "./sidebar";
import { TitleBar } from "./titlebar";

function ShellFrame() {
  const { pathname } = useLocation();

  // The Vizzy editor is a native view above the DOM. Hide it the moment the
  // shell leaves both editor surfaces; each page's own attach re-shows it.
  useEffect(() => {
    const keepsEditor =
      pathname.startsWith("/vizzy") || pathname.startsWith("/ai-studio");
    if (!keepsEditor) {
      void window.camxora?.vizzy?.setVisible(false);
    }
  }, [pathname]);

  return (
    <div className="flex h-full flex-col bg-bg">
      <TitleBar />
      <div className="flex min-h-0 flex-1">
        <Sidebar />
        <main className="min-w-0 flex-1 overflow-y-auto">
          <Outlet />
        </main>
      </div>
      <Footer />
      <ToastViewport />
      <MergeNotifier />
      <LargeMergeNotifier />
    </div>
  );
}

export function Shell() {
  return (
    <NavigationGuardProvider>
      <ShellFrame />
    </NavigationGuardProvider>
  );
}
