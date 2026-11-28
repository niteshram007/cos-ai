import { Authed } from "@/components/Authed";

// Every /app page is signed-in only and shares one shell (nav, bell, live events).
export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  return <Authed>{children}</Authed>;
}
