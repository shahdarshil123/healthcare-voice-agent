// Who is signed in, shared with every page through React "context" (a value any component can read).

import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, refreshSession, setAccessToken, whenSignedOut } from "./api";
import type { Role, TokenResponse, User } from "./types";

type Status = "loading" | "signed_in" | "signed_out";

export interface RegisterForm {
  email: string;
  password: string;
  patient_id: string;
  date_of_birth: string;
}

interface Auth {
  status: Status;
  user: User | null;
  login: (email: string, password: string) => Promise<User>;
  register: (form: RegisterForm) => Promise<User>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<Auth | null>(null);

/** The first page after signing in, for each role. */
export const HOME: Record<Role, string> = { patient: "/portal", staff: "/staff", admin: "/staff" };

export function AuthProvider({ children }: { children: ReactNode }) {
  const queries = useQueryClient();
  const [user, setUser] = useState<User | null>(null);
  const [status, setStatus] = useState<Status>("loading");

  const signedIn = useCallback((tokens: TokenResponse) => {
    setAccessToken(tokens.access_token);
    setUser(tokens.user);
    setStatus("signed_in");
    return tokens.user;
  }, []);

  const signedOut = useCallback(() => {
    setAccessToken(null);
    setUser(null);
    setStatus("signed_out");
    queries.clear(); // forget the previous person's data
  }, [queries]);

  // On page load: still signed in from before? The refresh cookie says so (or not).
  useEffect(() => {
    whenSignedOut(signedOut);
    refreshSession().then((tokens) => (tokens ? signedIn(tokens) : signedOut()));
  }, [signedIn, signedOut]);

  const value = useMemo<Auth>(
    () => ({
      status,
      user,
      login: async (email, password) => signedIn(await api.post<TokenResponse>("/api/auth/login", { email, password })),
      register: async (form) => signedIn(await api.post<TokenResponse>("/api/auth/register", form)),
      logout: async () => {
        try {
          await api.post("/api/auth/logout");
        } finally {
          signedOut();
        }
      },
    }),
    [status, user, signedIn, signedOut],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): Auth {
  const auth = useContext(AuthContext);
  if (!auth) throw new Error("useAuth must be used inside <AuthProvider>");
  return auth;
}
