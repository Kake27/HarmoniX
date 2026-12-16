export function isLocalAuth(): boolean {
  const mode = import.meta.env.VITE_AUTH_MODE;
  return mode === "local" || (
    mode === "auto" &&
    !import.meta.env.VITE_SUPABASE_URL?.trim() &&
    !import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY?.trim()
  );
}
