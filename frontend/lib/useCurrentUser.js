import { useSyncExternalStore } from "react";

function subscribe(callback) {
  window.addEventListener("storage", callback);
  return () => window.removeEventListener("storage", callback);
}

function getSnapshot() {
  try { return window.localStorage.getItem("user") || ""; } catch { return ""; }
}

function getServerSnapshot() {
  return "";
}

export function useCurrentUser() {
  const serializedUser = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
  if (!serializedUser) return null;
  try { return JSON.parse(serializedUser); } catch { return null; }
}
