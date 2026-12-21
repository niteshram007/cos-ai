"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

/** The conversation now lives on the Command page. */
export default function AskRedirect() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/app/chat");
  }, [router]);
  return null;
}
