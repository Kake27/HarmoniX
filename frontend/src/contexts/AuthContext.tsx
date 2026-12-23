import { createContext, useContext, useEffect, useState, useCallback, type ReactNode } from "react";
import type { Session, User } from "@supabase/supabase-js";

import { isLocalAuth } from "../lib/authMode";
import { supabase } from "../lib/supabase";
import { api } from "../services/api";

type AuthUser = Pick<User, "id" | "email" | "user_metadata">;

interface AuthContextValue {
  session: Session | null;
  user: AuthUser | null;
  loading: boolean;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const localAuth = isLocalAuth();
  const [session, setSession] = useState<Session | null>(null);
  const [localUser, setLocalUser] = useState<AuthUser | null>(null);
  const [localError, setLocalError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;

    if (localAuth) {
      void api.getMyProfile()
        .then((profile) => {
          if (active) {
            setLocalUser({
              id: profile.id,
              email: profile.email,
              user_metadata: { name: profile.name },
            });
          }
        })
        .catch((error: unknown) => {
          if (active) {
            setLocalError(error instanceof Error ? error.message : "Request failed.");
          }
        })
        .finally(() => {
          if (active) setLoading(false);
        });

      return () => {
        active = false;
      };
    }

    // Subscribe first so auth changes are observed during initialization.
    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((_event, newSession) => {
      if (active) {
        setSession(newSession);
        setLoading(false);
      }
    });

    // Restore any previously persisted session.
    supabase.auth
      .getSession()
      .then(({ data, error }) => {
        if (!active) return;

        if (error) {
          console.error("Could not restore Supabase session:", error.message);
          setSession(null);
        } else {
          setSession(data.session);
        }

        setLoading(false);
      })
      .catch((error: unknown) => {
        if (!active) return;

        console.error("Session initialization failed:", error);
        setSession(null);
        setLoading(false);
      });

    return () => {
      active = false;
      subscription.unsubscribe();
    };
  }, [localAuth]);

  const signOut = useCallback(async () => {
    if (localAuth) return;
    const { error } = await supabase.auth.signOut();

    if (error) {
        throw error;
    }
  }, [localAuth]);

  if (localError) {
    return (
      <main className="grid min-h-screen place-content-center gap-4 bg-canvas p-6 text-center text-ink">
        <p role="alert">Could not open your local library. {localError}</p>
        <button type="button" className="text-accent" onClick={() => window.location.reload()}>
          Reload
        </button>
      </main>
    );
  }

  return (
    <AuthContext.Provider
      value={{
        session,
        // Existing non-college accounts can sign in, including sessions issued
        // before policy installation. The API validates the trusted exemption.
        user: localAuth ? localUser : session?.user ?? null,
        loading,
        signOut,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const context = useContext(AuthContext);

  if (!context) {
    throw new Error("useAuth must be used inside AuthProvider");
  }

  return context;
}
