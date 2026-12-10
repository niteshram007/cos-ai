"use client";

// Release manifest shared with the desktop auto-updater (docs/PLATFORM_PLAN.md §6).
export type OsKey = "macos" | "windows" | "linux" | "android";

export type PlatformRelease = {
  url: string;
  label?: string;
  size?: string;
  signature?: string;
  /** Android: the APK's own version and SHA-256 (the desktop apps share the release version). */
  version?: string;
  sha256?: string;
  alternates?: { label: string; url: string }[];
};

export type ReleaseManifest = {
  version: string;
  notes?: string;
  released_at?: string;
  platforms: Partial<Record<OsKey, PlatformRelease | null>>;
};

export const OS_LABELS: Record<OsKey, string> = {
  macos: "macOS",
  windows: "Windows",
  linux: "Linux",
  android: "Android",
};
export const OS_FORMATS: Record<OsKey, string> = {
  macos: ".dmg · Apple silicon and Intel builds",
  windows: ".exe / .msi · Windows 10 and 11",
  linux: "AppImage · .deb · .rpm",
  android: ".apk · Android 8 and newer",
};

export function detectOs(): OsKey | null {
  if (typeof navigator === "undefined") return null;
  const nav = navigator as Navigator & { userAgentData?: { platform?: string } };
  const p = `${nav.userAgentData?.platform ?? ""} ${navigator.userAgent}`.toLowerCase();
  if (p.includes("android")) return "android";
  if (/iphone|ipad|ipod/.test(p)) return null; // no iOS app yet
  if (p.includes("mac")) return "macos";
  if (p.includes("win")) return "windows";
  if (p.includes("linux") || p.includes("x11")) return "linux";
  return null;
}

export async function fetchManifest(): Promise<ReleaseManifest | null> {
  try {
    const res = await fetch("/releases/latest.json", { cache: "no-store" });
    if (!res.ok) return null;
    return (await res.json()) as ReleaseManifest;
  } catch {
    return null;
  }
}
