import { redirect } from "next/navigation";

// "Shared with me" is part of the Meetings calendar now: meetings colleagues shared appear there,
// marked "Shared by ...". Old links and bookmarks land on the calendar.
export default function SharedPage(): never {
  redirect("/app/meetings");
}
