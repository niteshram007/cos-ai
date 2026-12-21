import { redirect } from "next/navigation";

/** Downloads are hidden for now (2026-12-21): Chief of Staff is used on the web. The previous
 *  download page is in git history (before this change); desktop release files and the desktop
 *  app's own updates are unaffected. */
export default function DownloadHidden() {
  redirect("/");
}
