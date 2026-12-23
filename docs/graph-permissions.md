# Microsoft Graph permission matrix and admin-consent checklist

This page is for the Microsoft 365, Exchange and Teams admins. It lists every permission the AI Chief of Staff app requests, why it needs it, and how access is limited to the CEO.

> **Principle:** delegated permissions are for actions taken *as* the CEO. Application permissions are for background sync, and each one is **scoped to the CEO's mailbox or user only**. The app never holds tenant-wide mailbox access.

## 1. App registration

| Setting | Value |
|---|---|
| Name | AI Chief of Staff |
| Supported account types | Single tenant |
| Platform | Web |
| Redirect URI | `https://<PUBLIC_BASE_URL>/api/v1/auth/callback` |
| Credential | **Certificate** (staging and production). A client secret is acceptable only in the sandbox tenant. |
| Front-channel logout | not used |
| Implicit grant | **off** |

## 2. Permissions by phase

### Delegated (requested at CEO sign-in)

| Permission | Phase | Why |
|---|---|---|
| `User.Read` | 0 | Sign-in, profile |
| `offline_access` | 0 | Refresh tokens, so actions work while the CEO is away. MSAL adds this automatically. |
| `Mail.ReadWrite` | 4 | Create drafts in the CEO's mailbox |
| `Mail.Send` | 4 | Send approved emails as the CEO |
| `Calendars.ReadWrite` | 4 | Propose, accept and create meetings (after approval) |
| `Chat.ReadWrite`, `ChatMessage.Send` | 4 | Post approved Teams messages |
| `Calendars.Read.Shared` | 4 | `findMeetingTimes` (free/busy of attendees) |
| `Team.ReadBasic.All`, `Channel.ReadBasic.All` | 2 | List teams and channels for the opt-in screen |
| `OnlineMeetings.Read` | 2 | Resolve online-meeting IDs for the CEO's meetings |
| `People.Read`, `User.ReadBasic.All` | 1 | Entity resolution (who is who) |

### Application (background sync, no user present)

| Permission | Phase | Scoped by | Why |
|---|---|---|---|
| `User.Read.All` | 0 | — (directory read) | Resolve internal people; Phase 0 connectivity check |
| `Mail.Read` | 1 | **Exchange RBAC for Applications** (CEO mailbox only) | Mail ingestion, delta sync, webhooks |
| `Calendars.Read` | 1 | **Exchange RBAC for Applications** (CEO mailbox only) | Calendar ingestion |
| `Chat.Read.All` | 2 | **Protected API**: needs Microsoft approval; may be metered | CEO's chats (delta and webhooks) |
| `ChannelMessage.Read.All` | 2 | Protected API; the app filters to opted-in channels | Channel messages |
| `OnlineMeetings.Read.All` | 2 | **Teams application access policy** (CEO only) | Meeting lookup |
| `OnlineMeetingTranscript.Read.All` | 2 | **Teams application access policy** (CEO only) | Meeting transcripts |
| `CallRecords.Read.All` | 2 | Tenant-wide; the app filters to the CEO during processing | Call metadata |
| `Presence.Read.All` | 6 | Tenant-wide read of Teams presence; the app reads only signed-in users' own presence, at most every 10 s each | Browser call recording: start recording when Teams shows the person "In a call" (`GET /users/{id}/presence`) |

## 3. Scoping application mail and calendar access to the CEO only

Use **RBAC for Applications in Exchange Online**.

> ⚠️ Exchange RBAC grants and Entra admin-consented application permissions are **additive**. Do **not** grant `Mail.Read` or `Calendars.Read` *application* permissions in Entra. Grant them only through Exchange RBAC, or the app gets tenant-wide access.

```powershell
Connect-ExchangeOnline

# 1. Link the app's service principal into Exchange
New-ServicePrincipal -AppId <APP_CLIENT_ID> -ObjectId <ENTERPRISE_APP_OBJECT_ID> -DisplayName "AI Chief of Staff"

# 2. Scope = the CEO's mailbox (later: a mail-enabled group of executives)
New-ManagementScope -Name "CoS-Executives" -RecipientRestrictionFilter "PrimarySmtpAddress -eq 'ceo@contoso.com'"

# 3. Grant read roles within that scope only
New-ManagementRoleAssignment -App <APP_CLIENT_ID> -Role "Application Mail.Read"      -CustomResourceScope "CoS-Executives"
New-ManagementRoleAssignment -App <APP_CLIENT_ID> -Role "Application Calendars.Read" -CustomResourceScope "CoS-Executives"

# 4. Verify: should be InScope for the CEO and NotInScope for anyone else
Test-ServicePrincipalAuthorization -Identity <APP_CLIENT_ID> -Resource ceo@contoso.com
Test-ServicePrincipalAuthorization -Identity <APP_CLIENT_ID> -Resource someone.else@contoso.com
```

