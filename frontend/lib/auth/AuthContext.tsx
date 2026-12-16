"use client";

import React, { createContext, useContext, useEffect, useState, useCallback, useRef } from "react";
import type {
  AuthResponse,
  AuthUser,
  LoginPayload,
  RegisterPayload,
  ResendVerificationPayload,
  ResendVerificationResponse,
  VerifyEmailPayload,
  VerifyEmailResponse,
} from "@/types/auth";
import { apiClient } from "@/lib/api/client";
import { clearAllSessionCaches } from "./session-cleanup";

interface AuthContextType {
  user: AuthUser | null;
  isLoading: boolean;
  isAuthenticated: boolean;
  requiresVerification: boolean;
  verificationEmailSent: boolean;
  verificationCooldownSeconds: number;
  login: (payload: LoginPayload) => Promise<AuthResponse>;
  register: (payload: RegisterPayload) => Promise<AuthResponse>;
  verifyEmail: (payload: VerifyEmailPayload) => Promise<VerifyEmailResponse>;
  resendVerification: (
    payload?: ResendVerificationPayload
  ) => Promise<ResendVerificationResponse>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [verificationEmailSent, setVerificationEmailSent] = useState<boolean>(true);
  const [verificationCooldownSeconds, setVerificationCooldownSeconds] = useState<number>(0);
  const isMountedRef = useRef<boolean>(true);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  const refreshUser = useCallback(async () => {
    try {
      const currentUser = await apiClient.getCurrentUser();
      if (isMountedRef.current) {
        setUser(currentUser);
      }
    } catch {
      // 401 or network failure indicates unauthenticated session
      clearAllSessionCaches(apiClient);
      if (isMountedRef.current) {
        setUser(null);
      }
    } finally {
      if (isMountedRef.current) {
        setIsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    let isMounted = true;

    void Promise.resolve().then(() => {
      if (isMounted) {
        void refreshUser();
      }
    });

    return () => {
      isMounted = false;
    };
  }, [refreshUser]);

  const login = async (payload: LoginPayload): Promise<AuthResponse> => {
    setIsLoading(true);
    try {
      const res = await apiClient.login(payload);
      setUser(res.user);
      setVerificationEmailSent(res.verification_email_sent ?? true);
      setVerificationCooldownSeconds(res.cooldown_seconds ?? 0);
      return res;
    } finally {
      setIsLoading(false);
    }
  };

  const register = async (payload: RegisterPayload): Promise<AuthResponse> => {
    setIsLoading(true);
    try {
      const res = await apiClient.register(payload);
      setUser(res.user);
      setVerificationEmailSent(res.verification_email_sent ?? true);
      setVerificationCooldownSeconds(res.cooldown_seconds ?? 0);
      return res;
    } finally {
      setIsLoading(false);
    }
  };

  const verifyEmail = async (payload: VerifyEmailPayload): Promise<VerifyEmailResponse> => {
    const res = await apiClient.verifyEmail(payload);
    if (res.verified && !res.requires_login && res.user) {
      setUser(res.user);
      setVerificationCooldownSeconds(0);
      setVerificationEmailSent(true);
    }
    return res;
  };

  const resendVerification = async (
    payload?: ResendVerificationPayload
  ): Promise<ResendVerificationResponse> => {
    const res = await apiClient.resendVerification(payload);
    setVerificationEmailSent(true);
    setVerificationCooldownSeconds(res.cooldown_seconds ?? 60);
    return res;
  };

  const logout = async () => {
    setIsLoading(true);
    clearAllSessionCaches(apiClient);
    try {
      await apiClient.logout();
    } catch {
      // Even if network fails, clear local user state
    } finally {
      clearAllSessionCaches(apiClient);
      setUser(null);
      setVerificationCooldownSeconds(0);
      setVerificationEmailSent(true);
      setIsLoading(false);
    }
  };

  return (
    <AuthContext.Provider
      value={{
        user,
        isLoading,
        isAuthenticated: Boolean(user && user.verified),
        requiresVerification: Boolean(user && !user.verified),
        verificationEmailSent,
        verificationCooldownSeconds,
        login,
        register,
        verifyEmail,
        resendVerification,
        logout,
        refreshUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextType {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
}
