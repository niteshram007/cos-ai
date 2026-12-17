import { redirect } from "next/navigation";

// Shared meeting notes moved under Meetings; old links (and older notifications) still open them.
export default async function SharedReportPage({ params }: { params: Promise<{ id: string }> }): Promise<never> {
  const { id } = await params;
  redirect(`/app/meetings/shared/${encodeURIComponent(id)}`);
}
