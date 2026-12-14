// Small stroke icon set (24px grid, currentColor) for navigation and controls.
type P = { className?: string };
const base = (path: React.ReactNode, { className = "h-[18px] w-[18px]" }: P) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className={className}>
    {path}
  </svg>
);

export const IconCommand = (p: P) => base(<><circle cx="12" cy="12" r="3.2" /><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M5.3 18.7l2.1-2.1M16.6 7.4l2.1-2.1" /></>, p);
export const IconTasks = (p: P) => base(<><path d="M9 6h11M9 12h11M9 18h11" /><path d="m3.5 6 1.5 1.5L7.5 5M3.5 12l1.5 1.5L7.5 11M3.5 18l1.5 1.5L7.5 17" /></>, p);
export const IconDevices = (p: P) => base(<><rect x="2.5" y="4" width="15" height="11" rx="2" /><path d="M6.5 19h7M10 15v4" /><rect x="17.5" y="9" width="4" height="10" rx="1.2" /></>, p);
export const IconMind = (p: P) => base(<><circle cx="12" cy="12" r="3" /><path d="M12 3.5a8.5 8.5 0 1 0 8.5 8.5" /><path d="M12 7a5 5 0 1 0 5 5" /><path d="M19 3.5v3M17.5 5h3" /></>, p);
export const IconMemory = (p: P) => base(<><path d="M9.5 3.5a3 3 0 0 0-3 3 3 3 0 0 0-2 5.2A3.2 3.2 0 0 0 7 17a3 3 0 0 0 5 2.2V5.5a2.5 2.5 0 0 0-2.5-2Z" /><path d="M14.5 3.5a3 3 0 0 1 3 3 3 3 0 0 1 2 5.2A3.2 3.2 0 0 1 17 17a3 3 0 0 1-5 2.2" /></>, p);
export const IconApprovals = (p: P) => base(<><path d="M12 3 4.5 6v5.5c0 4.4 3.1 8.2 7.5 9.5 4.4-1.3 7.5-5.1 7.5-9.5V6L12 3Z" /><path d="m8.8 12 2.2 2.2 4.4-4.4" /></>, p);
export const IconToday = (p: P) => base(<><rect x="3.5" y="5" width="17" height="15.5" rx="2.5" /><path d="M3.5 10h17M8 3v4M16 3v4" /></>, p);
export const IconMeetings = (p: P) => base(<><rect x="2.5" y="6" width="13" height="12" rx="2.5" /><path d="m15.5 10.5 6-3.5v10l-6-3.5" /></>, p);
export const IconCommitments = (p: P) => base(<><path d="M5 4.5h14v15l-7-4-7 4Z" /></>, p);
export const IconSettings = (p: P) => base(<><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z" /></>, p);
export const IconAdmin = (p: P) => base(<><circle cx="9" cy="8" r="3.5" /><path d="M2.5 20c.6-3.6 3.3-5.5 6.5-5.5s5.9 1.9 6.5 5.5" /><path d="M17 4.5a3.5 3.5 0 0 1 0 7M18.5 14.8c1.8.7 2.8 2.4 3 5.2" /></>, p);
export const IconMic = (p: P) => base(<><rect x="9" y="2.5" width="6" height="12" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3.5" /></>, p);
export const IconSpeaker = (p: P) => base(<><path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z" /><path d="M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11" /></>, p);
export const IconSpeakerOff = (p: P) => base(<><path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z" /><path d="m16 9.5 5 5M21 9.5l-5 5" /></>, p);
export const IconSend = (p: P) => base(<><path d="M5 12 3.5 4.5 21 12 3.5 19.5Z" /><path d="M5 12h7" /></>, p);
export const IconPlus = (p: P) => base(<path d="M12 5v14M5 12h14" />, p);
export const IconSpark = (p: P) => base(<path d="M12 3.5 13.8 9l5.7 1.9-5.7 1.9L12 18.5l-1.8-5.7L4.5 10.9 10.2 9z" />, p);
export const IconPin = (p: P) => base(<><path d="M9 3.5h6l-1 6 3.5 3v1.5h-11V12.5l3.5-3z" /><path d="M12 15v5.5" /></>, p);
export const IconTrash = (p: P) => base(<><path d="M4 7h16M9.5 7V4.5h5V7M6.5 7l1 13h9l1-13" /></>, p);
export const IconStop = (p: P) => base(<rect x="6" y="6" width="12" height="12" rx="2" />, p);
export const IconLibrary = (p: P) => base(<><path d="M6 3.5h8l4 4V20a.5.5 0 0 1-.5.5h-11A.5.5 0 0 1 6 20z" /><path d="M14 3.5V8h4M9 12.5h6M9 16h6" /></>, p);
export const IconPaperclip = (p: P) => base(<path d="m20 11.5-7.8 7.8a5 5 0 0 1-7-7l8.4-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.3 8.4a1.7 1.7 0 0 1-2.4-2.4l7.7-7.7" />, p);
export const IconShield = (p: P) => base(<><path d="M12 3 4.5 6v5.5c0 4.4 3.1 8.2 7.5 9.5 4.4-1.3 7.5-5.1 7.5-9.5V6L12 3Z" /><path d="M12 8v5M12 16h.01" /></>, p);
export const IconX = (p: P) => base(<path d="M6 6l12 12M18 6 6 18" />, p);
export const IconDownload = (p: P) => base(<><path d="M12 3.5v12M7 11l5 5 5-5" /><path d="M4.5 20.5h15" /></>, p);
export const IconSidebar = (p: P) => base(<><rect x="3" y="4" width="18" height="16" rx="2.5" /><path d="M9 4v16" /></>, p);
export const IconPanelRight = (p: P) => base(<><rect x="3" y="4" width="18" height="16" rx="2.5" /><path d="M15 4v16" /></>, p);
export const IconMenu = (p: P) => base(<path d="M4 7h16M4 12h16M4 17h16" />, p);
export const IconSearch = (p: P) => base(<><circle cx="11" cy="11" r="6.5" /><path d="m20 20-4.2-4.2" /></>, p);
export const IconChevronDown = (p: P) => base(<path d="m6 9 6 6 6-6" />, p);
export const IconChevronRight = (p: P) => base(<path d="m9 6 6 6-6 6" />, p);
export const IconChevronLeft = (p: P) => base(<path d="m15 6-6 6 6 6" />, p);
export const IconDots = (p: P) => base(<><circle cx="5.5" cy="12" r="1.1" fill="currentColor" /><circle cx="12" cy="12" r="1.1" fill="currentColor" /><circle cx="18.5" cy="12" r="1.1" fill="currentColor" /></>, p);
export const IconEdit = (p: P) => base(<path d="M4 20h4l10.5-10.5a2.1 2.1 0 0 0-4-4L4 16z" />, p);
export const IconReport = (p: P) => base(<><rect x="4" y="3.5" width="16" height="17" rx="2.5" /><path d="M8 16v-3M12 16V9M16 16v-5" /></>, p);
export const IconBell = (p: P) => base(<><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" /><path d="M13.7 21a2 2 0 0 1-3.4 0" /></>, p);
export const IconLogout = (p: P) => base(<><path d="M9 20.5H5.5a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2H9" /><path d="m16 16.5 4.5-4.5L16 7.5M20.5 12H9" /></>, p);
export const IconCheck = (p: P) => base(<path d="m5 12.5 4.5 4.5L19 7.5" />, p);
export const IconGlobe = (p: P) => base(<><circle cx="12" cy="12" r="8.5" /><path d="M3.5 12h17M12 3.5c2.3 2.4 3.5 5.3 3.5 8.5s-1.2 6.1-3.5 8.5c-2.3-2.4-3.5-5.3-3.5-8.5s1.2-6.1 3.5-8.5Z" /></>, p);
export const IconRefresh = (p: P) => base(<><path d="M20 11a8 8 0 0 0-14.6-4.5L4 8" /><path d="M4 4v4h4M4 13a8 8 0 0 0 14.6 4.5L20 16" /><path d="M20 20v-4h-4" /></>, p);
export const IconArrowUp = (p: P) => base(<path d="M12 19V5M6 11l6-6 6 6" />, p);
export const IconLaptop = (p: P) => base(<><rect x="4" y="5" width="16" height="11" rx="1.8" /><path d="M2.5 19.5h19" /></>, p);
export const IconUpload = (p: P) => base(<><path d="M12 15.5v-12M7 8.5l5-5 5 5" /><path d="M4.5 15v3.5a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V15" /></>, p);
