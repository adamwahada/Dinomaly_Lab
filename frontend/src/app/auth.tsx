import { createContext, type ReactNode, useCallback, useContext, useEffect, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";

import { api, setPasswordChangeRequiredHandler } from "../api/client";
import type { User } from "../api/types";

interface AuthState {
  user: User | null;
  loading: boolean;
  signedOut: boolean;
  setUser: (user: User | null) => void;
  /** Ask the server again who this is (e.g. after a 403 PASSWORD_CHANGE_REQUIRED). */
  refreshUser: () => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthState>({
  user: null, loading: true, signedOut: false, setUser: () => {}, refreshUser: async () => {}, signOut: async () => {},
});

export function useAuth(): AuthState {
  return useContext(AuthContext);
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setCurrentUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [signedOut, setSignedOut] = useState(false);
  const setUser = useCallback((next: User | null) => {
    setCurrentUser(next);
    if (next) setSignedOut(false);
  }, []);
  const navigate = useNavigate();
  const location = useLocation();
  const onLogin = location.pathname === "/login";

  useEffect(() => {
    if (onLogin || user) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    api<{ user: User }>("/api/auth/me")
      .then(({ user: current }) => { if (!cancelled) setUser(current); })
      .catch(() => { if (!cancelled) setUser(null); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [onLogin, user, setUser]);

  const refreshUser = useCallback(async () => {
    try {
      const { user: current } = await api<{ user: User }>("/api/auth/me");
      setUser(current);
    } catch {
      // A 401 already sent the browser to the sign-in page.
    }
  }, [setUser]);

  useEffect(() => {
    setPasswordChangeRequiredHandler(() => { void refreshUser(); });
  }, [refreshUser]);

  const signOut = useCallback(async () => {
    try {
      await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
    } finally {
      setSignedOut(true);
      setCurrentUser(null);
      navigate("/login", { replace: true });
    }
  }, [navigate]);

  return (
    <AuthContext.Provider value={{ user, loading, signedOut, setUser, refreshUser, signOut }}>
      {children}
    </AuthContext.Provider>
  );
}

/** Pages that need a signed-in user; others are sent to /login?next=<this page>. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { user, loading, signedOut } = useAuth();
  const location = useLocation();
  if (loading) return null;
  if (!user) {
    // After "Sign out" go to plain /login, like the original dashboard.
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={signedOut ? "/login" : `/login?next=${next}`} replace />;
  }
  return <>{children}</>;
}

/** Administrator pages: anybody else is sent to the first page (no "access denied" page). */
export function RequireAdmin({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  if (!user?.isAdmin) return <Navigate to="/" replace />;
  return <>{children}</>;
}