## 4. Teams application access policy (meetings and transcripts)

```powershell
Connect-MicrosoftTeams
New-CsApplicationAccessPolicy -Identity "CoS-Meetings" -AppIds "<APP_CLIENT_ID>" -Description "AI Chief of Staff"
Grant-CsApplicationAccessPolicy -PolicyName "CoS-Meetings" -Identity "<CEO_USER_OBJECT_ID>"
```
Policy changes can take up to about 30 minutes to apply. Also make sure **transcription is on** in the CEO's Teams meeting policy.

## 5. Protected Teams APIs

`Chat.Read.All` and `ChannelMessage.Read.All` used with application permissions (and the matching change-notification resources) are *protected APIs*. **Submit Microsoft's protected-API request form in week 1.** Approval takes time, and some uses fall under a metered licensing or payment model, so review the current Graph documentation on Teams API licensing and payment models with procurement.

## 6. Admin-consent checklist

- [ ] App registered in the **sandbox tenant**; certificate uploaded
- [ ] Redirect URI registered for the dev-tunnel URL and for staging
- [ ] Delegated permissions for Phase 0 consented (`User.Read`)
- [ ] `User.Read.All` (application) consented
- [ ] Exchange RBAC scope and role assignments created; `Test-ServicePrincipalAuthorization` checked
- [ ] Teams application access policy granted to the CEO
- [ ] Protected-API request submitted (date and reference number: ____)
- [ ] Conditional Access: MFA enforced for the dashboard users; the app's sign-in logs are monitored
- [ ] Production tenant: repeat all of the above after security review

## 7. Permissions for future tools (planning list, 2026-12-21)

Production today runs with **delegated permissions only** (`GRAPH_SYNC_AUTH=delegated`). Each user's own sign-in token reads and acts on that user's own data, and nothing is tenant-wide. The live set is `User.Read, User.ReadBasic.All, People.Read, Mail.ReadWrite, Mail.Send, Calendars.ReadWrite, Calendars.Read.Shared, Chat.ReadWrite, ChatMessage.Send, Team.ReadBasic.All, Channel.ReadBasic.All, OnlineMeetings.Read`, plus `offline_access`.

The tables below list what to add for planned tools. Add delegated permissions wherever they cover the need. Application permissions read data for every user in the tenant unless they are scoped (sections 3 and 4). Use them only for background work when nobody is signed in.

**How a permission is switched on.** Add it in Entra and **grant admin consent for the organization**. That is all. Microsoft then puts every consented permission into the tokens the app already gets, and the app reads them from the token (`app/connectors/microsoft/permissions.py`). Production confirmed this on 2026-12-21: users' tokens carried `OnlineMeetings.ReadWrite` and `People.Read.All` although the app never asked for them.

- **Do not** add new permissions to `GRAPH_DELEGATED_SCOPES`. Asking for a permission that isn't granted yet makes every user's token refresh fail, and Microsoft sync stops for everyone.
- The admin console Overview has a **Microsoft 365 permissions** panel showing what is granted now. Grants appear within 15 minutes, or at once with "Check again".
- A feature that needs a permission switches on by itself once the permission is granted. A permission granted ahead of its feature (marked "Granted" without "in use") does nothing until that feature ships.
- Unused permissions still widen what a stolen token could do, so grant only what is planned.

`scripts/setup-entra-app.sh` registers the full planned set for new (test) app registrations.

**In use since 2026-12-21:** `Presence.Read.All`.
- Delegated: chat answers "is Ravi free?" (tool `check_availability`), and Teams call detection reads the person's own presence.
- Application: Teams call detection for everyone, as before.
- Either grant is enough for call detection.

"Admin consent" below is Microsoft's "Admin consent required" column. The Entra portal shows the current value for each permission, so check it there before relying on this table.

### Tier 1: recommended next (high value, delegated, low risk)

