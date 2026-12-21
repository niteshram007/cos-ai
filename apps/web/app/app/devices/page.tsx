"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

/** The Devices page was removed on 2026-12-21 (the app is used on the web). Old links land on
 *  Today; administrators still see and revoke devices in the admin console (Security). */
export default function DevicesRemoved() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/app");
  }, [router]);
  return null;
}
