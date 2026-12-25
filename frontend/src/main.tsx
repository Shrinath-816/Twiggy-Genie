/**
 * Application entrypoint: polls backend health during cold starts, loads metadata and session state,
 * preserves ?group=CODE across auth, and switches between Auth, Genie, and Account screens.
 */
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { Utensils } from "lucide-react";
import { api, getToken, setToken, waitForHealth, type MetaResponse, type UserProfile } from "./api";
import { AccountScreen } from "./AccountScreen";
import { AuthScreen } from "./AuthScreen";
import { GenieScreen } from "./GenieScreen";
import { useTheme } from "./theme";
import "./index.css";

/** Capture `?group=CODE` from the initial URL so group links survive signup/login redirects. */
function getInitialGroupCode(): string | null {
  try {
    const code = new URLSearchParams(window.location.search).get("group");
    return code && code.trim() ? code.trim().toUpperCase() : null;
  } catch {
    return null;
  }
}

/**
 * Top-level app shell coordinating startup health polling, session restoration,
 * URL-synced group codes, and screen switching (Auth / Genie / Account).
 *
 * Startup flow: waitForHealth -> fetch public /api/meta -> restore /api/me if a
 * stored Bearer token exists (clearing stale tokens on failure).
 */
function App() {
  const { theme, toggleTheme } = useTheme();
  const [waking, setWaking] = useState(true);
  const [wakeAttempt, setWakeAttempt] = useState(1);
  const [serverError, setServerError] = useState(false);
  const [meta, setMeta] = useState<MetaResponse | null>(null);
  const [user, setUser] = useState<UserProfile | null>(null);
  const [screen, setScreen] = useState<"genie" | "account">("genie");
  const [groupCode, setGroupCode] = useState<string | null>(getInitialGroupCode);

  useEffect(() => {
    let active = true;
    (async () => {
      const ok = await waitForHealth((n) => {
        if (active) setWakeAttempt(n);
      });
      if (!active) return;
      if (!ok) {
        setServerError(true);
        setWaking(false);
        return;
      }
      try {
        const m = await api.meta();
        if (active) setMeta(m);
      } catch {
        // Non-fatal
      }
      if (getToken()) {
        try {
          const me = await api.me();
          if (active) setUser(me);
        } catch {
          setToken(null);
        }
      }
      if (active) setWaking(false);
    })();
    return () => {
      active = false;
    };
  }, []);

  if (waking) {
    return (
      <div className="min-h-screen flex flex-col items-center justify-center p-6 bg-[#faf8f5] dark:bg-stone-950 text-center space-y-4">
        <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-saffron-600 text-white animate-pulse">
          <Utensils className="h-6 w-6" />
        </div>
        <div className="space-y-1">
          <h1 className="text-lg font-bold text-stone-900 dark:text-stone-100">Twiggy Genie</h1>
          <p className="text-sm text-stone-600 dark:text-stone-400">
            {wakeAttempt <= 2
              ? "Connecting to server..."
              : "Waking the free server (up to ~1 min)..."}
          </p>
        </div>
      </div>
    );
  }

  if (serverError) {
    return (
      <div className="min-h-screen flex flex-col items-center justify-center p-6 bg-[#faf8f5] dark:bg-stone-950 text-center space-y-3">
        <h1 className="text-lg font-bold text-stone-900 dark:text-stone-100">Server unreachable</h1>
        <p className="text-sm text-stone-600 dark:text-stone-400 max-w-sm">
          Could not reach the Twiggy Genie backend. Make sure it is running and reload this page.
        </p>
        <button
          onClick={() => window.location.reload()}
          className="rounded-xl bg-saffron-600 px-4 py-2 text-sm font-medium text-white hover:bg-saffron-700 cursor-pointer"
        >
          Retry
        </button>
      </div>
    );
  }

  if (!user) {
    return (
      <AuthScreen
        meta={meta}
        theme={theme}
        onToggleTheme={toggleTheme}
        pendingGroupCode={groupCode}
        onAuthenticated={(u) => {
          setUser(u);
          setScreen("genie");
        }}
      />
    );
  }

  // Best-effort server logout deletes the current token row; always clear local state afterward.
  const handleLogout = async () => {
    try {
      await api.logout();
    } catch {
      // Ignore logout error
    }
    setToken(null);
    setUser(null);
    setScreen("genie");
  };

  if (screen === "account") {
    return (
      <AccountScreen
        user={user}
        meta={meta}
        theme={theme}
        onToggleTheme={toggleTheme}
        onUserUpdated={(updated) => setUser(updated)}
        onBack={() => setScreen("genie")}
        onLogout={handleLogout}
      />
    );
  }

  return (
    <GenieScreen
      user={user}
      meta={meta}
      theme={theme}
      onToggleTheme={toggleTheme}
      initialGroupCode={groupCode}
      onGroupCodeChange={(code) => {
        setGroupCode(code);
        const url = new URL(window.location.href);
        if (code) url.searchParams.set("group", code);
        else url.searchParams.delete("group");
        window.history.replaceState({}, "", url.toString());
      }}
      onOpenAccount={() => setScreen("account")}
      onUserUpdated={(updated) => setUser(updated)}
      onLogout={handleLogout}
    />
  );
}

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