| Permission | Type | Admin consent | Enables |
|---|---|---|---|
| `Tasks.ReadWrite` | Delegated | No | Sync the in-app to-do list with Microsoft To Do and Planner; create tasks from emails and meetings |
| `MailboxSettings.ReadWrite` | Delegated | No | Read working hours and time zone (better planner slots); set out-of-office replies from chat |
| `Contacts.ReadWrite` | Delegated | No | Resolve people by the user's own contacts; add new contacts after meetings |
| `Chat.Create` | Delegated | No | Start new 1:1 and group Teams chats from chat. Today the app relies on `Chat.ReadWrite` for this |
| `ChannelMessage.Send` | Delegated | No | Post approved messages to Teams channels (today: chats only) |
| `OnlineMeetings.ReadWrite` | Delegated | No | Create Teams meeting links when scheduling from chat |
| `OnlineMeetingTranscript.Read.All` | Delegated | **Yes** | Read transcripts of the user's own Teams meetings for summaries and action items |
| `Files.Read.All` | Delegated | No | Read OneDrive and SharePoint files the user can open (meeting prep, "find the latest deck") |
| `Sites.Read.All` | Delegated | No | Search SharePoint sites the user can open |

> **`OnlineMeetingTranscript.Read.All` is granted, but refused by the tenant (checked 2026-12-23):**
> Graph answers 403 "Graph API access to transcripts is disabled for this tenant" for every meeting.
> A Teams administrator has to allow Graph access to transcripts; see
> `docs/runbooks/meeting-recordings.md`, "Meetings missed when no app is open".

### Tier 2: advanced (add when the feature is designed)

| Permission | Type | Admin consent | Enables |
|---|---|---|---|
| `Files.ReadWrite.All` | Delegated | No | Save drafts, reports and minutes to OneDrive or SharePoint (replaces `Files.Read.All`) |
| `ChannelMessage.Read.All` | Delegated | **Yes** | Read channel conversations in opted-in channels for the brief |
| `OnlineMeetingRecording.Read.All` | Delegated | **Yes** | Use Teams meeting recordings when no transcript exists |
| `OnlineMeetingArtifact.Read.All` | Delegated | **Yes** | Meeting attendance reports (who joined and for how long) |
| `Presence.Read.All` | Delegated | No | Show whether a colleague is free or in a call before messaging them |
| `Mail.ReadWrite.Shared`, `Mail.Send.Shared`, `Calendars.ReadWrite.Shared` | Delegated | No | Executive-assistant mode: an assistant works in the executive's mailbox and calendar. Exchange mailbox delegation must also be set up |
| `Place.Read.All` | Delegated | **Yes** | Book meeting rooms when scheduling |
| `Notes.ReadWrite` | Delegated | No | Read and write OneNote meeting notes |
| `People.Read.All` | Delegated | **Yes** | Wider "who works with whom" relevance across the organization |
| `User.Read.All` | Delegated | **Yes** | Full profiles: manager, department, office. Today the app has basic profiles only |
| `Group.Read.All` | Delegated | **Yes** | Distribution lists and Microsoft 365 group membership ("email the leadership team") |

### Tier 3: background and organization-wide (application permissions; needs a security review)

Only needed if the app must work while users are signed out, or across many mailboxes. Each one must be scoped as described.

| Permission | Type | Admin consent | Scope it with | Enables |
|---|---|---|---|---|
| `Mail.Read`, `Calendars.Read` | Application | Yes | **Exchange RBAC for Applications** (section 3). Never grant these in Entra directly | Sync without a user token; survives token expiry |
| `OnlineMeetings.Read.All`, `OnlineMeetingTranscript.Read.All` | Application | Yes | **Teams application access policy** (section 4) | Transcripts collected automatically after every meeting |
| `Chat.Read.All`, `ChannelMessage.Read.All` | Application | Yes | Protected API: Microsoft approval, possibly metered (section 5) | Teams change notifications in real time instead of polling |
| `CallRecords.Read.All` | Application | Yes | Tenant-wide; filter in the app | Call history and durations |
| `Sites.Selected` | Application | Yes | A per-site grant by a SharePoint admin | Read or write only named SharePoint sites (a knowledge base), not all sites |

### Not recommended

- `Directory.ReadWrite.All`, `User.ReadWrite.All`, `Mail.ReadWrite` (application), `Sites.FullControl.All`, `Files.ReadWrite.All` (application): far wider than any planned tool needs.
- Any `*.ReadWrite.All` application permission without a scoping mechanism.

### Also set in Entra (not permissions)

- **Conditional Access**: require MFA and compliant devices for this app.
- **Token lifetime and sign-in frequency**: decide how often users sign in again (this affects `offline_access` refresh tokens).
- **App instance property lock** on the app registration, so its credentials can't be changed from another tenant.
- **Owners**: at least two named owners of the app registration.
