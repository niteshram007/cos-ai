"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

/** Today is the start page at /app since 2026-12-21; old links to /app/today land there. */
export default function TodayMoved() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/app");
  }, [router]);
  return null;
}
