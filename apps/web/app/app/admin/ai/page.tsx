"use client";

import { ErrorBox } from "@cos/ui";
import { useMe } from "@/components/Authed";
import { AiEndpointsAdmin } from "@/components/admin/AiEndpoints";

export default function AiModelsPage() {
  const me = useMe();
  if (me.role !== "admin") return <ErrorBox>Only administrators can open this page.</ErrorBox>;
  return <AiEndpointsAdmin />;
}
