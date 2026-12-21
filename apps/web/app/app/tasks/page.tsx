"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

/** Tasks come from chats and live in the task bar; /app/tasks/[id] keeps the details. */
export default function TasksRedirect() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/app/chat");
  }, [router]);
  return null;
}
