"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

/** Approvals are answered inline: in the chat that asked, or from the task bar. */
export default function ApprovalsRedirect() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/app/chat");
  }, [router]);
  return null;
}
