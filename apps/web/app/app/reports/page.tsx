import { redirect } from "next/navigation";

// Reports were retired: what they summarised is followed on the Commitments page. Old links and
// "report" notifications (/app/reports?id=...) land there instead of on a missing page.
export default function ReportsPage(): never {
  redirect("/app/commitments");
}
