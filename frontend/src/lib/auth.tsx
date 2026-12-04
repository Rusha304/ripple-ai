import { useQuery, useQueryClient } from "@tanstack/react-query"
import { createContext, type ReactNode, useCallback, useContext, useMemo } from "react"
import { ApiError, api } from "./api"
import type { User } from "./types"

interface AuthState {
  user: User | null
  loading: boolean
  can: (permission: string) => boolean
  signIn: (username: string, password: string) => Promise<User>
  signOut: () => Promise<void>
}

const Ctx = createContext<AuthState | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient()
  const me = useQuery({
    queryKey: ["me"],
    queryFn: async () => {
      try {
        return await api.get<User>("/auth/me")
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return null
        throw e
      }
    },
    staleTime: 60_000,
    retry: false,
  })

  const signIn = useCallback(
    async (username: string, password: string) => {
      const res = await api.post<{ user: User }>("/auth/login", { username, password })
      qc.setQueryData(["me"], res.user)
      return res.user
    },
    [qc],
  )

  const signOut = useCallback(async () => {
    try {
      await api.post("/auth/logout")
    } finally {
      // set the session to empty first so mounted observers see it, then drop everything else
      qc.setQueryData(["me"], null)
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" })
    }
  }, [qc])

  const value = useMemo<AuthState>(() => {
    const user = me.data ?? null
    return {
      user,
      loading: me.isLoading,
      can: (p: string) => !!user && user.permissions.includes(p),
      signIn,
      signOut,
    }
  }, [me.data, me.isLoading, signIn, signOut])

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useAuth(): AuthState {
  const v = useContext(Ctx)
  if (!v) throw new Error("useAuth must be used inside AuthProvider")
  return v
}
